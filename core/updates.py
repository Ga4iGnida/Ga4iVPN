"""GitHub release checks, verified downloads and staged installer handoff."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from urllib.parse import urljoin, urlsplit
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
SK_CONFIG = ROOT_DIR / "skathi" / "sk.config.json"
FALLBACK_VERSION = "2.14.5"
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


_RELEASE_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"})


def _github_get(session, url, **kwargs):
    allowed = {"api.github.com"} if url == RELEASE_API_URL else _RELEASE_HOSTS
    for _ in range(5):
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in allowed or parsed.port not in (None, 443)
                or parsed.username is not None or parsed.password is not None or "\\" in url):
            raise ValueError("Недопустимый адрес перенаправления GitHub")
        response = session.get(url, allow_redirects=False, **kwargs)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        location = response.headers.get("Location")
        response.close()
        if not location:
            raise ValueError("GitHub не указал адрес перенаправления")
        url = urljoin(url, location)
    raise ValueError("Слишком много перенаправлений GitHub")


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
            with _github_get(
                sess, RELEASE_API_URL,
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
    if not re.fullmatch(r"[vV]?[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", tag) or data.get("draft") or data.get("prerelease"):
        return {"ok": False, "current": cur, "error": "GitHub не вернул стабильную версию релиза"}
    latest = tag.lstrip("vV")
    available = parse_version(tag) > parse_version(cur)
    html_url = str(data.get("html_url") or "").strip()
    if not html_url.startswith(REPO_WEB_PREFIX):
        html_url = f"{REPO_WEB_PREFIX}releases"

    asset_name = f"Ga4iVPN-{latest}-win-x64.zip"
    asset_url = ""
    asset_size = 0
    sha256_url = ""
    asset_sha256 = ""
    assets = data.get("assets") or []
    if not isinstance(assets, list):
        return {"ok": False, "current": cur, "error": "Некорректный список файлов релиза"}
    for asset in assets:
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
            asset_size = asset.get("size", 0)
            if type(asset_size) is not int or not 0 <= asset_size <= MAX_UPDATE_ZIP_BYTES:
                return {"ok": False, "current": cur, "error": "Недопустимый размер обновления"}
            digest = asset.get("digest")
            if digest:
                if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
                    return {"ok": False, "current": cur, "error": "Некорректная контрольная сумма GitHub"}
                asset_sha256 = digest[7:].lower()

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
        "asset_sha256": asset_sha256,
        "sha256_url": sha256_url,
        "published_at": str(data.get("published_at") or ""),
        "notes": body[:400],
    }
    with _CACHE_LOCK:
        _cache = (time.monotonic(), cur, dict(result))
    return result


def _matches_archive(path: Path, expected: str, size: int) -> bool:
    """A previous session's file is untrusted until checked against this release."""
    try:
        if not expected or path.is_symlink() or not path.is_file():
            return False
        length = path.stat().st_size
        if not 0 < length <= MAX_UPDATE_ZIP_BYTES or (size and length != size):
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == expected
    except OSError:
        return False


def refresh_cached_update(info: dict[str, Any], target_dir: Path) -> None:
    """Restore a verified download after restart, never from a locally stored checksum."""
    if not info.get("ok"):
        return
    before = get_update_progress()
    if before["state"] not in ("idle", "ready", "error"):
        return
    latest = info.get("latest")
    digest = info.get("asset_sha256")
    path = target_dir / f"Ga4iVPN-{latest}-win-x64.zip"
    size = info.get("asset_size", 0)
    available = info.get("available") and info.get("asset_url") and info.get("sha256_url")
    if available and digest and _matches_archive(path, digest, size):
        state = dict(state="ready", downloaded=size, total=size, version=latest,
                     path=str(path), sha256=digest, error="")
    elif before["state"] == "ready" and (not available or before["version"] != latest or digest):
        state = dict(state="idle", downloaded=0, total=0, version="", path="", sha256="", error="")
    else:
        return
    with _PROGRESS_LOCK:
        # A concurrent click can start a download or installation during hashing.
        if _progress == before:
            _progress.update(state)


def begin_download() -> bool:
    """Reserve the slot before the HTTP handler replies or starts the worker."""
    with _PROGRESS_LOCK:
        if _progress["state"] in {"checking", "downloading", "verifying", "installing"}:
            return False
        _progress.update(state="checking", downloaded=0, total=0, version="", path="", sha256="", error="")
        return True


def fail_download(error: str) -> dict[str, Any]:
    _set_progress(state="error", error=error)
    return {"ok": False, "error": error}


def download_and_verify_update(
    target_dir: Path,
    timeout: float = 30.0,
    *,
    requested_version: str = "",
    reserved: bool = False,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Download latest release zip with progress and verify SHA-256 (never auto-executes)."""
    if not reserved and not begin_download():
        return {"ok": False, "error": "Обновление уже выполняется"}
    try:
        info = check_for_update(force=True)
    except Exception as exc:
        info = {"ok": False, "error": f"Не удалось проверить релиз: {exc}"}
    if not info.get("ok"):
        err = info.get("error") or "Не удалось проверить обновления"
        return fail_download(err)
    if not info.get("available"):
        err = "Новых обновлений нет"
        return fail_download(err)
    asset_url = str(info.get("asset_url") or "")
    sha_url = str(info.get("sha256_url") or "")
    asset_name = Path(str(info.get("asset_name") or "")).name
    latest = str(info.get("latest") or "")
    if requested_version and latest != requested_version:
        err = "Версия релиза изменилась. Проверьте обновления ещё раз."
        return fail_download(err)
    expected_url = f"{DOWNLOAD_PREFIX}v{latest}/{asset_name}"
    if (not re.fullmatch(r"\d+\.\d+\.\d+", latest) or asset_name != f"Ga4iVPN-{latest}-win-x64.zip"
            or asset_url != expected_url or sha_url != expected_url + ".sha256"):
        err = "В релизе отсутствуют проверенные файлы архива или .sha256"
        return fail_download(err)

    dest = target_dir / asset_name
    part = None
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        with requests.Session() as sess:
            sess.trust_env = False
            with _github_get(sess, sha_url, timeout=timeout, stream=True) as sr:
                sr.raise_for_status()
                sha_chunks: list[bytes] = []
                sha_total = 0
                for chunk in sr.iter_content(chunk_size=1024):
                    if not chunk:
                        continue
                    sha_chunks.append(chunk)
                    sha_total += len(chunk)
                    if sha_total > 4096:
                        raise ValueError("Слишком большой файл .sha256")
                raw_sha = b"".join(sha_chunks).decode("ascii").strip()
            m = re.fullmatch(r"([0-9a-fA-F]{64})(?:[ \t]+\*?" + re.escape(asset_name) + r")?", raw_sha)
            if not m:
                err = "Некорректный формат файла .sha256"
                return fail_download(err)
            expected = m.group(1).lower()
            if info.get("asset_sha256") and expected != info["asset_sha256"]:
                raise ValueError("SHA-256 архива на GitHub расходится с файлом .sha256")

            hasher = hashlib.sha256()
            total = 0
            known_size = int(info.get("asset_size") or 0)
            if _matches_archive(dest, expected, known_size):
                length = dest.stat().st_size
                _set_progress(state="ready", downloaded=length, total=length, version=latest,
                              path=str(dest), sha256=expected, error="")
                return {"ok": True, "path": str(dest), "sha256": expected, "version": latest,
                        "verified": True, "reused": True}
            _set_progress(state="downloading", downloaded=0, total=known_size, version=latest, error="")
            last_emit = 0.0
            with _github_get(sess, asset_url, timeout=timeout, stream=True) as resp:
                resp.raise_for_status()
                hdr_len = resp.headers.get("Content-Length")
                if hdr_len and hdr_len.isdigit():
                    if int(hdr_len) > MAX_UPDATE_ZIP_BYTES:
                        raise ValueError("Размер архива превышает лимит 250 МБ")
                    known_size = int(hdr_len)
                    _set_progress(total=known_size)
                with tempfile.NamedTemporaryFile(dir=target_dir, suffix=".part", delete=False) as fh:
                    part = Path(fh.name)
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
                raise ValueError(f"SHA-256 не совпадает (ожидался {expected[:12]}…, получен {actual[:12]}…)")
            if not total or (info.get("asset_size") and total != info["asset_size"]):
                raise ValueError("Размер архива не совпадает с релизом")
            part.replace(dest)
            _set_progress(state="ready", downloaded=total, total=total, version=latest, path=str(dest), sha256=actual, error="")
            return {"ok": True, "path": str(dest), "sha256": actual, "version": latest, "verified": True}
    except Exception as exc:
        if part is not None:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass  # A locked partial file must not leave the UI stuck on "downloading".
        err = f"Ошибка загрузки обновления: {exc}"
        return fail_download(err)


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
            members = set()
            for item in zf.infolist():
                if not item.filename.startswith(prefix):
                    raise ValueError("Неверная структура архива")
                relative = item.filename[len(prefix):]
                members.add(relative)
                path = checked(stage / prefix, relative)
                path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(item) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    root = stage / prefix
    if members != set(verify_release(root)):
        raise ValueError("Состав архива не совпадает с манифестом")
    if json.loads((root / "skathi/sk.config.json").read_text("utf-8"))["version"] != version:
        raise ValueError("Версия архива не совпадает с релизом")
    return root


def _discard_stage(stage, proc):
    """Cancel before the go signal. A busy worker must not block a future retry."""
    if proc:
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            # The worker times out if the daemon never writes 'go'. Its runtime
            # may still be locked, so leave this staging directory alone.
            return
    if stage:
        shutil.rmtree(stage, ignore_errors=True)


def install_update_and_restart(zip_path: Path, expected_sha256: str, *, downloads_dir: Path,
                               requested_version: str = "",
                               hold_reason: Callable[[], str] | None = None) -> dict[str, Any]:
    """The daemon only shuts down after the independent installer signals readiness."""
    stage = proc = None
    with _PROGRESS_LOCK:
        if _progress["state"] != "ready":
            return {"ok": False, "error": "Обновление не готово или уже запущено"}
        version = _progress["version"]
        if (requested_version and requested_version != version) or (
            _progress["path"] and (_progress["path"] != str(zip_path) or _progress["sha256"] != expected_sha256)
        ):
            return {"ok": False, "error": "Пакет изменился. Проверьте обновления ещё раз."}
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
            _discard_stage(stage, proc)
            _set_progress(state="ready", error="")
            return {"ok": False, "deferred": True, "reason": reason}
        if proc.poll() is not None:
            raise RuntimeError("Установщик завершился до начала обновления. См. data/logs/update.log")
        (stage / "go").touch()
        return {"ok": True, "restarting": True}
    except Exception as exc:
        _discard_stage(stage, proc)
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
