"""Ga4iVPN Controller Daemon Microservice (127.0.0.1:17777).
Headless controller managing sing-box.exe / xray.exe single-TUN lifecycle,
nodes, subscriptions, split-tun, auto-switch, and auto-probing via probe_service.py.
Hiding the window to tray keeps VPN active; quitting or killing Ga4iVPN.exe stops all services.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

if __name__ == "__main__" and Path(__file__).resolve().with_name(".git").exists():
    os.environ.setdefault("GA4I_DEV", "1")


from core import profiles
from core.catalog_actions import CatalogActions
from core.diagnostics import log_tail
from core.diagnostics import redact as _redact
from core.migrate import detect_clients
from core.netprobe import compute_perf_score
from core.platform import (
    get_autostart,
    harden_data_dir,
    is_admin,
    open_in_explorer,
    running_game,
    set_autostart,
)
from core.probe_history import merge_probes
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
    send_json,
)
from core.store import (
    COUNTRY_PRESETS,
    DATA_DIR,
    DEV_MODE,
    LOGS_DIR,
    POE_PROCESSES,
    ROOT_DIR,
    SPLIT_PRESETS,
    Store,
    rotate_log,
)
from core.supervisor import SESSION_CHANGED, Supervisor
from core.updates import (
    begin_download,
    check_for_update,
    download_and_verify_update,
    fail_download,
    get_current_version,
    get_update_progress,
    install_update_and_restart,
    refresh_cached_update,
)

TOKEN = get_or_create_token()
STORE = Store()
SUP = Supervisor(STORE)
_AUTO_PROBE_LOCK = threading.Lock()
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


def _merge_probes(results, *, keep_services_on_quick=True):
    return merge_probes(SUP, results, keep_services_on_quick=keep_services_on_quick)


def _export_profile():
    return profiles.export_profile(STORE, DATA_DIR)


def _validate_and_import_profile(body):
    return profiles.import_profile(STORE, SUP, _public_settings, body)


def _export_diagnostics():
    return profiles.export_diagnostics(STORE, SUP, TOKEN, DATA_DIR, LOGS_DIR)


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
SUP.external_probe_fn = lambda node_ids, full_services, perf_check=False: run_probe_via_service(
    node_ids, full_services=full_services, perf_check=perf_check, fresh_only=True
)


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


def _notify_windows(title: str, message: str) -> None:
    if sys.platform != "win32" or DEV_MODE:
        return
    # Keep user text out of PowerShell syntax, including Unicode quotation marks.
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$n=New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon=[System.Drawing.SystemIcons]::Information;"
        "$n.Visible=$true;"
        "$n.ShowBalloonTip(4000,$env:GA4I_TITLE,$env:GA4I_MESSAGE,[System.Windows.Forms.ToolTipIcon]::Info);"
        "Start-Sleep -Seconds 5;$n.Dispose()"
    )
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
        env={**os.environ, "GA4I_TITLE": title, "GA4I_MESSAGE": message},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _notify_failure(message: str) -> None:
    _notify_windows("Ga4iVPN · VPN не подключён", message)


SUP.on_connection_failure = _notify_failure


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


CATALOG = CatalogActions(STORE, SUP, _guardian_status)
SUP.on_sub_refresh_hook = CATALOG.scheduled_refresh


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
                    "catalog_revision": CATALOG.revision,
                    "nodes": CATALOG.nodes(),
                    "subs": CATALOG.subscriptions(),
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
                    "catalog_revision": CATALOG.revision,
                    "probe_service_up": is_service_up(PROBE_URL, 0.8),
                },
            )
        if path == "/api/nodes":
            with SUP.lock:
                snapshot = {"ok": True, "nodes": CATALOG.nodes(), "subs": CATALOG.subscriptions(),
                            "catalog_revision": CATALOG.revision}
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
            return send_json(self, 200, {**res, "nodes": CATALOG.nodes()})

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
            return send_json(self, *CATALOG.set_engine(body))

        if path == "/api/node/role":
            return send_json(self, *CATALOG.set_role(body))

        if path == "/api/node/delete":
            return send_json(self, *CATALOG.delete_node(body))

        if path == "/api/group/rename":
            return send_json(self, *CATALOG.rename_group(body))

        if path == "/api/group/delete":
            return send_json(self, *CATALOG.delete_group(body))

        if path in ("/api/group/refresh", "/api/subs/refresh"):
            return send_json(self, *CATALOG.refresh(body, path))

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
            return send_json(self, code, {**res, "nodes": CATALOG.nodes(), "status": SUP.get_status()})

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
            return send_json(self, *CATALOG.import_nodes(body))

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
                                "settings": _public_settings(), "status": SUP.get_status(), "nodes": CATALOG.nodes()})
                        else:
                            SUP.save_settings({k: prev_settings[k] for k in core_keys if k in prev_settings})
                        return send_json(self, 400, {"ok": False, "error": res.get("error") or "Не удалось применить настройки ядра"})
            if int(body.get("sub_refresh_hours") or 0) > 0:
                SUP.start_background_balancer()
            result = {"ok": True, "settings": _public_settings(), "reloaded": reloaded, "status": SUP.get_status()}
            if changed.intersection(("routing_profile", "ru_relay")):
                result["nodes"] = CATALOG.nodes()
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
            _notify_windows(title, message)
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
            return send_json(self, *CATALOG.import_client(body))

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


def _warmup_balancer_on_boot(generation: int) -> None:
    """Warm up HTTP 204 probe scores in the background when idle on startup."""
    if SUP._stop_watchdog.wait(2.5):
        return
    with SUP.lock:
        if (SUP._stop_watchdog.is_set() or SUP._generation != generation
                or SUP.is_running() or SUP._scan or SUP._committing
                or SUP._manual_connecting or SUP.guard.active):
            return
        st = STORE.get_settings()
        auto = st.get("auto_switch") or {}
        if st.get("auto_connect") or not auto.get("enabled") or auto.get("mode", "fastest") == "manual":
            return
        if not STORE.get_nodes():
            return
        if (st.get("routing_profile") or "ru_direct") == "ru_relay" and not (st.get("ru_relay") or {}).get("relay_node_id"):
            return
    res = run_probe_via_service(None, full_services=False, perf_check=False)
    if res.get("ok"):
        results = res.get("results") or {}
        alive = sum(1 for item in results.values() if isinstance(item, dict) and item.get("http204_ok"))
        SUP._log(f"Balancer warm-up · HTTP 204 · живых {alive}/{len(results)}")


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


def _startup_message() -> str:
    import platform
    system = platform.system()
    if sys.platform == "win32":
        win = sys.getwindowsversion()
        release = "11" if win.product_type == 1 and win.build >= 22000 else platform.release()
        system = f"Windows {release} (build {win.build})"
    channel = "DEV" if DEV_MODE else "Release"
    return (f"Startup · Ga4iVPN {get_current_version()} · {channel} · {system} "
            f"{platform.machine()} · Python {platform.python_version()}")


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not harden_data_dir(DATA_DIR):
        raise RuntimeError(f"Не удалось ограничить права доступа (ACL) для {DATA_DIR}.")
    # A second launch must fail at bind before it can touch the first launch's
    # core.pid, probe service, tunnel, or scheduled tasks.
    with ExclusiveThreadingHTTPServer((DAEMON_HOST, DAEMON_PORT), DaemonHandler) as server:
        SUP._log(_startup_message())
        STORE.initialize_profile()
        st = STORE.get_settings()
        SUP._cleanup_orphan_core()
        _ctrl_ref = _install_shutdown_handlers(server)
        try:
            if (st.get("auto_switch") or {}).get("enabled") or int(st.get("sub_refresh_hours") or 0) > 0:
                SUP.start_background_balancer()
            if st.get("auto_connect") and STORE.get_nodes():
                threading.Thread(target=_auto_connect_on_boot, args=(SUP._generation,), daemon=True).start()
            elif ((st.get("auto_switch") or {}).get("enabled")
                  and (st.get("auto_switch") or {}).get("mode", "fastest") != "manual"
                  and STORE.get_nodes()):
                threading.Thread(target=_warmup_balancer_on_boot, args=(SUP._generation,), daemon=True).start()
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
