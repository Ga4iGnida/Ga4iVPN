"""Ga4iVPN Probe Microservice (127.0.0.1:17778).
Standalone HTTP service responsible strictly for:
  - Pure HTTP 204 node latency probes (no ICMP/TCP)
  - 5-service availability checks (GPT, Gemini, DeepSeek, YouTube, Steam)
Always binds probes to the real physical interface so results NEVER pass through an active TUN.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

if __name__ == "__main__" and Path(__file__).resolve().with_name(".git").exists():
    os.environ.setdefault("GA4I_DEV", "1")

from core.netprobe import cleanup_stale_probe_configs, probe_nodes, stop_active_probes
from core.platform import running_game
from core.rpc import DAEMON_HOST, DAEMON_PORT, PROBE_HOST, PROBE_PORT, ExclusiveThreadingHTTPServer, auth_ok, get_or_create_token, host_ok, read_json_body, send_json
from core.store import Store

STORE = Store()
TOKEN = get_or_create_token()
_PROBE_SEM = threading.BoundedSemaphore(1)


class ProbeHandler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if not host_ok(self.headers.get("Host"), self.server.server_port):
            return send_json(self, 403, {"ok": False, "error": "forbidden host"})
        path = urlparse(self.path).path
        if path == "/health":
            return send_json(self, 200, {"ok": True, "service": "ga4ivpn-probe"})
        send_json(self, 404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if not host_ok(self.headers.get("Host"), self.server.server_port):
            return send_json(self, 403, {"ok": False, "error": "forbidden host"})
        path = urlparse(self.path).path
        if not auth_ok(self.headers.get("Authorization"), TOKEN):
            return send_json(self, 401, {"ok": False, "error": "unauthorized"})
        if path == "/shutdown":
            send_json(self, 200, {"ok": True})
            threading.Thread(target=lambda: (stop_active_probes(), self.server.shutdown()), daemon=True).start()
            return
        try:
            body = read_json_body(self)
        except ValueError as exc:
            return send_json(self, 400, {"ok": False, "error": str(exc)})

        if path == "/probe":
            node_ids = body.get("node_ids")
            if node_ids is not None and (
                not isinstance(node_ids, list) or not all(isinstance(i, str) for i in node_ids)
            ):
                return send_json(self, 400, {"ok": False, "error": "node_ids должен быть списком строк"})
            full_services = bool(body.get("full_services", True))
            perf_check = bool(body.get("perf_check", False))
            relay_node_id = body.get("relay_node_id")
            if relay_node_id is not None and not isinstance(relay_node_id, str):
                return send_json(self, 400, {"ok": False, "error": "relay_node_id должен быть строкой"})
            settings = STORE.get_settings()
            expected = (settings.get("ru_relay") or {}).get("relay_node_id")
            if settings.get("routing_profile") == "ru_relay" and (not expected or relay_node_id != expected):
                return send_json(self, 400, {"ok": False, "error": "Нужен выбранный RU Relay"})
            if node_ids == []:
                return send_json(self, 200, {"ok": True, "results": {}})
            if not _PROBE_SEM.acquire(timeout=30):
                return send_json(self, 429, {"ok": False, "error": "Служба замеров занята, повторите позже"})
            relay_probe: dict[str, Any] = {}
            try:
                # The queue can hold a request across a settings change.
                current = STORE.get_settings()
                if (current.get("routing_profile") != settings.get("routing_profile")
                        or current.get("ru_relay") != settings.get("ru_relay")):
                    return send_json(self, 409, {"ok": False, "error": "Маршрут изменился до начала проверки"})
                # Read node keys only after acquiring the slot. A subscription may
                # have rotated credentials or removed a relay while this request waited.
                all_nodes = STORE.get_nodes()
                relay_node = None
                if relay_node_id:
                    relay_node = next((n for n in all_nodes if n["id"] == relay_node_id), None)
                    if not relay_node or not ((relay_node.get("supports_singbox", True) and relay_node.get("outbound_sb")) or relay_node.get("outbound_xr")):
                        return send_json(self, 400, {"ok": False, "error": "Выбранный RU Relay не найден или не поддерживается ни одним ядром"})
                nodes = all_nodes
                if node_ids is not None:
                    want = set(node_ids)
                    nodes = [n for n in all_nodes if n["id"] in want]
                if not nodes and not relay_node:
                    return send_json(self, 200, {"ok": True, "results": {}})
                light_only = False
                auto = current.get("auto_switch") or {}
                if body.get("after_connect") and (full_services or perf_check) and auto.get("game_mode"):
                    try:
                        light_only = bool(running_game(auto.get("game_processes") or []))
                    except OSError:
                        light_only = True
                    if light_only:
                        full_services = perf_check = False
                results = probe_nodes(
                    nodes,
                    current,
                    full_services=full_services,
                    perf_check=perf_check,
                    relay_node=relay_node,
                    relay_result=relay_probe if relay_node else None,
                )
            finally:
                _PROBE_SEM.release()
            payload: dict[str, Any] = {"ok": True, "results": results}
            if light_only:
                payload["light_only"] = True
            if relay_node:
                payload["relay_probe"] = relay_probe
            return send_json(self, 200, payload)

        send_json(self, 404, {"ok": False, "error": "not found"})


def _watch_daemon(server: ExclusiveThreadingHTTPServer) -> None:
    """Exit automatically if daemon dies (e.g. hard-killed from Task Manager)."""
    seen = False
    misses = 0
    while True:
        time.sleep(2.0)
        alive = False
        try:
            with socket.create_connection((DAEMON_HOST, DAEMON_PORT), timeout=0.15):
                alive = True
        except OSError:
            pass
        if alive:
            seen = True
            misses = 0
        elif seen:
            misses += 1
            if misses >= 3:
                stop_active_probes()
                server.shutdown()
                return


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    with ExclusiveThreadingHTTPServer((PROBE_HOST, PROBE_PORT), ProbeHandler) as server:
        cleanup_stale_probe_configs()
        threading.Thread(target=_watch_daemon, args=(server,), daemon=True).start()
        if sys.stdout:
            print(f"[ga4ivpn-probe] listening on http://{PROBE_HOST}:{PROBE_PORT}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop_active_probes()
            cleanup_stale_probe_configs()


if __name__ == "__main__":
    main()
