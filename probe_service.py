"""Ga4iVPN Probe Microservice (127.0.0.1:17778).
Standalone HTTP service responsible strictly for:
  - Pure HTTP 204 node latency probes (no ICMP/TCP)
  - 5-service availability checks (GPT, Gemini, DeepSeek, YouTube, Steam)
Always binds probes to the real physical interface so results NEVER pass through an active TUN.
"""
from __future__ import annotations

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from core.netprobe import cleanup_stale_probe_configs, get_cached_physical_interface, probe_nodes
from core.rpc import PROBE_HOST, PROBE_PORT, auth_ok, get_or_create_token, read_json_body, send_json
from core.store import Store

STORE = Store()
TOKEN = get_or_create_token()
_PROBE_SEM = threading.BoundedSemaphore(1)


class ProbeHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/health":
            return send_json(
                self,
                200,
                {"ok": True, "service": "ga4ivpn-probe", "phys": get_cached_physical_interface()},
            )
        send_json(self, 404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if not auth_ok(self.headers.get("Authorization"), TOKEN):
            return send_json(self, 401, {"ok": False, "error": "unauthorized"})
        if self.path == "/shutdown":
            send_json(self, 200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        try:
            body = read_json_body(self)
        except ValueError as exc:
            return send_json(self, 400, {"ok": False, "error": str(exc)})

        if self.path == "/probe":
            node_ids = body.get("node_ids")
            if node_ids is not None and (
                not isinstance(node_ids, list) or not all(isinstance(i, str) for i in node_ids)
            ):
                return send_json(self, 400, {"ok": False, "error": "node_ids должен быть списком строк"})
            full_services = bool(body.get("full_services", True))
            perf_check = bool(body.get("perf_check", False))
            settings = STORE.get_settings()
            nodes = STORE.get_nodes()
            if node_ids:
                want = set(node_ids)
                nodes = [n for n in nodes if n["id"] in want]
            if not nodes:
                return send_json(self, 200, {"ok": True, "results": {}})
            if not _PROBE_SEM.acquire(timeout=30):
                return send_json(self, 429, {"ok": False, "error": "Служба замеров занята, повторите позже"})
            try:
                results = probe_nodes(nodes, settings, full_services=full_services, perf_check=perf_check)
            finally:
                _PROBE_SEM.release()
            return send_json(self, 200, {"ok": True, "results": results})

        send_json(self, 404, {"ok": False, "error": "not found"})


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    cleanup_stale_probe_configs()
    server = ThreadingHTTPServer((PROBE_HOST, PROBE_PORT), ProbeHandler)
    server.daemon_threads = True
    if sys.stdout:
        print(f"[ga4ivpn-probe] listening on http://{PROBE_HOST}:{PROBE_PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        cleanup_stale_probe_configs()
        server.server_close()


if __name__ == "__main__":
    main()
