"""Check GitHub Releases for newer Ga4iVPN versions (read-only, never auto-executes)."""
from __future__ import annotations

import functools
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
from pathlib import Path
from typing import Any, Callable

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


def download_and_verify_update(
    target_dir: Path,
    timeout: float = 30.0,
    *,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Download latest release zip with progress and verify SHA-256 (never auto-executes)."""
    _set_progress(state="checking", downloaded=0, total=0, version="", path="", sha256="", error="")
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


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def install_update_and_restart(zip_path: Path, expected_sha256: str, *, downloads_dir: Path) -> dict[str, Any]:
    """Re-verify SHA-256, stage extraction safely, and spawn detached updater preserving data/."""
    if os.name != "nt":
        return {"ok": False, "error": "Автоустановка поддерживается только на Windows"}
    try:
        resolved_zip = zip_path.resolve(strict=True)
        if not resolved_zip.is_relative_to(downloads_dir.resolve()):
            return {"ok": False, "error": "Недопустимый путь архива обновления"}
    except OSError:
        return {"ok": False, "error": "Архив обновления не найден"}

    expected = (expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        return {"ok": False, "error": "Отсутствует проверенная контрольная сумма SHA-256"}

    _set_progress(state="installing", error="")
    stage_dir: Path | None = None
    try:
        with resolved_zip.open("rb") as fh:
            actual = hashlib.file_digest(fh, "sha256").hexdigest()
        if actual != expected:
            err = "Контрольная сумма архива изменилась — установка отменена"
            _set_progress(state="error", error=err)
            return {"ok": False, "error": err}

        stage_dir = Path(tempfile.mkdtemp(prefix="ga4ivpn-upd-")).resolve()
        with zipfile.ZipFile(resolved_zip) as zf:
            for member in zf.infolist():
                target = (stage_dir / member.filename).resolve()
                if not target.is_relative_to(stage_dir):
                    raise ValueError(f"Небезопасный путь в архиве: {member.filename}")
            zf.extractall(stage_dir)

        entries = [p for p in stage_dir.iterdir() if p.is_dir()]
        src_root = entries[0] if len(entries) == 1 and (entries[0] / "start.bat").is_file() else stage_dir
        if not (src_root / "start.bat").is_file() or not (src_root / "skathi" / "dist" / "release" / "Ga4iVPN.exe").is_file():
            raise ValueError("В архиве отсутствуют обязательные файлы Ga4iVPN")
        if (src_root / "data").exists():
            raise ValueError("В архиве обнаружена папка data — установка отменена")

        script_path = stage_dir / "_apply_update.ps1"
        dst_root = ROOT_DIR.resolve()
        ps_script = f"""$ErrorActionPreference = 'Stop'
$src = {_ps_quote(str(src_root))}
$dst = {_ps_quote(str(dst_root))}
$stage = {_ps_quote(str(stage_dir))}
$daemonPid = {os.getpid()}
$deadline = (Get-Date).AddSeconds(25)
while ((Get-Date) -lt $deadline) {{
    $alive = $false
    if (Get-Process -Id $daemonPid -ErrorAction SilentlyContinue) {{ $alive = $true }}
    $prefix = $dst.TrimEnd('\\') + '\\'
    $holders = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {{
        $_.ProcessId -ne $PID -and $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)
    }})
    if ($holders.Count -gt 0) {{ $alive = $true }}
    if (-not $alive) {{ break }}
    Start-Sleep -Milliseconds 300
}}
Start-Sleep -Milliseconds 400
& robocopy.exe $src $dst /E /XD data /R:6 /W:1 /NFL /NDL /NJH /NJS /NC /NS /NP | Out-Null
if ($LASTEXITCODE -ge 8) {{ exit $LASTEXITCODE }}
$pyw = Join-Path $dst 'runtime\\pythonw.exe'
$launcher = Join-Path $dst 'launcher.py'
if ((Test-Path -LiteralPath $pyw) -and (Test-Path -LiteralPath $launcher)) {{
    Start-Process -FilePath $pyw -ArgumentList @($launcher) -WorkingDirectory $dst
}} else {{
    Start-Process -FilePath (Join-Path $dst 'start.bat') -WorkingDirectory $dst
}}
Start-Sleep -Milliseconds 300
Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
"""
        script_path.write_text(ps_script, encoding="utf-8-sig")
        flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
            ],
            cwd=str(stage_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
        return {"ok": True, "restarting": True}
    except Exception as exc:
        if stage_dir and stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        err = f"Не удалось установить обновление: {exc}"
        _set_progress(state="error", error=err)
        return {"ok": False, "error": err}
