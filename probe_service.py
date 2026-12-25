"""Ga4iVPN Probe Microservice (127.0.0.1:17778).
Standalone HTTP service responsible strictly for:
  - Pure HTTP 204 node latency probes (no ICMP/TCP)
  - 5-service availability checks (GPT, Gemini, DeepSeek, YouTube, Steam)
Always binds probes to the real physical interface so results NEVER pass through an active TUN.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from core.netprobe import detect_physical_interface, probe_nodes
from core.rpc import PROBE_HOST, PROBE_PORT, get_or_create_token
from core.store import Store

STORE = Store()
TOKEN = get_or_create_token()


class ProbeHandler(BaseHTTPRequestHandler):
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
        if self.path == "/health":
            return self._send(200, {"ok": True, "service": "ga4ivpn-probe", "phys": detect_physical_interface()})
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized"})
        if self.path == "/shutdown":
            self._send(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        body = self._read_json()
        settings = STORE.get_settings()

        if self.path == "/probe":
            node_ids = body.get("node_ids")
            full_services = bool(body.get("full_services", True))
            perf_check = bool(body.get("perf_check", False))
            nodes = STORE.get_nodes()
            if node_ids:
                want = set(node_ids)
                nodes = [n for n in nodes if n["id"] in want]
            if not nodes:
                return self._send(200, {"ok": True, "results": {}})
            results = probe_nodes(nodes, settings, full_services=full_services, perf_check=perf_check)
            return self._send(200, {"ok": True, "results": results})

        self._send(404, {"ok": False, "error": "not found"})


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    server = ThreadingHTTPServer((PROBE_HOST, PROBE_PORT), ProbeHandler)
    if sys.stdout:
        print(f"[ga4ivpn-probe] listening on http://{PROBE_HOST}:{PROBE_PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
