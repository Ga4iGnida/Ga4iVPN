"""Local, bounded log reads and best-effort filtering before diagnostic export."""
from __future__ import annotations

import ipaddress
import math
import re
from pathlib import Path
from typing import Any


def log_tail(path: Path, lines: int, max_bytes: int = 256 * 1024) -> list[str]:
    """Skip a partial first line. It may start in the middle of a credential."""
    if lines <= 0 or max_bytes <= 0:
        return []
    try:
        if path.is_symlink() or not path.is_file():
            return []
        with path.open("rb") as stream:
            length = stream.seek(0, 2)
            start = max(0, length - max_bytes)
            stream.seek(max(0, start - 1))
            raw = stream.read(length - stream.tell())
        if start:
            raw = raw.partition(b"\n")[2]
        return raw.decode("utf-8-sig", errors="replace").splitlines()[-lines:]
    except OSError:
        # A concurrent rotation or a missing log must not prevent a report.
        return []


_LINK = re.compile(r"""\b[a-z][a-z0-9+.-]{0,20}://[^\s"'<>]+""", re.I)
_REQUEST_PATH = re.compile(r"(\b(?:GET|POST|PUT|DELETE|HEAD|PATCH)\s+)/[^\s]+", re.I)
_AUTH = re.compile(r"(\b(?:Bearer|Basic)[ \t]+)[^\s,;\"'<>]+", re.I)
_SECRET = re.compile(
    r"""(?<![\w-])(?P<label>["']?(?:(?:api|access|refresh|auth)[_-]?token|clash_api_secret|"""
    r"""api[_-]?key|token|key|secret|password|passwd|pass|auth|pbk|sid|sni|uuid|"""
    r"""(?:private|public)[_-]?key|short[_-]?id)["']?[ \t]*[:=][ \t]*)"""
    r'''(?P<value>"(?:\\[^\r\n]|[^"\\\r\n])*"?|'(?:\\[^\r\n]|[^'\\\r\n])*'?|[^\s,;&"'<>]+)''',
    re.I,
)
_UUID = re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.I)
_IP = re.compile(
    r"(?<![a-z0-9])(?:[a-f0-9]{0,4}:[a-f0-9:.]{1,48}|(?:\d{1,3}\.){3}\d{1,3})"
    r"(?:%[\w.-]+)?(?![a-z0-9])", re.I)
_USER = re.compile(r"""([a-z]:[\\/]+Users[\\/]+)[^/\\"'<>:\r\n]+""", re.I)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[\w-]+")
_HOST = re.compile(r"(?<![\w.-])(?:[\w-]{1,63}\.){1,20}(?:[a-z]{2,63}|xn--[\w-]{1,59})\b", re.I)


def _secret(match: re.Match[str]) -> str:
    first = match["value"][0]
    quote = first if first in ("'", '"') else ""
    return match["label"] + quote + "<redacted>" + quote


def _ip(match: re.Match[str]) -> str:
    raw = match.group()
    value = raw.split("%", 1)[0].rstrip(".")
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return raw  # preserve timestamps, ordinary labels and version strings
    return "<ipv6>" if addr.version == 6 else "<ip>"


def redact(text: str, secrets: tuple[str, ...] = (), *, hide_hosts: bool = False) -> str:
    text = _LINK.sub("<url>", text)
    text = _REQUEST_PATH.sub(r"\1<path>", text)
    text = _AUTH.sub(r"\1<redacted>", text)
    text = _SECRET.sub(_secret, text)
    text = _UUID.sub("<uuid>", text)
    text = _IP.sub(_ip, text)
    text = _USER.sub(r"\1<user>", text)
    text = _EMAIL.sub("<email>", text)
    if hide_hosts:
        text = _HOST.sub("<host>", text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    return text


def diagnostic_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Include flags and thresholds only. Never copy free text, URLs, paths or node IDs."""
    auto = settings.get("auto_switch") or {}
    relay = settings.get("ru_relay") or {}
    def metrics(values, *keys):
        return {key: values[key] for key in keys if type(values.get(key)) in (bool, int) or
                isinstance(values.get(key), float) and math.isfinite(values[key])}

    result = metrics(settings, "auto_recovery", "auto_connect", "kill_switch", "sub_refresh_hours",
                     "ping_timeout_sec", "tun_mtu")
    result["auto_switch"] = metrics(auto, "enabled", "perf_check", "allow_cross_engine", "user_paused",
                                    "game_mode", "min_speed_mbps", "max_jitter_ms", "interval_sec",
                                    "compare_interval_sec", "max_avg_ping_ms", "fail_threshold", "cooldown_sec")
    result["ru_relay"] = metrics(relay, "chain_mtu")
    for data, key, allowed, dest in (
        (settings, "routing_profile", ("ru_direct", "ru_relay", "ru_exit"), result),
        (settings, "ipv6_mode", ("auto", "on", "off"), result),
        (auto, "mode", ("manual", "fastest", "services", "rotate"), result["auto_switch"]),
        (relay, "split_mode", ("full_tunnel", "ru_direct_relay", "custom_split"), result["ru_relay"]),
    ):
        if data.get(key) in allowed:
            dest[key] = data[key]
    result["dpi_enabled"] = (settings.get("dpi") or {}).get("enabled") is True
    result["auto_switch"]["games_count"] = len(auto.get("game_processes") or [])
    result["auto_switch"]["services_count"] = len(auto.get("require_services") or [])
    return result
