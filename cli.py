"""Tiny CLI client for Ga4iVPN microservices (talks purely over HTTP API).
Usage:
  python cli.py status
  python cli.py nodes
  python cli.py start [node_id]
  python cli.py stop
  python cli.py probe [node_id]
  python cli.py services <node_id>
  python cli.py update
  python cli.py shutdown
"""
from __future__ import annotations

import json
import sys

import requests
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = ROOT / "data" / "api_token.txt"
DAEMON_URL = "http://127.0.0.1:17777"


def call(method: str, path: str, body: dict | None = None, timeout: float = 90.0) -> dict:
    tok = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
    r = requests.request(
        method,
        f"{DAEMON_URL}{path}",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        timeout=timeout,
    )
    return r.json()


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    arg = sys.argv[2] if len(sys.argv) > 2 else None
    if cmd == "status":
        print(json.dumps(call("GET", "/api/status"), ensure_ascii=False, indent=2))
    elif cmd == "nodes":
        res = call("GET", "/api/nodes")
        for n in res.get("nodes") or []:
            p = n.get("probe") or {}
            ms = p.get("http204_ms")
            print(f"{n['id']:18} [{n['group']:14}] [{n['engine']:8}] {str(ms)+'ms' if ms else '---':7} {n['name']}")
    elif cmd == "start":
        print(json.dumps(call("POST", "/api/connect", {"node_id": arg}), ensure_ascii=False, indent=2))
    elif cmd == "stop":
        print(json.dumps(call("POST", "/api/disconnect", {}), ensure_ascii=False, indent=2))
    elif cmd == "probe":
        ids = [arg] if arg else None
        print(json.dumps(call("POST", "/api/probe", {"node_ids": ids, "full_services": False}), ensure_ascii=False, indent=2))
    elif cmd == "services":
        if not arg:
            print("Usage: python cli.py services <node_id>")
            sys.exit(1)
        print(json.dumps(call("POST", "/api/probe", {"node_ids": [arg], "full_services": True}), ensure_ascii=False, indent=2))
    elif cmd == "update":
        print(json.dumps(call("GET", "/api/update", timeout=15.0), ensure_ascii=False, indent=2))
    elif cmd == "shutdown":
        print(json.dumps(call("POST", "/api/shutdown", {}), ensure_ascii=False, indent=2))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
