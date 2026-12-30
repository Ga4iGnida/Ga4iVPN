from __future__ import annotations

import json
import platform
import secrets
import sys
import time
import zipfile
from typing import Any

from core.diagnostics import diagnostic_settings, log_tail
from core.diagnostics import redact as _redact
from core.platform import is_admin
from core.rpc import PROBE_URL, is_service_up
from core.updates import get_current_version

_PROFILE_SCHEMA = "ga4ivpn-profile-v1"
_PROFILE_TOP_KEYS = {"schema", "version", "settings", "split_tun"}
_EXPORT_SETTINGS_KEYS = ("auto_switch", "auto_recovery", "auto_connect", "sub_refresh_hours", "dpi", "ping_timeout_sec", "tun_mtu", "ipv6_mode")


def export_profile(store, data_dir) -> dict[str, Any]:
    s = store.get_settings()
    profile = {
        "schema": _PROFILE_SCHEMA,
        "version": get_current_version(),
        "settings": {k: s[k] for k in _EXPORT_SETTINGS_KEYS if k in s},
        "split_tun": store.get_split_tun(),
    }
    out_dir = data_dir / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"ga4ivpn-profile-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(profile, file, ensure_ascii=False, indent=2, allow_nan=False)
    return {"ok": True, "path": str(path), "profile": profile}


def import_profile(store, supervisor, public_settings, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if body.get("schema") != _PROFILE_SCHEMA:
        return 400, {"ok": False, "error": f"Неверная схема профиля (ожидалась {_PROFILE_SCHEMA})"}
    unknown_top = set(body.keys()) - _PROFILE_TOP_KEYS
    if unknown_top:
        return 400, {"ok": False, "error": f"Неизвестные поля профиля: {', '.join(sorted(unknown_top))}"}
    if "version" in body and (not isinstance(body["version"], str) or not body["version"].strip()):
        return 400, {"ok": False, "error": "Поле version должно быть непустой строкой"}
    has_settings = "settings" in body
    has_split = "split_tun" in body
    if not has_settings and not has_split:
        return 400, {"ok": False, "error": "Профиль пуст: нужен раздел settings или split_tun"}
    raw_settings = body.get("settings")
    raw_split = body.get("split_tun")
    if has_settings:
        if not isinstance(raw_settings, dict):
            return 400, {"ok": False, "error": "settings должен быть объектом"}
        unknown_settings = set(raw_settings.keys()) - set(_EXPORT_SETTINGS_KEYS)
        if unknown_settings:
            return 400, {"ok": False, "error": f"Недопустимые ключи в settings: {', '.join(sorted(unknown_settings))}"}
    if has_split and not isinstance(raw_split, dict):
        return 400, {"ok": False, "error": "split_tun должен быть объектом"}
    with supervisor.lock:
        prev_split = store.get_split_tun()
        prev_settings = store.get_settings()
        if has_split:
            try:
                raw_split = store.normalize_split_tun(raw_split)
            except ValueError as exc:
                return 400, {"ok": False, "error": str(exc)}
        split_changed = has_split and raw_split != prev_split
        try:
            if has_settings:
                supervisor.save_settings(raw_settings)
            if split_changed:
                store.save_split_tun(raw_split)
        except (ValueError, OSError) as exc:
            if has_settings and store.get_settings() != prev_settings:
                supervisor.save_settings({k: prev_settings[k] for k in _EXPORT_SETTINGS_KEYS if k in prev_settings})
            return 400, {"ok": False, "error": str(exc)}
        reloaded = False
        requested = store.get_settings()
        changed_core = any(requested.get(k) != prev_settings.get(k) for k in ("dpi", "tun_mtu", "ipv6_mode"))
        apply_split = has_split and (supervisor.split_pending or supervisor.split_affects_active(prev_split, raw_split))
        if supervisor.is_running() and (changed_core or apply_split):
            res = supervisor.reload_active()
            reloaded = bool(res.get("ok"))
            if not reloaded:
                if split_changed:
                    store.save_split_tun(prev_split)
                supervisor.save_settings({k: prev_settings[k] for k in _EXPORT_SETTINGS_KEYS if k in prev_settings})
                if not supervisor.is_running() and supervisor.active_node_id:
                    supervisor.start(supervisor.active_node_id, force_cold=True, source="reload")
                return 400, {"ok": False, "error": res.get("error") or "Не удалось применить профиль"}
        if int(requested.get("sub_refresh_hours") or 0) > 0:
            supervisor.start_background_balancer()
    return 200, {"ok": True, "settings": public_settings(), "split_tun": store.get_split_tun(), "reloaded": reloaded}


def export_diagnostics(store, supervisor, token, data_dir, logs_dir) -> dict[str, Any]:
    out_dir = data_dir / "diagnostics"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    zip_path = out_dir / f"ga4ivpn-diag-{ts}-{secrets.token_hex(4)}.zip"
    settings = store.get_settings()
    private = (token, settings.get("clash_api_secret") or "")
    summary = {
        "version": get_current_version(),
        "os": platform.platform(),
        "python": sys.version,
        "is_admin": is_admin(),
        "connected": supervisor.is_running(),
        "engine": supervisor.active_engine,
        "probe_service_up": is_service_up(PROBE_URL, 0.8),
        "nodes_count": len(store.get_nodes()),
        "subs_count": len(store.get_subs()),
        "settings": diagnostic_settings(settings),
    }
    logs = ("ga4ivpn.log", "core.log", "core.log.1", "launcher.log", "update.log",
            "daemon-startup.log", "probe_service-startup.log")
    with zip_path.open("xb") as archive:
        try:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
                for name in logs:
                    lines = log_tail(logs_dir / name, 400)
                    if lines:
                        zf.writestr(f"logs/{name}", _redact("\n".join(lines), private, hide_hosts=True))
        except Exception:
            archive.close()
            zip_path.unlink(missing_ok=True)
            raise
    return {"ok": True, "path": str(zip_path)}
