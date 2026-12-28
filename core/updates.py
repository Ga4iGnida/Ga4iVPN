"""GitHub release checks, verified downloads and staged installer handoff."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
SK_CONFIG = ROOT_DIR / "skathi" / "sk.config.json"
FALLBACK_VERSION = "2.13.7"
MAX_RELEASE_JSON_BYTES = 1024 * 1024
MAX_UPDATE_ZIP_BYTES = 250 * 1024 * 1024

GITHUB_REPO = "Ga4iGnida/Ga4iVPN"
REPO_WEB_PREFIX = f"https://github.com/{GITHUB_REPO}/"
DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"
RELEASE_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

_CACHE_LOCK = threading.Lock()
_CACHE_TTL_SEC = 300.0
_FORCE_COOLDOWN_SEC = 15.0
_cache: tuple[float, str, dict[str, Any]] | None = None

_PROGRESS_LOCK = threading.Lock()
_progress: dict[str, Any] = {
    "state": "idle",
    "downloaded": 0,
    "total": 0,
    "version": "",
    "path": "",
    "sha256": "",
    "error": "",
}


def get_update_progress() -> dict[str, Any]:
    with _PROGRESS_LOCK:
        return dict(_progress)


def _set_progress(**kw: Any) -> None:
    with _PROGRESS_LOCK:
        _progress.update(kw)


@lru_cache(maxsize=1)
def _dev_version() -> str:
    try:
        rev = subprocess.run(
            ["git", "-C", str(ROOT_DIR), "describe", "--tags", "--match", "v[0-9]*", "--long", "--dirty", "--always"],
            capture_output=True, timeout=2, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("utf-8", "replace").strip()
        return rev.removeprefix("v") + " DEV"
    except (OSError, subprocess.SubprocessError):
        return FALLBACK_VERSION + " DEV"


def get_current_version() -> str:
    from .store import DEV_MODE
    if DEV_MODE:
        return _dev_version()
    try:
        if SK_CONFIG.is_file():
            ver = str(json.loads(SK_CONFIG.read_text(encoding="utf-8")).get("version") or "").strip()
            if ver:
                return ver
    except Exception:
        pass
    return FALLBACK_VERSION


def parse_version(tag: str) -> tuple[int, ...]:
    cleaned = tag.strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned.split("-", 1)[0])
    return tuple(int(n) for n in nums) if nums else (0,)


def check_for_update(current: str | None = None, timeout: float = 8.0, *, force: bool = False) -> dict[str, Any]:
    global _cache
    cur = (current or get_current_version()).strip()
    now = time.monotonic()
    with _CACHE_LOCK:
        if _cache is not None and _cache[1] == cur:
            age = now - _cache[0]
            if age < (_FORCE_COOLDOWN_SEC if force else _CACHE_TTL_SEC):
                return dict(_cache[2])
    try:
        with requests.Session() as sess:
            sess.trust_env = False
            with sess.get(
                RELEASE_API_URL,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"Ga4iVPN/{cur}",
                },
                timeout=timeout,
                stream=True,
            ) as resp:
                if resp.status_code == 404:
                    return {
                        "ok": True,
                        "current": cur,
                        "latest": cur,
                        "available": False,
                        "url": f"{REPO_WEB_PREFIX}releases",
                        "message": "Релизы на GitHub ещё не опубликованы",
                    }
                if resp.status_code == 403:
                    return {"ok": False, "current": cur, "error": "Превышен лимит запросов к GitHub API"}
                resp.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_content(chunk_size=32768):
                    total += len(chunk)
                    if total > MAX_RELEASE_JSON_BYTES:
                        raise ValueError("Ответ GitHub API превышает лимит 1 МБ")
                    chunks.append(chunk)
                data = json.loads(b"".join(chunks).decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "current": cur, "error": f"Не удалось проверить обновления: {exc}"}

    if not isinstance(data, dict):
        return {"ok": False, "current": cur, "error": "Некорректный ответ GitHub API"}

    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or cur
    available = parse_version(tag) > parse_version(cur)
    html_url = str(data.get("html_url") or "").strip()
    if not html_url.startswith(REPO_WEB_PREFIX):
        html_url = f"{REPO_WEB_PREFIX}releases"

    asset_name = f"Ga4iVPN-{latest}-win-x64.zip"
    asset_url = ""
    asset_size = 0
    sha256_url = ""
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if url != f"{DOWNLOAD_PREFIX}{tag}/{name}":
            continue
        if name == asset_name + ".sha256":
            sha256_url = url
        elif name == asset_name:
            asset_url = url
            asset_size = int(asset.get("size") or 0)

    body = str(data.get("body") or "").strip()
    result = {
        "ok": True,
        "current": cur,
        "latest": latest,
        "available": available,
        "url": html_url,
        "asset_name": asset_name,
        "asset_url": asset_url,
        "asset_size": asset_size,
        "sha256_url": sha256_url,
        "published_at": str(data.get("published_at") or ""),
        "notes": body[:400],
    }
    with _CACHE_LOCK:
        _cache = (time.monotonic(), cur, dict(result))
    return result


def download_and_verify_update(
    target_dir: Path,
    timeout: float = 30.0,
    *,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Download latest release zip with progress and verify SHA-256 (never auto-executes)."""
    with _PROGRESS_LOCK:
        if _progress["state"] in {"checking", "downloading", "verifying", "installing"}:
            return {"ok": False, "error": "Обновление уже выполняется"}
        _progress.update(state="checking", downloaded=0, total=0, version="", path="", sha256="", error="")
    info = check_for_update(force=True)
    if not info.get("ok"):
        err = info.get("error") or "Не удалось проверить обновления"
        _set_progress(state="error", error=err)
        return {"ok": False, "error": err}
    if not info.get("available"):
        err = "Новых обновлений нет"
        _set_progress(state="error", error=err)
        return {"ok": False, "error": err}
    asset_url = str(info.get("asset_url") or "")
    sha_url = str(info.get("sha256_url") or "")
    asset_name = Path(str(info.get("asset_name") or "")).name
    latest = str(info.get("latest") or "")
    if not asset_name or not asset_url.startswith(DOWNLOAD_PREFIX) or not sha_url.startswith(DOWNLOAD_PREFIX):
        err = "В релизе отсутствуют проверенные файлы архива или .sha256"
        _set_progress(state="error", error=err)
        return {"ok": False, "error": err}

    dest = target_dir / asset_name
    part = target_dir / f".{asset_name}.part"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        with requests.Session() as sess:
            sess.trust_env = False
            with sess.get(sha_url, timeout=timeout, stream=True) as sr:
                sr.raise_for_status()
                sha_chunks: list[bytes] = []
                sha_total = 0
                for chunk in sr.iter_content(chunk_size=1024):
                    if not chunk:
                        continue
                    sha_chunks.append(chunk)
                    sha_total += len(chunk)
                    if sha_total >= 4096:
                        break
                raw_sha = b"".join(sha_chunks)[:4096].decode("ascii", errors="ignore")
            m = re.search(r"\b([0-9a-fA-F]{64})\b", raw_sha)
            if not m:
                err = "Некорректный формат файла .sha256"
                _set_progress(state="error", error=err)
                return {"ok": False, "error": err}
            expected = m.group(1).lower()

            hasher = hashlib.sha256()
            total = 0
            known_size = int(info.get("asset_size") or 0)
            _set_progress(state="downloading", downloaded=0, total=known_size, version=latest, error="")
            last_emit = 0.0
            with sess.get(asset_url, timeout=timeout, stream=True) as resp:
                resp.raise_for_status()
                hdr_len = resp.headers.get("Content-Length")
                if hdr_len and hdr_len.isdigit():
                    known_size = int(hdr_len)
                    _set_progress(total=known_size)
                with part.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=131072):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_UPDATE_ZIP_BYTES:
                            raise ValueError("Размер архива превышает лимит 250 МБ")
                        hasher.update(chunk)
                        fh.write(chunk)
                        now = time.monotonic()
                        if now - last_emit >= 0.12:
                            last_emit = now
                            _set_progress(downloaded=total, total=known_size)
                            if on_progress:
                                on_progress(total, known_size, "downloading")
            _set_progress(state="verifying", downloaded=total, total=max(known_size, total))
            if on_progress:
                on_progress(total, max(known_size, total), "verifying")
            actual = hasher.hexdigest()
            if actual != expected:
                part.unlink(missing_ok=True)
                err = f"SHA-256 не совпадает (ожидался {expected[:12]}…, получен {actual[:12]}…). Файл удалён."
                _set_progress(state="error", error=err)
                return {"ok": False, "error": err}
            part.replace(dest)
            _set_progress(state="ready", downloaded=total, total=total, version=latest, path=str(dest), sha256=actual, error="")
            return {"ok": True, "path": str(dest), "sha256": actual, "version": latest, "verified": True}
    except Exception as exc:
        part.unlink(missing_ok=True)
        err = f"Ошибка загрузки обновления: {exc}"
        _set_progress(state="error", error=err)
        return {"ok": False, "error": err}


def _extract(archive, stage, expected, version):
    from .updater import checked, verify_release

    with archive.open("rb") as stream:
        if not re.fullmatch("[a-f0-9]{64}", expected) or hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Контрольная сумма архива изменилась")
        stream.seek(0)
        prefix = f"Ga4iVPN-{version}-win-x64/"
        with zipfile.ZipFile(stream) as zf:
            if sum(item.file_size for item in zf.infolist()) > 1024**3:
                raise ValueError("Слишком большой архив")
            for item in zf.infolist():
                if not item.filename.startswith(prefix):
                    raise ValueError("Неверная структура архива")
                path = checked(stage / prefix, item.filename[len(prefix):])
                path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(item) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    root = stage / prefix
    verify_release(root)
    if json.loads((root / "skathi/sk.config.json").read_text("utf-8"))["version"] != version:
        raise ValueError("Версия архива не совпадает с релизом")
    return root


def install_update_and_restart(zip_path: Path, expected_sha256: str, *, downloads_dir: Path,
                               hold_reason: Callable[[], str] | None = None) -> dict[str, Any]:
    """The daemon only shuts down after the independent installer signals readiness."""
    stage = proc = None
    with _PROGRESS_LOCK:
        if _progress["state"] != "ready":
            return {"ok": False, "error": "Обновление не готово или уже запущено"}
        version = _progress["version"]
        if hold_reason and (reason := hold_reason()):
            return {"ok": False, "deferred": True, "reason": reason}
        _progress.update(state="installing", error="")
    try:
        if not re.fullmatch(r"\d+\.\d+\.\d+", version) or parse_version(version) <= parse_version(get_current_version()):
            raise ValueError("Требуется более новая версия")
        if zip_path.resolve(strict=True).parent != downloads_dir.resolve():
            raise ValueError("Недопустимый путь архива")
        stage = Path(tempfile.mkdtemp(prefix="ga4ivpn-upd-")).resolve()
        src = _extract(zip_path, stage, expected_sha256, version)
        data = downloads_dir.resolve().parent
        proc = subprocess.Popen(
            [str(src / "runtime/python.exe"), "-I", "-B", str(src / "core/updater.py"),
             "--auto", "--target", str(ROOT_DIR), "--data", str(data)],
            cwd=src, creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True,
        )
        deadline = time.monotonic() + 40
        while not (stage / "ready").exists():
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Установщик не подтвердил запуск. См. data/logs/update.log")
            time.sleep(.1)
        # A game may have launched while the verified package was being staged.
        if hold_reason and (reason := hold_reason()):
            proc.terminate()
            proc.wait(timeout=5)
            shutil.rmtree(stage, ignore_errors=True)
            _set_progress(state="ready", error="")
            return {"ok": False, "deferred": True, "reason": reason}
        (stage / "go").touch()
        return {"ok": True, "restarting": True}
    except Exception as exc:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        try:
            log = downloads_dir.parent / "logs/update.log"
            log.parent.mkdir(exist_ok=True, parents=True)
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} staging failed: {exc}\n")
        except (ValueError, OSError):
            pass
        error = f"Не удалось начать установку: {exc}"
        _set_progress(state="error", error=error)
        return {"ok": False, "error": error}
