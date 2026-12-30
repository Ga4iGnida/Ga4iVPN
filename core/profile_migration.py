from __future__ import annotations

from .profile_defaults import CORE_FILES
from .profile_validation import validate_settings


def merge_profile(base: dict, cur: dict, defaults, overrides: dict) -> dict:
    merged = {**base, **{k: v for k, v in cur.items() if k not in CORE_FILES}}
    merged.update(overrides)
    # Share the write validators for runtime controls only. Never resolve
    # remote URLs while reading a local profile. Keep unknown legacy fields.
    patch = {key: merged[key] for key in (
        "auto_connect", "auto_recovery", "kill_switch", "sub_refresh_hours", "tun_mtu",
        "routing_profile", "ipv6_mode", "ping_timeout_sec", "clash_api_listen",
        "local_mixed_port", "local_socks_port",
    ) if key in cur}
    for key in ("auto_switch", "dpi", "ru_relay"):
        if not isinstance(merged[key], dict):
            raise ValueError(f"{key} должен быть объектом")
        merged[key] = {**base[key], **merged[key]}
        patch[key] = {k: merged[key][k] for k in base[key]}
    merged["ru_relay"].pop("exit_node_id", None)
    services = merged["services"] or base["services"]
    if not isinstance(services, list) or not all(
            isinstance(s, dict) and all(isinstance(value, str) and value for value in
                                        (s.get("id"), s.get("name"), s.get("check_url") or s.get("url")))
            for s in services):
        raise ValueError("Неверный список services")
    merged["services"] = services
    return validate_settings(merged, patch, defaults, overrides)
