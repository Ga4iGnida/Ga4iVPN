from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlparse

from .profile_defaults import (
    CORE_FILES,
    DEFAULT_SERVICES,
    SPLIT_PRESETS,
    default_split_tun,
)


def _validate_loopback_listen(value: Any, label: str) -> str:
    s = str(value).strip()
    if ":" not in s:
        raise ValueError(f"Неверный адрес {label}")
    host, _, port_s = s.rpartition(":")
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError(f"{label} должен слушать только на 127.0.0.1")
    if not re.fullmatch(r"[0-9]{1,5}", port_s) or not 1024 <= int(port_s) <= 65535:
        raise ValueError(f"Порт {label} должен быть в диапазоне 1024..65535")
    return f"{host}:{int(port_s)}"


def _clamp_int(value: Any, lo: int, hi: int, label: str) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"Неверное число для {label}")
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Неверное число для {label}") from exc
    if not (lo <= n <= hi):
        raise ValueError(f"{label}: допустимо {lo}..{hi}")
    return n


def _clamp_float(value: Any, lo: float, hi: float, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Неверное число для {label}")
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Неверное число для {label}") from exc
    if not (lo <= n <= hi):
        raise ValueError(f"{label}: допустимо {lo}..{hi}")
    return n


def _validate_https_url(value: Any, label: str) -> str:
    from .parsers import is_safe_remote_url
    s = str(value).strip()
    parsed = urlparse(s)
    if parsed.scheme != "https" or not parsed.netloc or not is_safe_remote_url(s, resolve_dns=True):
        raise ValueError(f"{label} должен быть безопасным HTTPS URL")
    return s


_DOMAIN_RE = re.compile(r"^[a-z0-9._-]+$", re.I)
_RANGE_RE = re.compile(r"^(\d+)(?:-(\d+))?$")


def _validate_range(value: Any, lo: int, hi: int, label: str) -> str:
    s = str(value).strip()
    m = _RANGE_RE.match(s)
    if not m:
        raise ValueError(f"Неверный диапазон для {label}")
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) is not None else a
    if not (lo <= a <= b <= hi):
        raise ValueError(f"{label}: допустимо {lo}..{hi}")
    return s


def validate_settings(cur: dict[str, Any], data: dict[str, Any], defaults, overrides: dict) -> dict[str, Any]:
    allowed_service_ids = {s["id"] for s in DEFAULT_SERVICES}
    for k, v in data.items():
        if k in CORE_FILES:
            continue
        if k == "auto_switch":
            if not isinstance(v, dict):
                raise ValueError("auto_switch должен быть объектом")
            nxt = dict(cur["auto_switch"])
            for ak, av in v.items():
                if ak in ("enabled", "perf_check", "allow_cross_engine", "user_paused", "game_mode"):
                    if not isinstance(av, bool):
                        raise ValueError(f"auto_switch.{ak} должен быть bool")
                    nxt[ak] = av
                elif ak == "mode":
                    if av not in ("fastest", "services", "rotate", "manual"):
                        raise ValueError("Неверный режим балансера (auto_switch.mode)")
                    nxt[ak] = av
                elif ak == "game_processes":
                    if not isinstance(av, list) or len(av) > 128:
                        raise ValueError("Укажите до 128 имён игровых процессов")
                    games = {}
                    for name in av:
                        if not isinstance(name, str) or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,251}\.exe', name.strip(), re.I):
                            raise ValueError("Для игры укажите имя файла .exe без пути")
                        games.setdefault(name.strip().casefold(), name.strip())
                    nxt[ak] = list(games.values())
                elif ak == "compare_interval_sec":
                    nxt[ak] = _clamp_int(av, 60, 3600, ak)
                elif ak == "interval_sec":
                    nxt[ak] = _clamp_int(av, 15, 600, "interval_sec")
                elif ak == "max_avg_ping_ms":
                    nxt[ak] = _clamp_int(av, 80, 5000, "max_avg_ping_ms")
                elif ak == "max_jitter_ms":
                    nxt[ak] = _clamp_int(av, 20, 2000, "max_jitter_ms")
                elif ak == "fail_threshold":
                    nxt[ak] = _clamp_int(av, 1, 10, "fail_threshold")
                elif ak == "cooldown_sec":
                    nxt[ak] = _clamp_int(av, 0, 1800, "cooldown_sec")
                elif ak == "min_speed_mbps":
                    nxt[ak] = _clamp_float(av, 0.0, 1000.0, "min_speed_mbps")
                elif ak == "require_services":
                    if not isinstance(av, list):
                        raise ValueError("require_services должен быть списком")
                    nxt[ak] = [s for s in av if isinstance(s, str) and s in allowed_service_ids]
                else:
                    raise ValueError(f"Неизвестный ключ auto_switch.{ak}")
            if nxt.get("game_mode") and not nxt.get("game_processes"):
                raise ValueError("Добавьте хотя бы один процесс для игрового режима")
            if nxt["mode"] == "manual":
                nxt["enabled"] = False
            elif "enabled" in v and "user_paused" not in v:
                nxt["user_paused"] = not nxt["enabled"]
            if nxt.get("user_paused"):
                nxt["enabled"] = False
            cur["auto_switch"] = nxt
        elif k == "clash_api_listen":
            cur[k] = _validate_loopback_listen(v, k)
        elif k in ("local_socks_port", "local_mixed_port"):
            cur[k] = _clamp_int(v, 1024, 65535, k)
        elif k == "tun_mtu":
            cur[k] = _clamp_int(v, 1280, 9000, k)
        elif k == "ping_timeout_sec":
            cur[k] = _clamp_float(v, 1.0, 30.0, k)
        elif k in ("auto_recovery", "auto_connect", "kill_switch"):
            if not isinstance(v, bool):
                raise ValueError(f"{k} должен быть bool")
            cur[k] = v
        elif k == "sub_refresh_hours":
            cur[k] = _clamp_int(v, 0, 168, "sub_refresh_hours")
        elif k == "dpi":
            if not isinstance(v, dict):
                raise ValueError("dpi должен быть объектом")
            nxt_dpi = dict(cur.get("dpi") or defaults()["dpi"])
            for dk, dv in v.items():
                if dk == "enabled":
                    if not isinstance(dv, bool):
                        raise ValueError("dpi.enabled должен быть bool")
                    nxt_dpi[dk] = dv
                elif dk == "packets":
                    ps = str(dv).strip().lower()
                    if ps != "tlshello":
                        ps = _validate_range(ps, 1, 10, "dpi.packets")
                    nxt_dpi[dk] = ps
                elif dk == "length":
                    nxt_dpi[dk] = _validate_range(dv, 1, 1500, "dpi.length")
                elif dk == "interval":
                    nxt_dpi[dk] = _validate_range(dv, 0, 500, "dpi.interval")
                else:
                    raise ValueError(f"Неизвестный ключ dpi.{dk}")
            cur["dpi"] = nxt_dpi
        elif k == "routing_profile":
            if v not in ("ru_direct", "ru_exit", "ru_relay"):
                raise ValueError("routing_profile должен быть ru_direct, ru_exit или ru_relay")
            cur[k] = v
        elif k == "ru_relay":
            if not isinstance(v, dict):
                raise ValueError("ru_relay должен быть объектом")
            nxt_rr = dict(cur.get("ru_relay") or defaults()["ru_relay"])
            for rk, rv in v.items():
                if rk == "exit_node_id":  # ignored in 2.6.0, Exit is the selected node
                    continue
                if rk == "relay_node_id":
                    if rv is None or rv == "":
                        nxt_rr[rk] = None
                    elif isinstance(rv, str):
                        nxt_rr[rk] = rv.strip()[:128]
                    else:
                        raise ValueError(f"ru_relay.{rk} должен быть строкой или null")
                elif rk == "split_mode":
                    if rv not in ("full_tunnel", "ru_direct_relay", "custom_split"):
                        raise ValueError("ru_relay.split_mode должен быть full_tunnel, ru_direct_relay или custom_split")
                    nxt_rr[rk] = rv
                elif rk == "chain_mtu":
                    nxt_rr[rk] = _clamp_int(rv, 1280, 9000, "ru_relay.chain_mtu")
                else:
                    raise ValueError(f"Неизвестный ключ ru_relay.{rk}")
            cur["ru_relay"] = nxt_rr
        elif k in ("srs_base_url", "geoip_srs_base_url"):
            cur[k] = _validate_https_url(v, k)
        elif k == "tun_interface":
            s = str(v).strip()
            if not s or len(s) > 32:
                raise ValueError("Неверное имя tun_interface")
            cur[k] = s
        elif k == "ipv6_mode":
            if v not in ("auto", "off", "on"):
                raise ValueError("ipv6_mode должен быть auto, off или on")
            cur[k] = v
        elif k == "clash_api_secret":
            s = str(v).strip()
            if len(s) < 8:
                raise ValueError("clash_api_secret слишком короткий")
            cur[k] = s
    socks_port = int(cur.get("local_socks_port", 10808))
    mixed_port = int(cur.get("local_mixed_port", 10809))
    clash_port = int(str(cur.get("clash_api_listen", "127.0.0.1:9091")).rpartition(":")[2])
    if any(cur.get(key) != value for key, value in overrides.items()):
        raise ValueError("DEV: системный TUN, Kill Switch и изменение локальных портов недоступны")
    reserved = {17777, 17778, 18777, 18778}
    if socks_port == mixed_port or socks_port in reserved or mixed_port in reserved or clash_port in reserved or clash_port in (socks_port, mixed_port):
        raise ValueError("Конфликт портов (local_socks_port, local_mixed_port, clash_api_listen, API)")
    return cur


def normalize_split_tun(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Split-TUN должен быть JSON-объектом")
    cur = {**default_split_tun(), **data}
    if not isinstance(cur.get("enabled"), bool):
        raise ValueError("enabled должен быть bool")
    mode = str(cur.get("mode") or "").lower()
    if mode not in ("blacklist", "whitelist"):
        raise ValueError("mode должен быть blacklist или whitelist")
    cur["mode"] = mode
    presets = cur["presets"]
    known = {p["id"] for p in SPLIT_PRESETS}
    if not isinstance(presets, list) or not all(isinstance(i, str) and i in known for i in presets):
        raise ValueError("Неизвестный пресет Split-TUN")
    cur["presets"] = list(dict.fromkeys(presets))
    overrides = cur["route_overrides"]
    if not isinstance(overrides, list):
        raise ValueError("Ожидается список быстрых правил")
    normalized = {}
    for rule in overrides:
        if not isinstance(rule, dict) or rule.get("target") not in ("proxy", "direct"):
            raise ValueError("Некорректное направление правила")
        kind, value = rule.get("kind"), rule.get("value")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Пустое правило")
        value = value.strip()
        if kind == "ip" and "%" not in value:
            value = str(ipaddress.ip_address(value))
        elif kind == "domain" and _DOMAIN_RE.fullmatch(value) and value.strip("."):
            value = value.lower().rstrip(".")
        elif kind != "process" or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.exe', value, re.I):
            raise ValueError("Некорректное быстрое правило")
        normalized[kind, value.lower()] = dict(kind=kind, value=value, target=rule["target"])
    cur["route_overrides"] = list(normalized.values())
    # Validate and normalize lists
    for key in (
        "countries",
        "geosites",
        "geoips",
        "ip_cidr",
        "domain_suffix",
        "process_name",
        "process_path",
        "process_path_regex",
        "proxy_override_domains",
    ):
        vals = cur.get(key)
        if vals is None:
            vals = []
        if not isinstance(vals, list) or not all(isinstance(item, str) for item in vals):
            raise ValueError(f"{key} должен быть списком строк")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in vals:
            s = item.strip()
            if not s:
                continue
            if key in ("domain_suffix", "proxy_override_domains"):
                if s.startswith("*."):
                    s = s[2:]
                s = s.lower()
                if not _DOMAIN_RE.match(s):
                    raise ValueError(f"Некорректный домен: {s}")
            elif key == "ip_cidr":
                if "/" not in s:
                    s = f"{s}/128" if ":" in s else f"{s}/32"
                try:
                    s = str(ipaddress.ip_network(s, strict=False))
                except ValueError as exc:
                    raise ValueError(f"Некорректный IP/CIDR: {s}") from exc
            elif key == "process_path_regex":
                try:
                    re.compile(s)
                except re.error as exc:
                    raise ValueError(f"Некорректный regex ({s}): {exc}") from exc
            elif key in ("countries", "geosites", "geoips"):
                s = s.lower()
            if s not in seen:
                seen.add(s)
                cleaned.append(s)
        cur[key] = cleaned
    return cur
