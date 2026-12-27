"""Verified local sing-box snapshots. Network failures never remove a routing rule."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time

import requests

from .platform import CREATION_NO_WINDOW
from .store import DATA_DIR, DEPS_DIR, default_settings

BUNDLE = Path(__file__).with_name("geo")
CACHE = DATA_DIR / "geo"
WEEK = 7 * 86400
RETRY = 300
LOCK = threading.Lock()
_errors: dict[str, float] = {}
_pending: set[str] = set()


def _match(path, value):
    result = subprocess.run(
        [str(DEPS_DIR / "sing-box.exe"), "rule-set", "match", "-f", "binary", str(path), value],
        timeout=4, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=CREATION_NO_WINDOW,
    )
    if result.returncode:
        raise ValueError("sing-box отклонил базу")
    return b"match rules." in result.stdout + result.stderr


def _key(url):
    return hashlib.sha256(url.encode()).hexdigest()


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
        except Exception:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache(maxsize=256)
def _digest(path, size, modified, inode):
    # Avoid hashing every database on each UI status poll.
    if size > 16 * 1024 * 1024:
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(path):
    stat = path.stat()
    return _digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ino)


def _cached(url):
    index = CACHE / (_key(url) + ".sha256")
    try:
        with index.open("r", encoding="ascii") as f:
            checksum = f.read(65)
        if re.fullmatch("[a-f0-9]{64}", checksum):
            path = CACHE / (checksum + ".srs")
            if digest(path) == checksum:
                return path, index.stat().st_mtime
    except (OSError, UnicodeError):
        pass
    return None, 0


def _download(url):
    if not url.startswith("https://"):
        raise ValueError("Требуется HTTPS")
    data = bytearray()
    deadline = time.monotonic() + 12
    with requests.Session() as session:
        session.trust_env = False
        with session.get(url, timeout=(3, 5), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError("Недоступная база")
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > 16 * 1024 * 1024 or time.monotonic() > deadline:
                    raise ValueError("Превышен лимит загрузки")
    if not data.startswith(b"SRS"):
        raise ValueError("Ожидался файл SRS")
    digest = hashlib.sha256(data).hexdigest()
    path = CACHE / (digest + ".srs")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        _atomic(path, data)
    try:
        _match(path, "example.org")
    except ValueError:
        path.unlink(missing_ok=True)
        raise
    # Publish only after sing-box has parsed the complete file.
    _atomic(CACHE / (_key(url) + ".sha256"), digest.encode())
    return path


def refresh(url):
    with LOCK:
        if url in _pending or time.time() < _errors.get(url, 0):
            return
        _pending.add(url)
    try:
        _download(url)
        with LOCK:
            _errors.pop(url, None)
    except (requests.RequestException, OSError, ValueError, subprocess.SubprocessError):
        with LOCK:
            _errors[url] = time.time() + RETRY
    finally:
        with LOCK:
            _pending.remove(url)


class Missing(ValueError):
    pass


def prepare(specs):
    manifest = json.loads((BUNDLE / "sha256.json").read_text()) if specs else {}
    defaults = default_settings()
    local = []
    for spec in specs:
        tag, url = spec["tag"], spec["url"]
        path, _ = _cached(url)
        base = defaults["geoip_srs_base_url" if tag.startswith("geoip-") else "srs_base_url"]
        if not path and tag in manifest and url == f"{base}/{tag}.srs":
            seed = BUNDLE / (tag + ".srs")
            if seed.is_file() and hashlib.sha256(seed.read_bytes()).hexdigest() == manifest[tag]:
                path = seed
        if not path:
            refresh(url)
            path, _ = _cached(url)
        if not path:
            raise Missing(f"Нет рабочей базы {tag}. Правила не отключены. Повтор через 5 мин.")
        local.append(dict(type="local", format="binary", tag=tag, path=str(path)))
    return local


def maintain(specs, stopped):
    for spec in specs:
        if stopped():
            return
        url = spec["url"]
        _, stamp = _cached(url)
        if time.time() - stamp >= WEEK:
            refresh(url)


def status(specs, route):
    active = {r["tag"]: Path(r["path"]) for r in route.get("rule_set", [])}
    rows = []
    for spec in specs:
        url, tag = spec["url"], spec["tag"]
        path = active.get(tag)
        cached, _ = _cached(url)
        with LOCK:
            failed, loading = url in _errors, url in _pending
        source = "встроенная" if path and path.parent == BUNDLE else "кеш"
        state = source if path else ("готова" if cached else "не активна")
        if failed:
            state += " · сбой обновления, автоповтор"
        elif loading:
            state += " · загрузка"
        if path:
            try:
                if cached and cached.stem != digest(path):
                    state += " · обновление при переподключении"
            except OSError:
                state += " · файл недоступен"
        rows.append(f"{tag} — {state}")
    return rows


def diagnose(route, value):
    """Estimate a TUN route by first matching rule, never open a connection to the target."""
    if not isinstance(value, str) or len(value) > 253:
        raise ValueError("Введите домен или IP")
    value = value.strip().rstrip(".").lower()
    if "%" in value:
        raise ValueError("Укажите IP без идентификатора интерфейса")
    try:
        addresses = [ipaddress.ip_address(value)]
        host = ""
    except ValueError:
        host = value.encode("idna").decode("ascii")
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+", host):
            raise ValueError("Введите домен без https:// и пути или IP")
        try:
            addresses = list(dict.fromkeys(ipaddress.ip_address(a[4][0])
                             for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
        except OSError:
            raise ValueError("DNS не вернул адрес. Проверьте домен или введите IP.") from None

    sets = route.get("rule_set", [])
    if len(sets) > 64:
        raise ValueError("Для диагностики доступно до 64 баз")
    sites = [s["tag"] for s in sets if host and s["tag"].startswith("geosite-")
             and _match(s["path"], host)]
    lines = []
    for ip in addresses[:4]:
        matches = sites + [s["tag"] for s in sets if s["tag"].startswith("geoip-")
                           and _match(s["path"], str(ip))]
        target, reason = route["final"], "по умолчанию"
        for rule in route["rules"]:
            suffix = next((d for d in rule.get("domain_suffix", [])
                           if host == d or host.endswith("." + d)), None)
            cidr = next((c for c in rule.get("ip_cidr", [])
                         if ip in ipaddress.ip_network(c, strict=False)), None)
            geo = next((t for t in rule.get("rule_set", []) if t in matches), None)
            if rule.get("ip_is_private") and not ip.is_global:
                reason = "локальная сеть"
            elif rule.get("action") == "reject" and rule.get("ip_version") == ip.version:
                target, reason = "block", "IPv6 отключён"
                break
            elif host in rule.get("domain", []):
                reason = "точный домен " + host
            elif suffix:
                reason = "домен " + suffix
            elif cidr or geo:
                reason = cidr or geo
            else:
                continue
            target = rule["outbound"]
            break
        label = {"direct": "DIRECT", "block": "BLOCK"}.get(target, "VPN")
        lines.append(f"{ip} → {label} · {reason} · базы: {', '.join(matches) or '—'}")
    if len(addresses) > 4:
        lines.append(f"Показано 4 из {len(addresses)} адресов")
    return lines
