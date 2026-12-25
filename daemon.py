"""Ga4iVPN Controller Daemon Microservice (127.0.0.1:17777).
Headless controller managing sing-box.exe / xray.exe single-TUN lifecycle,
nodes, subscriptions, split-tun, auto-switch, and auto-probing via probe_service.py.
Closing GUI or tray NEVER stops this daemon or the active VPN!
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from core.subscriptions import sync_nodes
from core.parsers import fetch_subscription, parse_text_or_config
from core.rpc import DAEMON_HOST, DAEMON_PORT, PROBE_URL, api_request, get_or_create_token, is_service_up, sanitize_node
from core.store import COUNTRY_PRESETS, Store
from core.supervisor import Supervisor
from core.platform import is_admin

TOKEN = get_or_create_token()
STORE = Store()
SUP = Supervisor(STORE)


def _merge_probes(results: dict[str, dict[str, Any]], *, keep_services_on_quick: bool = True) -> None:
    with SUP.lock:
        for nid, res in results.items():
            prev = SUP.last_probe_map.get(nid, {})
            merged = dict(res)
            if keep_services_on_quick and not res.get("services") and prev.get("services"):
                merged["services"] = prev["services"]
            if res.get("perf_ok") is None:
                for key in ("speed_mbps", "ttfb_ms", "perf_ok", "perf_reason"):
                    if key in prev:
                        merged[key] = prev[key]
            SUP.last_probe_map[nid] = merged
        SUP._save_state(connected=SUP.is_running(), node_id=SUP.active_node_id, engine=SUP.active_engine)


def run_probe_via_service(node_ids: list[str] | None, *, full_services: bool, perf_check: bool = False) -> dict[str, Any]:
    if is_service_up(PROBE_URL, timeout=0.6):
        resp = api_request(
            PROBE_URL,
            "POST",
            "/probe",
            {"node_ids": node_ids, "full_services": full_services, "perf_check": perf_check},
            timeout=120.0,
        )
        if resp.get("ok"):
            results = resp.get("results") or {}
            _merge_probes(results, keep_services_on_quick=not full_services)
            return {"ok": True, "results": results, "via": "probe_service"}
    # Graceful fallback if probe microservice isn't running
    if node_ids and len(node_ids) == 1:
        nodes = [n for n in STORE.get_nodes() if n["id"] == node_ids[0]]
        if not nodes:
            return {"ok": False, "results": {}, "via": "fallback"}
        from core.netprobe import probe_nodes
        res = probe_nodes(nodes, STORE.get_settings(), full_services=full_services, perf_check=perf_check)
        _merge_probes(res, keep_services_on_quick=not full_services)
        return {"ok": True, "results": res, "via": "fallback"}
    from core.netprobe import probe_nodes
    nodes = STORE.get_nodes()
    if node_ids:
        want = set(node_ids)
        nodes = [n for n in nodes if n["id"] in want]
    res = probe_nodes(nodes, STORE.get_settings(), full_services=full_services, perf_check=perf_check)
    _merge_probes(res, keep_services_on_quick=not full_services)
    return {"ok": True, "results": res, "via": "fallback"}


def _trigger_auto_probe(node_id: str) -> None:
    def _worker() -> None:
        # Small pause so newly connected core finishes stabilizing routes before check
        time.sleep(1.0)
        if not SUP.is_running() or SUP.active_node_id != node_id:
            return
        auto = STORE.get_settings()["auto_switch"]
        last = SUP.last_probe_map.get(node_id, {})
        fresh = time.time() - last.get("checked_at", 0) < 30
        perf = bool(auto.get("perf_check", True)) and not (fresh and last.get("perf_ok"))
        if fresh and last.get("services") and not perf:
            return
        res = run_probe_via_service([node_id], full_services=True, perf_check=perf)
        if res.get("ok"):
            p = (res.get("results") or {}).get(node_id, {})
            SUP._log(f"Auto-probe done: {p.get('summary', 'OK')}")

    threading.Thread(target=_worker, daemon=True).start()


# Wire supervisor hook so EVERY connect/switch (UI, tray, CLI, auto-switch) triggers auto-probe
SUP.on_connected_hook = _trigger_auto_probe
SUP.external_probe_fn = lambda node_ids, full_services, perf_check=False: run_probe_via_service(
    node_ids, full_services=full_services, perf_check=perf_check
)


def _sanitized_nodes() -> list[dict[str, Any]]:
    return [sanitize_node(n, SUP.last_probe_map.get(n["id"], {})) for n in STORE.get_nodes()]


def _public_settings() -> dict[str, Any]:
    s = STORE.get_settings()
    return {
        "auto_switch": s.get("auto_switch", {}),
        "ping_timeout_sec": s.get("ping_timeout_sec", 5.0),
        "services": s.get("services", []),
        "sing_box_path": s.get("sing_box_path", ""),
        "xray_path": s.get("xray_path", ""),
        "tun_interface": s.get("tun_interface", "ga4ivpn-tun"),
    }


class DaemonHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
            return

    def _auth_ok(self) -> bool:
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def _read_json(self) -> dict[str, Any]:
        ln = int(self.headers.get("Content-Length", "0") or "0")
        if ln <= 0:
            return {}
        return json.loads(self.rfile.read(ln).decode("utf-8"))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            return self._send(200, {"ok": True, "service": "ga4ivpn-daemon", "connected": SUP.is_running()})
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized"})

        if path == "/api/prefs":
            return self._send(200, {"ok": True, "prefs": STORE.get_prefs()})

        if path == "/api/bootstrap":
            return self._send(
                200,
                {
                    "ok": True,
                    "status": SUP.get_status(),
                    "nodes": _sanitized_nodes(),
                    "subs": STORE.get_subs(),
                    "split_tun": STORE.get_split_tun(),
                    "country_presets": COUNTRY_PRESETS,
                    "settings": _public_settings(),
                    "is_admin": is_admin(),
                    "logs": SUP.get_log_tail(80),
                    "probe_service_up": is_service_up(PROBE_URL, 0.4),
                },
            )
        if path == "/api/status":
            return self._send(
                200,
                {
                    "ok": True,
                    "status": SUP.get_status(),
                    "probe_service_up": is_service_up(PROBE_URL, 0.4),
                },
            )
        if path == "/api/nodes":
            return self._send(200, {"ok": True, "nodes": _sanitized_nodes()})
        if path == "/api/logs":
            return self._send(200, {"ok": True, "logs": SUP.get_log_tail(150)})
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized"})
        body = self._read_json()

        if path == "/api/prefs":
            try:
                with SUP.lock:
                    STORE.save_prefs(body)
            except ValueError as exc:
                return self._send(400, {"ok": False, "error": str(exc)})
            return self._send(200, {"ok": True})

        if path == "/api/connect":
            nid = body.get("node_id")
            res = SUP.start(nid)
            return self._send(200, {**res, "nodes": _sanitized_nodes()})

        if path == "/api/disconnect":
            res = SUP.stop()
            return self._send(200, res)

        if path == "/api/toggle":
            nid = body.get("node_id")
            if SUP.is_running() and (nid is None or nid == SUP.active_node_id):
                res = SUP.stop()
            else:
                res = SUP.start(nid)
            return self._send(200, res)

        if path == "/api/node/engine":
            nid = body.get("node_id", "")
            eng = body.get("engine", "")
            if eng not in ("sing-box", "xray"):
                return self._send(400, {"ok": False, "error": "Неверный движок"})
            nodes = STORE.get_nodes()
            target = next((n for n in nodes if n["id"] == nid), None)
            if not target:
                return self._send(404, {"ok": False, "error": "Нода не найдена"})
            if eng == "xray" and not target.get("outbound_xr"):
                return self._send(400, {"ok": False, "error": f"{target['protocol'].upper()} не поддерживается Xray — только sing-box"})
            if eng == "sing-box" and not target.get("supports_singbox", True):
                return self._send(400, {"ok": False, "error": "Эта нода требует Xray (постквантовый REALITY)"})
            target["engine"] = eng
            STORE.save_nodes(nodes)
            return self._send(200, {"ok": True, "nodes": _sanitized_nodes()})

        if path == "/api/node/delete":
            nid = body.get("node_id", "")
            nodes = [n for n in STORE.get_nodes() if n["id"] != nid]
            STORE.save_nodes(nodes)
            return self._send(200, {"ok": True, "nodes": _sanitized_nodes()})

        if path == "/api/group/rename":
            old_name = str(body.get("old_name") or "").strip()
            new_name = str(body.get("new_name") or "").strip()
            if not old_name or not new_name:
                return self._send(400, {"ok": False, "error": "Укажи старое и новое название группы"})
            nodes = STORE.get_nodes()
            changed = 0
            for n in nodes:
                if (n.get("group") or "Imported") == old_name:
                    n["group"] = new_name
                    changed += 1
            if not changed:
                return self._send(404, {"ok": False, "error": "Группа не найдена"})
            STORE.save_nodes(nodes)
            subs = STORE.get_subs()
            for s in subs:
                if s.get("name") == old_name:
                    s["name"] = new_name
            STORE.save_subs(subs)
            return self._send(200, {"ok": True, "changed": changed, "nodes": _sanitized_nodes(), "subs": subs})

        if path == "/api/group/delete":
            gname = str(body.get("name") or "").strip()
            if not gname:
                return self._send(400, {"ok": False, "error": "Укажи название группы"})
            nodes = STORE.get_nodes()
            kept = [n for n in nodes if (n.get("group") or "Imported") != gname]
            removed = len(nodes) - len(kept)
            if not removed:
                return self._send(404, {"ok": False, "error": "Группа не найдена"})
            STORE.save_nodes(kept)
            subs = [s for s in STORE.get_subs() if s.get("name") != gname]
            STORE.save_subs(subs)
            return self._send(200, {"ok": True, "removed": removed, "nodes": _sanitized_nodes(), "subs": subs})

        if path == "/api/group/refresh":
            gname = str(body.get("name") or "").strip()
            subs = STORE.get_subs()
            target = next((s for s in subs if s.get("name") == gname), None)
            if not target:
                return self._send(400, {"ok": False, "error": "У этой группы нет привязанной URL-подписки"})
            try:
                _, parsed = fetch_subscription(target["url"], group=gname)
                nodes = STORE.get_nodes()
                added = sync_nodes(nodes, target, parsed)
            except Exception as exc:
                return self._send(400, {"ok": False, "error": f"Ошибка обновления: {exc}"})
            STORE.save_nodes(nodes)
            STORE.save_subs(subs)
            return self._send(200, {"ok": True, "added": added, "nodes": _sanitized_nodes(), "subs": subs})

        if path == "/api/probe":
            node_ids = body.get("node_ids")
            full_services = bool(body.get("full_services", False))
            perf_check = bool(body.get("perf_check", False))
            res = run_probe_via_service(node_ids, full_services=full_services, perf_check=perf_check)
            return self._send(200, {**res, "nodes": _sanitized_nodes(), "status": SUP.get_status()})

        if path == "/api/balancer/mode":
            mode = str(body.get("mode") or "fastest")
            enabled = body.get("enabled") if "enabled" in body else None
            trigger = bool(body.get("trigger", False))
            res = SUP.set_balancer_mode(mode, enabled=enabled, trigger=trigger)
            code = 200 if res.get("ok") else 400
            return self._send(code, res)

        if path == "/api/balancer/run":
            connect_if_idle = bool(body.get("connect_if_idle", False))
            res = SUP.trigger_balancer(connect_if_idle=connect_if_idle)
            return self._send(200, res)

        if path == "/api/import":
            raw_text = str(body.get("text") or "").strip()
            group_name = str(body.get("group") or "").strip()
            if not raw_text:
                return self._send(400, {"ok": False, "error": "Вставь ссылку, подписку или JSON"})
            try:
                if raw_text.lower().startswith(("http://", "https://")) and "\n" not in raw_text:
                    subs = STORE.get_subs()
                    target = next((s for s in subs if s["url"] == raw_text), None)
                    group_label, parsed = fetch_subscription(raw_text, group=target["name"] if target else group_name or None)
                    if target is None:
                        if any(s["name"] == group_label for s in subs):
                            return self._send(400, {"ok": False, "error": "Выбери другое имя группы для этой подписки"})
                        target = {"url": raw_text, "name": group_label}
                        subs.append(target)
                    nodes = STORE.get_nodes()
                    added = sync_nodes(nodes, target, parsed)
                    STORE.save_nodes(nodes)
                    STORE.save_subs(subs)
                    return self._send(200, {"ok": True, "added": added, "total_parsed": len(parsed),
                                            "group": group_label, "nodes": _sanitized_nodes(), "subs": subs})
                else:
                    group_label = group_name or "Свои ссылки"
                    parsed = parse_text_or_config(raw_text, group=group_label)
                    if not parsed:
                        return self._send(400, {"ok": False, "error": "Формат не распознан (vless/vmess/trojan/tuic/hy2/ss, base64, Clash YAML, sing-box JSON)"})
            except Exception as exc:
                return self._send(400, {"ok": False, "error": f"Ошибка импорта: {exc}"})

            nodes = STORE.get_nodes()
            existing = {n["id"] for n in nodes}
            added = 0
            for n in parsed:
                if n["id"] not in existing:
                    existing.add(n["id"])
                    nodes.append(dict(n, source_id="manual"))
                    added += 1
            STORE.save_nodes(nodes)
            return self._send(
                200,
                {
                    "ok": True,
                    "added": added,
                    "total_parsed": len(parsed),
                    "group": group_label,
                    "nodes": _sanitized_nodes(),
                    "subs": STORE.get_subs(),
                },
            )

        if path == "/api/subs/refresh":
            subs = STORE.get_subs()
            if not subs:
                return self._send(400, {"ok": False, "error": "Нет подписок для обновления"})
            nodes = STORE.get_nodes()
            added = 0
            errors: list[str] = []
            for s in subs:
                try:
                    _, parsed = fetch_subscription(s["url"], group=s.get("name"))
                    added += sync_nodes(nodes, s, parsed)
                except Exception as exc:
                    errors.append(f"{s.get('name')}: {exc}")
            STORE.save_subs(subs)
            STORE.save_nodes(nodes)
            return self._send(200, {"ok": True, "added": added, "errors": errors, "nodes": _sanitized_nodes(), "subs": subs})

        if path == "/api/split-tun":
            saved = STORE.save_split_tun(body)
            reloaded = False
            if SUP.is_running():
                reloaded = bool(SUP.reload_active().get("ok"))
            return self._send(200, {"ok": True, "split_tun": saved, "reloaded": reloaded})

        if path == "/api/settings":
            SUP.save_settings(body)
            return self._send(200, {"ok": True, "settings": _public_settings()})

        if path == "/api/shutdown":
            SUP.shutdown()
            api_request(PROBE_URL, "POST", "/shutdown", {}, timeout=1)
            threading.Thread(target=lambda: (time.sleep(0.2), self.server.shutdown()), daemon=True).start()
            return self._send(200, {"ok": True})

        self._send(404, {"ok": False, "error": "not found"})


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    if (STORE.get_settings().get("auto_switch") or {}).get("enabled"):
        SUP.start_background_balancer()
    server = ThreadingHTTPServer((DAEMON_HOST, DAEMON_PORT), DaemonHandler)
    if sys.stdout:
        print(f"[ga4ivpn-daemon] listening on http://{DAEMON_HOST}:{DAEMON_PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SUP.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
