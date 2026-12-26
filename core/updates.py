"""Check GitHub Releases for newer Ga4iVPN versions (read-only, never auto-executes)."""
from __future__ import annotations

import functools
import hashlib
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
SK_CONFIG = ROOT_DIR / "skathi" / "sk.config.json"
FALLBACK_VERSION = "2.6.3"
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


@functools.lru_cache(maxsize=1)
def _git_tag_version() -> str:
    if not (ROOT_DIR / ".git").exists():
        return ""
    try:
        r = subprocess.run(
            ["git", "-C", str(ROOT_DIR), "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*.[0-9]*.[0-9]*", "HEAD"],
            capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        tag = r.stdout.strip().lstrip("vV")
        return tag if r.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+", tag) else ""
    except Exception:
        return ""


def get_current_version() -> str:
    if tag := _git_tag_version():
        return tag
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

    asset_name = ""
    asset_url = ""
    asset_size = 0
    sha256_url = ""
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not url.startswith(DOWNLOAD_PREFIX):
            continue
        low = name.lower()
        if low.endswith(".sha256"):
            sha256_url = url
        elif low.endswith("win-x64.zip") or (not asset_url and low.endswith(".zip")):
            asset_name = name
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


def download_and_verify_update(target_dir: Path, timeout: float = 30.0) -> dict[str, Any]:
    """Download latest release zip and verify SHA-256 checksum (never auto-executes)."""
    info = check_for_update(force=True)
    if not info.get("ok"):
        return {"ok": False, "error": info.get("error") or "Не удалось проверить обновления"}
    if not info.get("available"):
        return {"ok": False, "error": "Новых обновлений нет"}
    asset_url = str(info.get("asset_url") or "")
    sha_url = str(info.get("sha256_url") or "")
    asset_name = Path(str(info.get("asset_name") or "")).name
    if not asset_name or not asset_url.startswith(DOWNLOAD_PREFIX) or not sha_url.startswith(DOWNLOAD_PREFIX):
        return {"ok": False, "error": "В релизе отсутствуют проверенные файлы архива или .sha256"}

    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / asset_name
    part = target_dir / f".{asset_name}.part"
    try:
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
                return {"ok": False, "error": "Некорректный формат файла .sha256"}
            expected = m.group(1).lower()

            hasher = hashlib.sha256()
            total = 0
            with sess.get(asset_url, timeout=timeout, stream=True) as resp:
                resp.raise_for_status()
                with part.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=131072):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > MAX_UPDATE_ZIP_BYTES:
                            raise ValueError("Размер архива превышает лимит 250 МБ")
                        hasher.update(chunk)
                        fh.write(chunk)
            actual = hasher.hexdigest()
            if actual != expected:
                part.unlink(missing_ok=True)
                return {"ok": False, "error": f"SHA-256 не совпадает (ожидался {expected[:12]}…, получен {actual[:12]}…). Файл удалён."}
            part.replace(dest)
            return {"ok": True, "path": str(dest), "sha256": actual, "version": info.get("latest"), "verified": True}
    except Exception as exc:
        part.unlink(missing_ok=True)
        return {"ok": False, "error": f"Ошибка загрузки обновления: {exc}"}
