"""Ga4iVPN Controller Daemon Microservice (127.0.0.1:17777).
Headless controller managing sing-box.exe / xray.exe single-TUN lifecycle,
nodes, subscriptions, split-tun, auto-switch, and auto-probing via probe_service.py.
Hiding the window to tray keeps VPN active; quitting or killing Ga4iVPN.exe stops all services.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import secrets
import signal
import statistics
import subprocess
import sys
import threading
import time
import traceback
import zipfile

from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

if __name__ == "__main__" and Path(__file__).resolve().with_name(".git").exists():
    os.environ.setdefault("GA4I_DEV", "1")

from core.diagnostics import diagnostic_settings, log_tail, redact as _redact
from core.migrate import detect_clients, extract_from_client, extract_from_text, merge_split_tun
from core.netprobe import compute_perf_score
from core.parsers import fetch_subscription, parse_text_or_config
from core.platform import get_autostart, harden_data_dir, is_admin, open_in_explorer, running_game, set_autostart
from core.rpc import (
    DAEMON_HOST,
    DAEMON_PORT,
    PROBE_URL,
    ExclusiveThreadingHTTPServer,
    api_request,
    auth_ok,
    get_or_create_token,
    host_ok,
    is_service_up,
    read_json_body,
    sanitize_node,
    send_json,
)
from core.store import DEV_MODE, DATA_DIR, LOGS_DIR, ROOT_DIR, COUNTRY_PRESETS, SPLIT_PRESETS, Store, POE_PROCESSES, rotate_log
from core.subscriptions import parse_group, public_subscription, record_error, refresh_due, sync_nodes
from core.supervisor import SESSION_CHANGED, Supervisor
from core.updates import (
    begin_download,
    check_for_update,
    download_and_verify_update,
    get_current_version,
    get_update_progress,
    install_update_and_restart,
    refresh_cached_update,
    fail_download,
)

TOKEN = get_or_create_token()
STORE = Store()
SUP = Supervisor(STORE)
_AUTO_PROBE_LOCK = threading.Lock()
_SUB_REFRESH_LOCK = threading.Lock()
_CATALOG_REVISION = 0
_SHUTDOWN_LOCK = threading.Lock()
_SHUTDOWN_STARTED = False
_WATCH_LOCK = threading.Lock()
_WATCH_GEN = 0


def _shutdown_all(server: ExclusiveThreadingHTTPServer | None, *, delay: float = 0.0) -> None:
    global _SHUTDOWN_STARTED
    with _SHUTDOWN_LOCK:
        if _SHUTDOWN_STARTED:
            return
        _SHUTDOWN_STARTED = True
    try:
        SUP.shutdown()
    finally:
        try:
            api_request(PROBE_URL, "POST", "/shutdown", {}, timeout=2.5)
        except Exception:
            pass
        if server is not None:
            def _stop_srv() -> None:
                if delay > 0:
                    time.sleep(delay)
                server.shutdown()
            threading.Thread(target=_stop_srv, daemon=True).start()


def _watch_client_pid(pid: int, server: ExclusiveThreadingHTTPServer) -> bool:
    """Shut down daemon, VPN core, and probe_service if the main GUI process exits."""
    global _WATCH_GEN
    if sys.platform != "win32":
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    with _WATCH_LOCK:
        _WATCH_GEN += 1
        gen = _WATCH_GEN

    def _wait() -> None:
        try:
            while True:
                rc = kernel.WaitForSingleObject(ctypes.c_void_p(handle), 500)
                with _WATCH_LOCK:
                    if gen != _WATCH_GEN or _SHUTDOWN_STARTED:
                        return
                if rc == 0:  # WAIT_OBJECT_0: GUI process exited (graceful or killed).
                    SUP._log(f"GUI process {pid} exited; shutting down services.")
                    _shutdown_all(server)
                    return
                if rc != 0x102:  # Not WAIT_TIMEOUT
                    return
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))

    threading.Thread(target=_wait, daemon=True).start()
    return True


def _update_hourly_stats(buckets: list[dict[str, int]], *, ok: bool, ms: int | None, ts: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
    hour = ts // 3600
    out = [dict(b) for b in buckets if isinstance(b, dict) and type(b.get("h")) is int
           and 0 <= hour - b["h"] < 168
           and all(type(b.get(k, 0)) is int and b.get(k, 0) >= 0 for k in ("ok", "fail", "ms_sum"))]
    if out and out[-1]["h"] == hour:
        cur = out[-1]
    else:
        cur = {"h": hour, "ok": 0, "fail": 0, "ms_sum": 0}
        out.append(cur)
    if ok:
        cur["ok"] = int(cur.get("ok", 0)) + 1
        if isinstance(ms, int) and ms >= 0:
            cur["ms_sum"] = int(cur.get("ms_sum", 0)) + ms
    else:
        cur["fail"] = int(cur.get("fail", 0)) + 1
    out = out[-168:]

    def _window(hours: int) -> tuple[float | None, int | None, int]:
        sel = [b for b in out if hour - b["h"] < hours]
        ok_n = sum(int(b.get("ok", 0)) for b in sel)
        fail_n = sum(int(b.get("fail", 0)) for b in sel)
        total = ok_n + fail_n
        if not total:
            return None, None, 0
        avg_ms = int(round(sum(int(b.get("ms_sum", 0)) for b in sel) / ok_n)) if ok_n else None
        return round((ok_n / total) * 100.0, 1), avg_ms, total

    u24, m24, n24 = _window(24)
    u7, m7, n7 = _window(168)
    return out, {
        "success_rate_24h": u24,
        "avg_ms_24h": m24,
        "samples_24h": n24,
        "success_rate_7d": u7,
        "avg_ms_7d": m7,
        "samples_7d": n7,
    }


def _merge_probes(results: dict[str, dict[str, Any]], *, keep_services_on_quick: bool = True) -> dict[str, dict[str, Any]]:
    merged_out: dict[str, dict[str, Any]] = {}
    with SUP.lock:
        updated = dict(SUP.last_probe_map)
        hist = dict(SUP.probe_history)
        stats = dict(SUP.probe_stats)
        now = int(time.time())
        for nid, res in results.items():
            prev = updated.get(nid, {})
            if prev.get("via_relay_id") != res.get("via_relay_id"):
                prev = {}
                hist.pop(nid, None)
                stats.pop(nid, None)
            merged = dict(res)
            if keep_services_on_quick and not res.get("services") and prev.get("services"):
                merged["services"] = prev["services"]
                merged["service_avg_ms"] = prev.get("service_avg_ms")
            if res.get("perf_ok") is None:
                for key in ("speed_mbps", "ttfb_ms", "perf_ok", "perf_reason"):
                    if key in prev:
                        merged[key] = prev[key]
            # Don't penalize node 24h/7d stats when the local PC is offline or probe process failed to start.
            local_fault = bool(res.get("phys_missing")) or res.get("http204_reason") == "probe error"
            if local_fault:
                if "stability" in prev:
                    merged["stability"] = prev["stability"]
            else:
                # Sliding stability history (last 10 samples) + 24h/7d hourly rollup
                ts = int(res.get("checked_at") or now)
                samples = list(hist.get(nid) or [])
                ok = bool(res.get("http204_ok"))
                ms = res.get("http204_ms") if isinstance(res.get("http204_ms"), int) else None
                samples.append({"ok": ok, "ms": ms, "ts": ts})
                samples = samples[-10:]
                hist[nid] = samples
                ok_ms = [s["ms"] for s in samples if s.get("ok") and isinstance(s.get("ms"), int)]
                rate = sum(1 for s in samples if s.get("ok")) / len(samples)
                new_buckets, rollup = _update_hourly_stats(stats.get(nid) or [], ok=ok, ms=ms, ts=ts)
                stats[nid] = new_buckets
                merged["stability"] = {
                    "success_rate": round(rate, 2),
                    "median_ms": int(statistics.median(ok_ms)) if ok_ms else None,
                    "samples": len(samples),
                    **rollup,
                }
            stab = merged.get("stability") or {}
            stab_rate = (
                float(stab["success_rate"])
                if stab.get("samples", 0) >= 3 and isinstance(stab.get("success_rate"), (int, float))
                else None
            )
            if not local_fault or merged.get("http204_ok"):
                merged["perf_score"] = compute_perf_score(
                    http204_ok=bool(merged.get("http204_ok")),
                    http204_ms=merged.get("http204_ms"),
                    jitter_ms=merged.get("jitter_ms"),
                    speed_mbps=merged.get("speed_mbps"),
                    services=merged.get("services") or [],
                    ttfb_ms=merged.get("ttfb_ms"),
                    stability_rate=stab_rate,
                )
            updated[nid] = merged
            merged_out[nid] = merged
        SUP.last_probe_map = updated
        SUP.probe_history = hist
        SUP.probe_stats = stats
        SUP._save_state(connected=SUP.is_running(), node_id=SUP.active_node_id, engine=SUP.active_engine)
    return merged_out


def _save_catalog(nodes, subs=None, *, split_tun=None):
    """Advance the UI revision only after a successful write under SUP.lock."""
    global _CATALOG_REVISION
    if subs is None:
        STORE.save_nodes(nodes)
    else:
        STORE.save_catalog(nodes, subs, split_tun=split_tun)
    _CATALOG_REVISION += 1


def _reconcile_after_sub_sync(nodes: list[dict[str, Any]]) -> None:
    """Prune orphaned probe history/stats and handle active node/relay removal after subscription refresh.
    Caller must hold SUP.lock.
    """
    SUP._cancel_scan()
    valid_ids = {n["id"] for n in nodes}
    if SUP._selected_node_id not in valid_ids:
        SUP._selected_node_id = None
    SUP.last_probe_map = {k: v for k, v in SUP.last_probe_map.items() if k in valid_ids}
    SUP.probe_history = {k: v for k, v in SUP.probe_history.items() if k in valid_ids}
    SUP.probe_stats = {k: v for k, v in SUP.probe_stats.items() if k in valid_ids}

    settings = STORE.get_settings()
    rr = dict(settings.get("ru_relay") or {})
    relay_id = rr.get("relay_node_id")
    relay_removed = bool(relay_id and relay_id not in valid_ids)
    if relay_removed:
        rr["relay_node_id"] = None
        STORE.save_settings({"ru_relay": rr})
        if settings.get("routing_profile") == "ru_relay":
            SUP._log("Selected RU Relay was removed by subscription refresh; stopping tunnel (fail-closed).")
            SUP.stop(unexpected=True)
            if SUP.active_node_id not in valid_ids:
                SUP.active_node_id = None
            SUP._chain_error = "Выбранный RU Relay удалён обновлением подписки"
            SUP._relay_status = "error"
            SUP._save_state(connected=False, node_id=SUP.active_node_id, engine=None)
            SUP._emit_status()
            return

    if SUP.active_node_id and SUP.active_node_id not in valid_ids:
        was_running = SUP.is_running()
        if was_running or SUP._should_be_connected:
            SUP._log("Active node was removed by subscription refresh; stopping tunnel.")
            SUP.stop(unexpected=True)
        SUP.active_node_id = None
        SUP._save_state(connected=False, node_id=None, engine=None)
        if was_running and (STORE.get_settings().get("auto_switch") or {}).get("enabled") and nodes:
            SUP.trigger_balancer(connect_if_idle=True, source="recovery")
    else:
        SUP._save_state(connected=SUP.is_running(), node_id=SUP.active_node_id, engine=SUP.active_engine)


def _public_subs(subs=None):
    return [public_subscription(sub) for sub in (STORE.get_subs() if subs is None else subs)]


def _subscription_error(exc):
    # requests exceptions frequently contain the complete private subscription URL.
    if isinstance(exc, requests.Timeout):
        return "Сервер подписки не ответил вовремя"
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f"Ошибка сервера подписки HTTP {exc.response.status_code}"
    if isinstance(exc, requests.RequestException):
        return "Не удалось связаться с сервером подписки"
    if isinstance(exc, ValueError):
        return _redact(str(exc))[:200] or "Неверные данные подписки"
    return "Не удалось обновить подписку"


def _scheduled_hold():
    # A provider removing the active server or relay forces a disconnect.
    return SUP._stop_watchdog.is_set() or (SUP.is_running() and bool(_guardian_status()["reason"]))


def _catalog_conflict(nodes, expected):
    """Recheck a potentially disruptive provider response under SUP.lock."""
    if not SUP.is_running():
        return None
    kept = {n["id"] for n in nodes}
    if all(not key or key in kept for key in (SUP.active_node_id, SUP._active_relay_id)):
        return None
    if SUP.session_changed(expected):
        return SESSION_CHANGED
    guardian = _guardian_status()
    if guardian.get("reason") and not guardian.get("game"):
        return {"ok": False, "conflict": True, "error":
                "Не удалось проверить запущенные игры. Прежний список серверов сохранён, повторите позже."}
    if guardian.get("game") and guardian["game"] != (expected or {}).get("game"):
        return {"ok": False, "conflict": True, "error": (
            "Провайдер удалил активный сервер или RU Relay. Чтобы сохранить соединение, "
            "оставили прежний список. Повторите после выхода из игры или подтвердите обновление вручную.")}
    return None


def _refresh_subscriptions(targets, *, scheduled=False, expected=None):
    if not _SUB_REFRESH_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "Подписки уже обновляются"}
    try:
        session_id = SUP._session_id
        if scheduled and _scheduled_hold():
            return None
        fetched = []
        for sub in targets:
            if SUP._stop_watchdog.is_set() or (scheduled and session_id != SUP._session_id):
                return None
            try:
                _, parsed = fetch_subscription(sub["url"], group=parse_group(sub))
                fetched.append((sub, parsed, ""))
            except Exception as exc:
                fetched.append((sub, [], _subscription_error(exc)))
        with SUP.lock:
            if SUP._stop_watchdog.is_set() or (scheduled and (session_id != SUP._session_id or _scheduled_hold())):
                return None
            subs = STORE.get_subs()
            by_url = {s["url"]: s for s in subs}
            nodes = STORE.get_nodes()
            totals = {"added": 0, "removed": 0, "updated": 0}
            successes, errors = 0, []
            for snapshot, parsed, error in fetched:
                target = by_url.get(snapshot["url"])
                # Discard stale responses after a rename, deletion, or newer reimport.
                if target != snapshot:
                    continue
                if scheduled:
                    hours = int(STORE.get_settings().get("sub_refresh_hours") or 0)
                    if not refresh_due(target, hours, time.time()):
                        continue
                if not error:
                    try:
                        sync_nodes(nodes, target, parsed)
                    except ValueError as exc:
                        error = _subscription_error(exc)
                if error:
                    record_error(target, error)
                    errors.append(f"{target.get('name') or 'Imported'} · {error}")
                    continue
                successes += 1
                for key in totals:
                    totals[key] += target["last_diff"][key]
            if not successes and not errors:
                return {"ok": False, "error": "Список подписок изменился во время проверки"}
            if totals["removed"] and not scheduled and (conflict := _catalog_conflict(nodes, expected)):
                return dict(conflict)
            _save_catalog(nodes, subs)
            if any(totals.values()):
                SUP.sb_tag_map = {}
                _reconcile_after_sub_sync(nodes)
            result = {"ok": bool(successes), **totals, "errors": errors, "catalog_revision": _CATALOG_REVISION}
            if not successes:
                result["error"] = "; ".join(errors[:3])
            if scheduled:
                SUP._log(f"Подписки · обновлено {successes}, ошибок {len(errors)} · "
                         f"+{totals['added']} −{totals['removed']} ~{totals['updated']}")
            return result
    finally:
        _SUB_REFRESH_LOCK.release()


def _scheduled_sub_refresh() -> None:
    hours = int(STORE.get_settings().get("sub_refresh_hours") or 0)
    if hours <= 0:
        return
    now = time.time()
    due = [s for s in STORE.get_subs() if refresh_due(s, hours, now)]
    if due:
        _refresh_subscriptions(due, scheduled=True)


_PROFILE_SCHEMA = "ga4ivpn-profile-v1"
_PROFILE_TOP_KEYS = {"schema", "version", "settings", "split_tun"}
_EXPORT_SETTINGS_KEYS = ("auto_switch", "auto_recovery", "auto_connect", "sub_refresh_hours", "dpi", "ping_timeout_sec", "tun_mtu", "ipv6_mode")


def _export_profile() -> dict[str, Any]:
    s = STORE.get_settings()
    profile = {
        "schema": _PROFILE_SCHEMA,
        "version": get_current_version(),
        "settings": {k: s[k] for k in _EXPORT_SETTINGS_KEYS if k in s},
        "split_tun": STORE.get_split_tun(),
    }
    out_dir = DATA_DIR / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"ga4ivpn-profile-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(profile, file, ensure_ascii=False, indent=2, allow_nan=False)
    return {"ok": True, "path": str(path), "profile": profile}


def _validate_and_import_profile(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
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
    with SUP.lock:
        prev_split = STORE.get_split_tun()
        prev_settings = STORE.get_settings()
        if has_split:
            try:
                raw_split = STORE.normalize_split_tun(raw_split)
            except ValueError as exc:
                return 400, {"ok": False, "error": str(exc)}
        split_changed = has_split and raw_split != prev_split
        try:
            if has_settings:
                SUP.save_settings(raw_settings)
            if split_changed:
                STORE.save_split_tun(raw_split)
        except (ValueError, OSError) as exc:
            if has_settings and STORE.get_settings() != prev_settings:
                SUP.save_settings({k: prev_settings[k] for k in _EXPORT_SETTINGS_KEYS if k in prev_settings})
            return 400, {"ok": False, "error": str(exc)}
        reloaded = False
        requested = STORE.get_settings()
        changed_core = any(requested.get(k) != prev_settings.get(k) for k in ("dpi", "tun_mtu", "ipv6_mode"))
        apply_split = has_split and (SUP.split_pending or SUP.split_affects_active(prev_split, raw_split))
        if SUP.is_running() and (changed_core or apply_split):
            res = SUP.reload_active()
            reloaded = bool(res.get("ok"))
            if not reloaded:
                if split_changed:
                    STORE.save_split_tun(prev_split)
                SUP.save_settings({k: prev_settings[k] for k in _EXPORT_SETTINGS_KEYS if k in prev_settings})
                if not SUP.is_running() and SUP.active_node_id:
                    SUP.start(SUP.active_node_id, force_cold=True, source="reload")
                return 400, {"ok": False, "error": res.get("error") or "Не удалось применить профиль"}
        if int(requested.get("sub_refresh_hours") or 0) > 0:
            SUP.start_background_balancer()
    return 200, {"ok": True, "settings": _public_settings(), "split_tun": STORE.get_split_tun(), "reloaded": reloaded}


def _export_diagnostics() -> dict[str, Any]:
    out_dir = DATA_DIR / "diagnostics"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    zip_path = out_dir / f"ga4ivpn-diag-{ts}-{secrets.token_hex(4)}.zip"
    settings = STORE.get_settings()
    private = (TOKEN, settings.get("clash_api_secret") or "")
    summary = {
        "version": get_current_version(),
        "os": platform.platform(),
        "python": sys.version,
        "is_admin": is_admin(),
        "connected": SUP.is_running(),
        "engine": SUP.active_engine,
        "probe_service_up": is_service_up(PROBE_URL, 0.8),
        "nodes_count": len(STORE.get_nodes()),
        "subs_count": len(STORE.get_subs()),
        "settings": diagnostic_settings(settings),
    }
    logs = ("ga4ivpn.log", "core.log", "core.log.1", "launcher.log", "update.log",
            "daemon-startup.log", "probe_service-startup.log")
    with zip_path.open("xb") as archive:
        try:
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
                for name in logs:
                    lines = log_tail(LOGS_DIR / name, 400)
                    if lines:
                        zf.writestr(f"logs/{name}", _redact("\n".join(lines), private, hide_hosts=True))
        except Exception:
            archive.close()
            zip_path.unlink(missing_ok=True)
            raise
    return {"ok": True, "path": str(zip_path)}


def _pythonw_executable() -> str:
    pyw = ROOT_DIR / "runtime" / "pythonw.exe"
    if pyw.is_file():
        return str(pyw)
    exe = Path(sys.executable)
    alt = exe.with_name("pythonw.exe")
    return str(alt) if alt.is_file() else str(exe)


def _autostart_command() -> str:
    pyw = _pythonw_executable()
    return f'"{pyw}" "{ROOT_DIR / "launcher.py"}" --minimized'


def _autostart_service_command() -> str:
    pyw = _pythonw_executable()
    return f'"{pyw}" "{ROOT_DIR / "launcher.py"}" --services --data-dir "{DATA_DIR}"'


def run_probe_via_service(node_ids: list[str] | None, *, full_services: bool, perf_check: bool = False,
                          fresh_only: bool = False, expected_session: str | None = None) -> dict[str, Any]:
    # Strict microservice boundary: never execute probes inside the elevated daemon.
    if node_ids == []:
        return {"ok": True, "results": {}}
    stale = {"ok": False, "results": {}, "stale": True, "error": "Подключение или список серверов изменились"}
    with SUP.lock:
        session, generation = SUP._session_id, SUP._generation
        if SUP._stop_watchdog.is_set() or (expected_session is not None and session != expected_session):
            return stale
        settings = STORE.get_settings()
    if not is_service_up(PROBE_URL, timeout=1.0):
        return {"ok": False, "results": {}, "via": "probe_service", "error": f"Служба замеров недоступна ({PROBE_URL})"}
    profile = settings.get("routing_profile") or "ru_direct"
    relay_id = (settings.get("ru_relay") or {}).get("relay_node_id") if profile == "ru_relay" else None
    if profile == "ru_relay" and not relay_id:
        return {"ok": False, "results": {}, "error": "Выберите Relay перед проверкой Exit"}
    req_body: dict[str, Any] = {"node_ids": node_ids, "full_services": full_services, "perf_check": perf_check}
    if expected_session is not None:
        req_body["after_connect"] = True
    if relay_id:
        req_body["relay_node_id"] = relay_id
    resp = api_request(
        PROBE_URL,
        "POST",
        "/probe",
        req_body,
        timeout=120.0,
    )
    with SUP.lock:
        # A late reply must not resurrect a removed server or update a later session's metrics.
        if SUP._stop_watchdog.is_set() or (SUP._session_id, SUP._generation) != (session, generation):
            return stale
        current = STORE.get_settings()
        if (current.get("routing_profile", "ru_direct") != profile
                or current.get("ru_relay") != settings.get("ru_relay")):
            return {"ok": False, "results": {}, "error": "Маршрут изменился во время проверки"}
        if not resp.get("ok"):
            return {"ok": False, "results": {}, "via": "probe_service",
                    "error": resp.get("error") or "Ошибка службы замеров"}
        results = resp.get("results") or {}
        if (not isinstance(results, dict) or not all(isinstance(item, dict) for item in results.values())
                or (node_ids is not None and not results.keys() <= set(node_ids))):
            return {"ok": False, "results": {}, "error": "Служба вернула неожиданные результаты замера"}
        if any(result.get("via_relay_id") != relay_id for result in results.values()):
            return {"ok": False, "results": {}, "error": "Замер выполнен по другому маршруту"}
        relay_probe = resp.get("relay_probe")
        if relay_id and isinstance(relay_probe, dict):
            SUP.last_relay_probe = relay_probe
            r_ok = bool(relay_probe.get("http204_ok"))
            SUP._relay_status = "ok" if r_ok else "error"
            active_res = results.get(SUP.active_node_id or "")
            if active_res is not None:
                e_ok = bool(active_res.get("http204_ok"))
                SUP._exit_status = "ok" if e_ok else "error"
                if not r_ok:
                    SUP._chain_error = f"Relay недоступен ({relay_probe.get('http204_reason') or 'ошибка'})"
                elif not e_ok:
                    SUP._chain_error = f"Exit недоступен через Relay ({active_res.get('http204_reason') or 'ошибка'})"
                else:
                    SUP._chain_error = ""
            elif not r_ok:
                SUP._chain_error = f"Relay недоступен ({relay_probe.get('http204_reason') or 'ошибка'})"
            SUP._emit_status()
        merged = _merge_probes(results, keep_services_on_quick=not full_services or bool(resp.get("light_only")))
        if fresh_only:
            # Keep the stability weighting, but never rank a new sample by cached throughput or services.
            for nid, sample in results.items():
                stability = merged[nid].get("stability") or {}
                sample["stability"] = stability
                if stability.get("samples", 0) >= 3:
                    sample["perf_score"] = compute_perf_score(
                        http204_ok=bool(sample.get("http204_ok")), http204_ms=sample.get("http204_ms"),
                        jitter_ms=sample.get("jitter_ms"), speed_mbps=sample.get("speed_mbps"),
                        services=sample.get("services") or [], ttfb_ms=sample.get("ttfb_ms"),
                        stability_rate=stability.get("success_rate"))
        return {"ok": True, "results": results if fresh_only else merged, "relay_probe": relay_probe, "via": "probe_service"}


def _auto_probe(node_id: str, session: str) -> None:
    # Stabilize after a switch, then check only the latest session. A pending probe
    # for the old connection should never suppress the new connection's first check.
    if SUP._stop_watchdog.wait(1.5):
        return
    try:
        with _AUTO_PROBE_LOCK:
            with SUP.lock:
                if (SUP._stop_watchdog.is_set() or SUP._session_id != session
                        or SUP.active_node_id != node_id or not SUP.is_running()):
                    return
                settings = STORE.get_settings()
                auto = settings["auto_switch"]
                last = SUP.probe_for_route(node_id, settings.get("routing_profile"),
                                           (settings.get("ru_relay") or {}).get("relay_node_id"))
            game = SUP._game(auto)
            checked = last.get("checked_at")
            fresh = isinstance(checked, (int, float)) and 0 <= time.time() - checked < 30
            perf = not game and bool(auto.get("perf_check", True)) and not (fresh and last.get("perf_ok"))
            if fresh and last.get("http204_ok") and (game or (last.get("services") and not perf)):
                return
            res = run_probe_via_service([node_id], full_services=not game, perf_check=perf,
                                        expected_session=session)
            if res.get("ok"):
                p = (res.get("results") or {}).get(node_id, {})
                SUP._log(f"Auto-probe done: {p.get('summary', 'OK')}")
            elif res.get("error"):
                SUP._log(f"Auto-probe skipped: {res['error']}")
    except Exception as exc:
        SUP._log(f"Auto-probe error: {exc}")


def _trigger_auto_probe(node_id: str) -> None:
    threading.Thread(target=_auto_probe, args=(node_id, SUP._session_id), daemon=True).start()


# Wire supervisor hook so EVERY connect/switch (UI, tray, CLI, auto-switch) triggers auto-probe
SUP.on_connected_hook = _trigger_auto_probe
SUP.on_sub_refresh_hook = _scheduled_sub_refresh
SUP.external_probe_fn = lambda node_ids, full_services, perf_check=False: run_probe_via_service(
    node_ids, full_services=full_services, perf_check=perf_check, fresh_only=True
)


def _sanitized_nodes() -> list[dict[str, Any]]:
    settings = STORE.get_settings()
    profile = settings.get("routing_profile")
    relay = (settings.get("ru_relay") or {}).get("relay_node_id")
    return [sanitize_node(n, SUP.probe_for_route(n["id"], profile, relay)) for n in STORE.get_nodes()]


def _public_settings() -> dict[str, Any]:
    s = STORE.get_settings()
    return {
        "auto_switch": s.get("auto_switch", {}),
        "auto_recovery": bool(s.get("auto_recovery", True)),
        "kill_switch": s.get("kill_switch") is True,
        "auto_connect": bool(s.get("auto_connect", False)),
        "sub_refresh_hours": int(s.get("sub_refresh_hours", 0)),
        "dpi": s.get("dpi", {}),
        "routing_profile": s.get("routing_profile", "ru_direct"),
        "ru_relay": s.get("ru_relay", {}),
        "ping_timeout_sec": s.get("ping_timeout_sec", 5.0),
        "tun_mtu": int(s.get("tun_mtu", 1500)),
        "ipv6_mode": str(s.get("ipv6_mode") or "auto"),
        "services": s.get("services", []),
        "sing_box_path": s.get("sing_box_path", ""),
        "xray_path": s.get("xray_path", ""),
        "tun_interface": s.get("tun_interface", "ga4ivpn-tun"),
    }


def _is_allowed_open_path(raw_path: str) -> Path | None:
    if not raw_path:
        return None
    try:
        target = Path(raw_path).resolve()
    except OSError:
        return None
    allowed_roots = (
        (DATA_DIR / "diagnostics").resolve(),
        (DATA_DIR / "exports").resolve(),
        (DATA_DIR / "downloads").resolve(),
    )
    if any(target == r or target.is_relative_to(r) for r in allowed_roots) and target.exists():
        return target
    return None


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _guardian_status() -> dict[str, str]:
    # PoE is protected even before the first balance tick and with automation off.
    auto = STORE.get_settings().get("auto_switch") or {}
    names = list(POE_PROCESSES)
    if auto.get("game_mode"):
        names.extend(auto.get("game_processes") or [])
    try:
        game = running_game(names, display=True) or ""
    except OSError:
        return {"game": "", "reason": "Не удалось проверить запущенные игры. Повторите установку позже."}
    return {"game": game, "reason": f"Установка отложена до выхода из игры · {game}" if game else ""}


def _update_hold_reason(expected: dict[str, Any] | None = None) -> str:
    reason = _guardian_status()["reason"]
    if not reason and expected is not None:
        with SUP.lock:
            if SUP.session_changed(expected):
                return "Подключение изменилось. Подтвердите установку ещё раз."
    return reason


def _update_state() -> dict[str, str]:
    progress = get_update_progress()
    ready = progress.get("version") if progress.get("state") == "ready" else ""
    return {**_guardian_status(), "ready_version": ready or ""}


def _activity_log(view: str, limit: int = 150) -> list[str]:
    if view == "events":
        lines = SUP.get_log_tail(limit)
    elif view == "balancer":
        lines = [row for row in SUP.get_log_tail(1200)
                 if "] Balancer · " in row or " · source=" in row or "] Auto-connect " in row][-limit:]
    elif view == "updates":
        lines = log_tail(LOGS_DIR / "update.log", limit)
    else:
        raise ValueError("Неизвестный раздел журнала")
    private = (TOKEN, STORE.get_settings().get("clash_api_secret") or "")
    return [_redact(row, private) for row in lines]


def _update_event(message: str) -> None:
    # Keep download and installer events together across client restarts.
    line = _redact(message.replace("\r", " ").replace("\n", " "), (TOKEN,))
    try:
        log = LOGS_DIR / "update.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        rotate_log(log)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except (OSError, UnicodeError):
        pass
    SUP._log("Обновление · " + line)


def _download_update(version: str) -> None:
    result = download_and_verify_update(DATA_DIR / "downloads", requested_version=version, reserved=True)
    if not result.get("verified"):
        _update_event("Ошибка скачивания · " + (result.get("error") or "ZIP не проверен"))
        return
    action = "использован ранее скачанный ZIP" if result.get("reused") else "ZIP скачан"
    reason = _update_hold_reason()
    _update_event(f"{result['version']} · {action} · SHA-256 OK" + (" · " + reason if reason else ""))


class DaemonHandler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        try:
            self._handle_get()
        except Exception as exc:
            traceback.print_exc()
            SUP._log(f"HTTP GET error on {self.path}: {exc}")
            send_json(self, 500, {"ok": False, "error": f"Внутренняя ошибка службы: {exc}"})

    def _handle_get(self) -> None:
        if not host_ok(self.headers.get("Host"), self.server.server_port):
            return send_json(self, 403, {"ok": False, "error": "forbidden host"})
        path = urlparse(self.path).path
        if path == "/health":
            return send_json(self, 200, {"ok": True, "service": "ga4ivpn-daemon"})
        if not auth_ok(self.headers.get("Authorization"), TOKEN):
            return send_json(self, 401, {"ok": False, "error": "unauthorized"})

        if path == "/api/prefs":
            return send_json(self, 200, {"ok": True, "prefs": STORE.get_prefs()})

        if path == "/api/bootstrap":
            return send_json(
                self,
                200,
                {
                    "ok": True,
                    "version": get_current_version(),
                    "status": SUP.get_status(),
                    "guardian": _update_state(),
                    "catalog_revision": _CATALOG_REVISION,
                    "nodes": _sanitized_nodes(),
                    "subs": _public_subs(),
                    "split_tun": STORE.get_split_tun(),
                    "country_presets": COUNTRY_PRESETS,
                    "split_presets": SPLIT_PRESETS,
                    "settings": _public_settings(),
                    "autostart": False if DEV_MODE else get_autostart(),
                    "is_admin": is_admin(),
                    "logs": _activity_log("events", 80),
                    "probe_service_up": is_service_up(PROBE_URL, 0.8),
                },
            )
        if path == "/api/status":
            return send_json(
                self,
                200,
                {
                    "ok": True,
                    "status": SUP.poll_status(),
                    "guardian": _update_state(),
                    "catalog_revision": _CATALOG_REVISION,
                    "probe_service_up": is_service_up(PROBE_URL, 0.8),
                },
            )
        if path == "/api/nodes":
            with SUP.lock:
                snapshot = {"ok": True, "nodes": _sanitized_nodes(), "subs": _public_subs(),
                            "catalog_revision": _CATALOG_REVISION}
            return send_json(self, 200, snapshot)
        if path == "/api/logs":
            view = parse_qs(urlparse(self.path).query).get("view", ["events"])[0]
            try:
                lines = _activity_log(view)
            except ValueError as exc:
                return send_json(self, 400, {"ok": False, "error": str(exc)})
            return send_json(self, 200, {"ok": True, "logs": lines})
        if path == "/api/connections":
            return send_json(self, 200, SUP.get_connections())
        if path == "/api/update":
            force = parse_qs(urlparse(self.path).query).get("force") == ["1"]
            info = check_for_update(force=force)
            if not DEV_MODE and info.get("latest"):
                refresh_cached_update(info, DATA_DIR / "downloads")
            if info.get("available"):
                # Process state must not be cached with the GitHub release.
                guardian = _update_state()
                info = {**info, "download_only": bool(guardian["reason"]), "guardian": guardian}
            return send_json(self, 200, info)
        if path == "/api/update/progress":
            return send_json(self, 200, {"ok": True, "progress": get_update_progress()})
        if path == "/api/import/clients":
            return send_json(self, 200, {"ok": True, "clients": detect_clients()})
        if path == "/api/config/export":
            return send_json(self, 200, _export_profile())
        send_json(self, 404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        try:
            self._handle_post()
        except Exception as exc:
            traceback.print_exc()
            SUP._log(f"HTTP POST error on {self.path}: {exc}")
            send_json(self, 500, {"ok": False, "error": f"Внутренняя ошибка службы: {exc}"})

    def _handle_post(self) -> None:
        if not host_ok(self.headers.get("Host"), self.server.server_port):
            return send_json(self, 403, {"ok": False, "error": "forbidden host"})
        path = urlparse(self.path).path
        if not auth_ok(self.headers.get("Authorization"), TOKEN):
            return send_json(self, 401, {"ok": False, "error": "unauthorized"})
        try:
            body = read_json_body(self)
        except ValueError as exc:
            return send_json(self, 400, {"ok": False, "error": str(exc)})

        if DEV_MODE and path in {"/api/autostart", "/api/update/download", "/api/update/apply"}:
            return send_json(self, 403, {"ok": False, "error": "DEV: доступно только в Portable"})

        if path == "/api/prefs":
            try:
                with SUP.lock:
                    STORE.save_prefs(body)
            except ValueError as exc:
                return send_json(self, 400, {"ok": False, "error": str(exc)})
            return send_json(self, 200, {"ok": True})

        if path == "/api/connect":
            nid = body.get("node_id")
            source = "ui.server" if body.get("source") == "ui.server" else "api"
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                res = SUP.start(nid if isinstance(nid, str) else None, source=source)
            return send_json(self, 200, {**res, "nodes": _sanitized_nodes()})

        if path == "/api/restore-internet":
            with SUP.lock:
                SUP.stop()
                SUP.save_settings({"kill_switch": False})
                return send_json(self, 200, {"ok": True, "kill_switch_active": SUP.guard.active})

        if path == "/api/disconnect":
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                res = SUP.stop()
            return send_json(self, 200, res)

        if path == "/api/toggle":
            nid = body.get("node_id")
            nid_s = nid if isinstance(nid, str) else None
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                if SUP.is_running() and (nid_s is None or nid_s == SUP.active_node_id):
                    res = SUP.stop()
                else:
                    res = SUP.start(nid_s, source="tray" if body.get("source") == "tray" else "ui.main")
            return send_json(self, 200, res)

        if path == "/api/node/engine":
            nid = str(body.get("node_id") or "")
            eng = str(body.get("engine") or "")
            if eng not in ("sing-box", "xray"):
                return send_json(self, 400, {"ok": False, "error": "Неверный движок"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                target = next((n for n in nodes if n["id"] == nid), None)
                if not target:
                    return send_json(self, 404, {"ok": False, "error": "Нода не найдена"})
                if eng == "xray" and not target.get("outbound_xr"):
                    return send_json(self, 400, {"ok": False, "error": f"{(target.get('protocol') or 'протокол').upper()} не поддерживается Xray — только sing-box"})
                if eng == "sing-box" and not target.get("supports_singbox", True):
                    return send_json(self, 400, {"ok": False, "error": "Эта нода требует Xray (постквантовый REALITY)"})
                SUP._cancel_scan()
                target["engine"] = eng
                _save_catalog(nodes)
                SUP.sb_tag_map = {}
                return send_json(self, 200, {"ok": True, "nodes": _sanitized_nodes()})

        if path == "/api/node/role":
            nid = str(body.get("node_id") or "")
            role = str(body.get("role") or "auto")
            if role not in ("auto", "relay", "exit"):
                return send_json(self, 400, {"ok": False, "error": "Неверная роль (auto, relay, exit)"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                target = next((n for n in nodes if n["id"] == nid), None)
                if not target:
                    return send_json(self, 404, {"ok": False, "error": "Нода не найдена"})
                SUP._cancel_scan()
                target["role"] = role
                _save_catalog(nodes)
                return send_json(self, 200, {"ok": True, "nodes": _sanitized_nodes()})

        if path == "/api/node/delete":
            nid = str(body.get("node_id") or "")
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                current = STORE.get_nodes()
                nodes = [n for n in current if n["id"] != nid]
                if len(nodes) == len(current):
                    return send_json(self, 404, {"ok": False, "error": "Сервер уже удалён"})
                _save_catalog(nodes)
                _reconcile_after_sub_sync(nodes)
                SUP.sb_tag_map = {}
                return send_json(self, 200, {"ok": True, "nodes": _sanitized_nodes(), "status": SUP.get_status()})

        if path == "/api/group/rename":
            old_name = str(body.get("old_name") or "").strip()
            new_name = str(body.get("new_name") or "").strip()
            if not old_name or not new_name:
                return send_json(self, 400, {"ok": False, "error": "Укажи старое и новое название группы"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                subs = STORE.get_subs()
                if old_name != new_name and (
                    any((n.get("group") or "Imported") == new_name for n in nodes)
                    or any(s.get("name") == new_name for s in subs)
                ):
                    return send_json(self, 400, {"ok": False, "error": f"Группа «{new_name}» уже существует"})
                changed = 0
                for n in nodes:
                    if (n.get("group") or "Imported") == old_name:
                        n["group"] = new_name
                        changed += 1
                if not changed:
                    return send_json(self, 404, {"ok": False, "error": "Группа не найдена"})
                for s in subs:
                    if s.get("name") == old_name:
                        s.setdefault("id_group", old_name)
                        s["name"] = new_name
                _save_catalog(nodes, subs)
                return send_json(self, 200, {"ok": True, "changed": changed, "nodes": _sanitized_nodes(), "subs": _public_subs(subs)})

        if path == "/api/group/delete":
            gname = str(body.get("name") or "").strip()
            if not gname:
                return send_json(self, 400, {"ok": False, "error": "Укажи название группы"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                removed_ids = {n["id"] for n in nodes if (n.get("group") or "Imported") == gname}
                expected = body.get("expected_ids")
                if expected is not None and (not isinstance(expected, list) or
                        not all(isinstance(item, str) for item in expected) or set(expected) != removed_ids):
                    return send_json(self, 409, {"ok": False, "conflict": True,
                                                 "error": "Состав группы изменился. Проверьте список серверов."})
                kept = [n for n in nodes if n["id"] not in removed_ids]
                removed = len(removed_ids)
                if not removed:
                    return send_json(self, 404, {"ok": False, "error": "Группа не найдена"})
                subs = [s for s in STORE.get_subs() if s.get("name") != gname]
                _save_catalog(kept, subs)
                SUP.sb_tag_map = {}
                _reconcile_after_sub_sync(kept)
                return send_json(self, 200, {"ok": True, "removed": removed, "nodes": _sanitized_nodes(), "subs": _public_subs(subs), "status": SUP.get_status()})

        if path in ("/api/group/refresh", "/api/subs/refresh"):
            targets = STORE.get_subs()
            if path == "/api/group/refresh":
                gname = str(body.get("name") or "").strip()
                targets = [s for s in targets if s.get("name") == gname]
            if not targets:
                return send_json(self, 400, {"ok": False, "error": "Нет подписок для обновления"})
            result = _refresh_subscriptions(targets, expected=body.get("expected"))
            if result is None:
                return send_json(self, 503, {"ok": False, "error": "Служба завершает работу"})
            with SUP.lock:
                result.update(nodes=_sanitized_nodes(), subs=_public_subs(), status=SUP.get_status())
            return send_json(self, 409 if result.get("conflict") else 200 if result["ok"] else 400, result)

        if path == "/api/probe":
            node_ids = body.get("node_ids")
            if node_ids is not None and (
                not isinstance(node_ids, list) or not all(isinstance(i, str) for i in node_ids)
            ):
                return send_json(self, 400, {"ok": False, "error": "node_ids должен быть списком строк"})
            full_services = bool(body.get("full_services", False))
            perf_check = bool(body.get("perf_check", False))
            res = run_probe_via_service(node_ids, full_services=full_services, perf_check=perf_check)
            code = 200 if res.get("ok") else 503
            return send_json(self, code, {**res, "nodes": _sanitized_nodes(), "status": SUP.get_status()})

        if path == "/api/balancer/mode":
            mode = str(body.get("mode") or "fastest")
            enabled = body.get("enabled") if "enabled" in body else None
            trigger = bool(body.get("trigger", False))
            res = SUP.set_balancer_mode(mode, enabled=enabled, trigger=trigger, expected=body.get("expected"))
            return send_json(self, 409 if res.get("conflict") else 200 if res.get("ok") else 400, res)

        if path == "/api/balancer/cancel":
            return send_json(self, 200, SUP.cancel_search(body.get("id")))

        if path == "/api/balancer/group":
            group = body.get("group")
            if not isinstance(group, str) or not group:
                return send_json(self, 400, {"ok": False, "error": "Укажите группу"})
            res = SUP.trigger_balancer(connect_if_idle=True, group=group, expected=body.get("expected"))
            return send_json(self, 409 if res.get("conflict") else 200, res)

        if path == "/api/balancer/run":
            connect_if_idle = bool(body.get("connect_if_idle", False))
            res = SUP.trigger_balancer(connect_if_idle=connect_if_idle, expected=body.get("expected"))
            return send_json(self, 409 if res.get("conflict") else 200, res)

        if path == "/api/import":
            raw_text = str(body.get("text") or "").strip()
            group_name = str(body.get("group") or "").strip()
            if not raw_text:
                return send_json(self, 400, {"ok": False, "error": "Вставь ссылку, подписку или JSON"})
            try:
                if raw_text.lower().startswith(("http://", "https://")) and "\n" not in raw_text:
                    cur_subs = STORE.get_subs()
                    existing_sub = next((s for s in cur_subs if s["url"] == raw_text), None)
                    group_label, parsed = fetch_subscription(
                        raw_text,
                        group=parse_group(existing_sub) if existing_sub else group_name or None,
                    )
                    with SUP.lock:
                        subs = STORE.get_subs()
                        target = next((s for s in subs if s["url"] == raw_text), None)
                        if target != existing_sub:
                            return send_json(self, 409, {"ok": False, "error": "Подписка уже изменилась. Повторите импорт."})
                        if target is None:
                            target = {"url": raw_text, "name": group_label}
                            subs.append(target)
                        nodes = STORE.get_nodes()
                        added = sync_nodes(nodes, target, parsed)
                        if target["last_diff"]["removed"] and (conflict := _catalog_conflict(nodes, body.get("expected"))):
                            return send_json(self, 409, conflict)
                        _save_catalog(nodes, subs)
                        if any(target["last_diff"].values()):
                            SUP.sb_tag_map = {}
                            _reconcile_after_sub_sync(nodes)
                        return send_json(
                            self,
                            200,
                            {
                                "ok": True,
                                "added": added,
                                "total_parsed": len(parsed),
                                "group": target["name"],
                                "nodes": _sanitized_nodes(),
                                "subs": _public_subs(subs),
                                "status": SUP.get_status(),
                            },
                        )
                group_label = group_name or "Свои ссылки"
                parsed = parse_text_or_config(raw_text, group=group_label)
                if not parsed:
                    return send_json(self, 400, {"ok": False, "error": "Формат не распознан (vless/vmess/trojan/tuic/hy2/ss, base64, Clash YAML, sing-box/Xray JSON)"})
            except Exception as exc:
                reason = _subscription_error(exc) if raw_text.lower().startswith(("http://", "https://")) else _redact(str(exc))
                return send_json(self, 400, {"ok": False, "error": f"Ошибка импорта: {reason}"})

            with SUP.lock:
                nodes = STORE.get_nodes()
                existing = {n["id"] for n in nodes}
                added = 0
                for n in parsed:
                    if n["id"] not in existing:
                        existing.add(n["id"])
                        nodes.append(dict(n, source_id="manual"))
                        added += 1
                if added:
                    _save_catalog(nodes)
                return send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "added": added,
                        "total_parsed": len(parsed),
                        "group": group_label,
                        "nodes": _sanitized_nodes(),
                        "subs": _public_subs(),
                    },
                )

        if path == "/api/route-check":
            try:
                lines = SUP.diagnose(body.get("host"))
            except ValueError as exc:
                return send_json(self, 400, {"ok": False, "error": str(exc)})
            except (OSError, subprocess.SubprocessError):
                return send_json(self, 500, {"ok": False, "error": "Не удалось проверить базы"})
            return send_json(self, 200, {"ok": True, "lines": lines})

        if path == "/api/split-tun":
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                body.pop("expected", None)
                prev_split = STORE.get_split_tun()
                try:
                    saved = STORE.normalize_split_tun(body)
                    if saved != prev_split:
                        STORE.save_split_tun(saved)
                except ValueError as exc:
                    return send_json(self, 400, {"ok": False, "error": str(exc)})
                reloaded = False
                if SUP.is_running() and (SUP.split_pending or SUP.split_affects_active(prev_split, saved)):
                    res = SUP.reload_active()
                    reloaded = bool(res.get("ok"))
                    if not reloaded:
                        STORE.save_split_tun(prev_split)
                        return send_json(self, 400, {"ok": False, "error": res.get("error") or "Не удалось применить Split-TUN"})
                result = {"ok": True, "split_tun": saved, "reloaded": reloaded, "status": SUP.get_status()}
            return send_json(self, 200, result)

        if path == "/api/settings":
            reloaded = False
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                body.pop("expected", None)
                prev_settings = STORE.get_settings()
                try:
                    SUP.save_settings(body)
                except ValueError as exc:
                    return send_json(self, 400, {"ok": False, "error": str(exc)})
                core_keys = ("dpi", "tun_mtu", "ipv6_mode", "routing_profile", "ru_relay")
                requested = STORE.get_settings()
                changed = {k for k in core_keys if k in body and requested.get(k) != prev_settings.get(k)}
                if requested["routing_profile"] != "ru_relay":
                    changed.discard("ru_relay")
                if changed and SUP.is_running():
                    res = SUP.reload_active()
                    reloaded = bool(res.get("ok"))
                    if not reloaded:
                        if requested["routing_profile"] == "ru_relay" and (
                            prev_settings["routing_profile"] != "ru_relay"
                            or requested["ru_relay"] != prev_settings["ru_relay"]
                        ):
                            # Validation can fail before the old process has stopped.
                            SUP.stop(unexpected=True)
                            SUP._chain_error = res.get("error") or "Ошибка запуска RU Relay"
                            SUP._relay_status = "error"
                            SUP._emit_status()
                            return send_json(self, 400, {"ok": False, "error": SUP._chain_error,
                                "settings": _public_settings(), "status": SUP.get_status(), "nodes": _sanitized_nodes()})
                        else:
                            SUP.save_settings({k: prev_settings[k] for k in core_keys if k in prev_settings})
                        return send_json(self, 400, {"ok": False, "error": res.get("error") or "Не удалось применить настройки ядра"})
            if int(body.get("sub_refresh_hours") or 0) > 0:
                SUP.start_background_balancer()
            result = {"ok": True, "settings": _public_settings(), "reloaded": reloaded, "status": SUP.get_status()}
            if changed.intersection(("routing_profile", "ru_relay")):
                result["nodes"] = _sanitized_nodes()
            return send_json(self, 200, result)

        if path == "/api/autostart":
            enabled = body.get("enabled")
            if not isinstance(enabled, bool):
                return send_json(self, 400, {"ok": False, "error": "enabled должен быть bool"})
            ok = set_autostart(enabled, _autostart_command(), service_command=_autostart_service_command())
            return send_json(self, 200 if ok else 500, {"ok": ok, "autostart": get_autostart(), **({} if ok else {"error": "Не удалось обновить автозапуск"})})

        if path == "/api/notify":
            if sys.platform != "win32":
                return send_json(self, 200, {"ok": True})
            title = str(body.get("title") or "Ga4iVPN").strip()[:60] or "Ga4iVPN"
            message = str(body.get("message") or "").strip()[:240]
            if not message:
                return send_json(self, 400, {"ok": False, "error": "Пустое уведомление"})
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Information;"
                "$n.Visible=$true;"
                f"$n.ShowBalloonTip(4000,{_ps_quote(title)},{_ps_quote(message)},[System.Windows.Forms.ToolTipIcon]::Info);"
                "Start-Sleep -Seconds 5;$n.Dispose()"
            )
            subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return send_json(self, 200, {"ok": True})

        if path == "/api/open-path":
            target = _is_allowed_open_path(str(body.get("path") or ""))
            if not target:
                return send_json(self, 400, {"ok": False, "error": "Недопустимый или несуществующий путь"})
            ok = open_in_explorer(target)
            return send_json(self, 200 if ok else 500, {"ok": ok, **({} if ok else {"error": "Не удалось открыть Проводник"})})

        if path == "/api/diagnostics":
            try:
                return send_json(self, 200, _export_diagnostics())
            except Exception as exc:
                return send_json(self, 500, {"ok": False, "error": f"Ошибка экспорта диагностики: {exc}"})

        if path == "/api/import/client":
            client_id = str(body.get("client") or "").strip().lower()
            raw_text = str(body.get("text") or "")
            label = str(body.get("group") or "").strip()
            try:
                if client_id:
                    extracted = extract_from_client(client_id)
                elif raw_text.strip():
                    extracted = extract_from_text(raw_text, group=label or "Импорт")
                    extracted["group"] = label or "Импорт"
                else:
                    return send_json(self, 400, {"ok": False, "error": "Укажи клиент или выбери файл конфигурации"})
            except Exception as exc:
                return send_json(self, 400, {"ok": False, "error": str(exc)})

            group_label = extracted["group"]
            subs_added = 0
            nodes_added = 0
            rules_added = 0
            errors: list[str] = []
            existing_subs = {s["url"]: s for s in STORE.get_subs()}
            fetched = []
            for surl in dict.fromkeys(extracted["subs"]):
                try:
                    current = existing_subs.get(surl)
                    _, parsed = fetch_subscription(surl, group=parse_group(current) if current else group_label)
                    fetched.append((surl, parsed))
                except Exception as exc:
                    errors.append(_subscription_error(exc))

            with SUP.lock:
                # Check all imported rules before persisting a partial server catalog.
                old_split = STORE.get_split_tun()
                split_merged, rules_added = merge_split_tun(old_split, extracted["rules"])
                if rules_added:
                    try:
                        split_merged = STORE.normalize_split_tun(split_merged)
                    except ValueError as exc:
                        return send_json(self, 400, {"ok": False, "error": str(exc)})
                    rules_added = sum(len(split_merged[key]) - len(old_split[key]) for key in old_split
                                      if isinstance(old_split[key], list))
                subs = STORE.get_subs()
                nodes = STORE.get_nodes()
                previous_nodes = list(nodes)
                for surl, parsed in fetched:
                    target = next((s for s in subs if s.get("url") == surl), None)
                    if target != existing_subs.get(surl):
                        errors.append("Подписка изменилась во время импорта")
                        continue
                    candidate = target or {"url": surl, "name": group_label}
                    try:
                        nodes_added += sync_nodes(nodes, candidate, parsed)
                    except ValueError as exc:
                        errors.append(_subscription_error(exc))
                        continue
                    if not target:
                        subs.append(candidate)
                        subs_added += 1
                existing_ids = {n["id"] for n in nodes}
                for n in extracted["nodes"]:
                    if n["id"] not in existing_ids:
                        existing_ids.add(n["id"])
                        nodes.append(dict(n, source_id="manual"))
                        nodes_added += 1
                if fetched and (conflict := _catalog_conflict(nodes, body.get("expected"))):
                    return send_json(self, 409, conflict)
                _save_catalog(nodes, subs, split_tun=split_merged if rules_added else None)
                if rules_added and SUP.is_running() and SUP.split_affects_active(old_split, split_merged):
                    # Import never bounces the active connection just to apply new rules.
                    SUP.split_pending = True
                if nodes != previous_nodes:
                    SUP.sb_tag_map = {}
                    _reconcile_after_sub_sync(nodes)
                return send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "group": group_label,
                        "subs_added": subs_added,
                        "nodes_added": nodes_added,
                        "rules_added": rules_added,
                        "errors": errors[:3],
                        "nodes": _sanitized_nodes(),
                        "subs": _public_subs(subs),
                        "split_tun": split_merged,
                        "status": SUP.get_status(),
                    },
                )

        if path == "/api/update/download":
            if not begin_download():
                return send_json(self, 409, {"ok": False, "error": "Обновление уже выполняется", "progress": get_update_progress()})
            try:
                threading.Thread(target=_download_update, args=(str(body.get("version") or ""),), daemon=True).start()
            except RuntimeError as exc:
                return send_json(self, 500, fail_download(str(exc)))
            return send_json(self, 200, {"ok": True, "started": True})

        if path == "/api/update/apply":
            prog = get_update_progress()
            if prog.get("state") != "ready" or not prog.get("path") or not prog.get("sha256"):
                return send_json(self, 400, {"ok": False, "error": "Сначала скачайте и проверьте обновление"})
            res = install_update_and_restart(
                Path(prog["path"]),
                str(prog["sha256"]),
                downloads_dir=DATA_DIR / "downloads",
                requested_version=str(body.get("version") or ""),
                hold_reason=lambda: _update_hold_reason(body.get("expected")),
            )
            if res.get("deferred"):
                _update_event(res["reason"])
                return send_json(self, 200, res)
            if res.get("ok"):
                _update_event(f"{prog['version']} · Установщик готов, перезапуск клиента")
                _shutdown_all(self.server, delay=0.25)  # type: ignore[arg-type]
            return send_json(self, 200 if res.get("ok") else 400, res)

        if path == "/api/config/import":
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                body.pop("expected", None)
                code, payload = _validate_and_import_profile(body)
                if payload.get("ok"):
                    payload["status"] = SUP.get_status()
            return send_json(self, code, payload)

        if path == "/api/client/watch":
            pid = body.get("pid")
            if type(pid) is not int or pid <= 0:
                return send_json(self, 400, {"ok": False, "error": "pid должен быть положительным целым числом"})
            ok = _watch_client_pid(pid, self.server)  # type: ignore[arg-type]
            return send_json(self, 200 if ok else 400, {"ok": ok, **({} if ok else {"error": "Не удалось отслеживать процесс GUI"})})

        if path == "/api/shutdown":
            with SUP.lock:
                if SUP.session_changed(body.get("expected")):
                    return send_json(self, 409, SESSION_CHANGED)
                _shutdown_all(self.server, delay=0.2)  # type: ignore[arg-type]
            return send_json(self, 200, {"ok": True})

        send_json(self, 404, {"ok": False, "error": "not found"})


def _auto_connect_on_boot(generation: int) -> None:
    """Connect automatically after daemon startup when auto_connect is enabled."""
    if SUP._stop_watchdog.wait(2.0) or not is_admin():
        return
    probe_ready = is_service_up(PROBE_URL, 1.0)
    with SUP.lock:
        # A manual stop or search during startup takes priority, including while
        # waiting for the probe service. Never queue another connection after it.
        if (SUP._stop_watchdog.is_set() or SUP._generation != generation or
                SUP.is_running() or SUP._scan or not STORE.get_nodes()):
            return
        st = STORE.get_settings()
        if not st.get("auto_connect"):
            return
        if (st.get("auto_switch") or {}).get("enabled") and probe_ready:
            SUP._log("Auto-connect on startup: running background balancer.")
            SUP.trigger_balancer(connect_if_idle=True, source="startup")
        else:
            SUP._log("Auto-connect on startup: connecting last selected server.")
            res = SUP.start(source="startup")
            if not res.get("ok"):
                SUP._log(f"Auto-connect failed: {res.get('error', '')}")


def _install_shutdown_handlers(server: ExclusiveThreadingHTTPServer) -> Any:
    def _graceful(*_args: Any) -> None:
        threading.Thread(target=_shutdown_all, args=(server,), daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _graceful)
        except Exception:
            pass
    if sys.platform == "win32":
        try:
            ctrl_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_ulong)
            def _win_ctrl(event: int) -> bool:
                if event in (0, 1, 2, 5, 6):  # CTRL_C, BREAK, CLOSE, LOGOFF, SHUTDOWN
                    _shutdown_all(server)
                    return True
                return False
            cb = ctrl_type(_win_ctrl)
            ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True)
            return cb  # Keep reference alive so GC doesn't collect the callback.
        except Exception:
            return None
    return None


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not harden_data_dir(DATA_DIR):
        raise RuntimeError(f"Не удалось ограничить права доступа (ACL) для {DATA_DIR}.")
    # A second launch must fail at bind before it can touch the first launch's
    # core.pid, probe service, tunnel, or scheduled tasks.
    with ExclusiveThreadingHTTPServer((DAEMON_HOST, DAEMON_PORT), DaemonHandler) as server:
        STORE.initialize_profile()
        st = STORE.get_settings()
        SUP._cleanup_orphan_core()
        _ctrl_ref = _install_shutdown_handlers(server)
        try:
            if (st.get("auto_switch") or {}).get("enabled") or int(st.get("sub_refresh_hours") or 0) > 0:
                SUP.start_background_balancer()
            if st.get("auto_connect") and STORE.get_nodes():
                threading.Thread(target=_auto_connect_on_boot, args=(SUP._generation,), daemon=True).start()
            if sys.stdout:
                print(f"[ga4ivpn-daemon] listening on http://{DAEMON_HOST}:{DAEMON_PORT}", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            _shutdown_all(None)
            del _ctrl_ref


if __name__ == "__main__":
    main()
