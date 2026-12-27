"""Tiny CLI client for Ga4iVPN microservices (talks purely over HTTP API).
Usage:
  python cli.py status
  python cli.py nodes
  python cli.py start [node_id]
  python cli.py stop
  python cli.py restore-internet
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

import os

if __name__ == "__main__" and Path(__file__).resolve().with_name(".git").exists():
    os.environ.setdefault("GA4I_DEV", "1")

from core.rpc import DAEMON_URL
from core.store import DATA_DIR

TOKEN_FILE = DATA_DIR / "api_token.txt"


def call(method: str, path: str, body: dict | None = None, timeout: float = 90.0) -> dict:
    if not TOKEN_FILE.exists():
        print(f"Ошибка: токен не найден ({TOKEN_FILE}). Сначала запустите start.bat.", file=sys.stderr)
        sys.exit(1)
    tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
    try:
        with requests.Session() as sess:
            sess.trust_env = False
            with sess.request(
                method,
                f"{DAEMON_URL}{path}",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                data=json.dumps(body).encode("utf-8") if body is not None else None,
                timeout=timeout,
            ) as r:
                try:
                    data = r.json()
                except ValueError:
                    print(f"Ошибка: HTTP {r.status_code} от {DAEMON_URL}{path}", file=sys.stderr)
                    sys.exit(1)
                if r.status_code >= 400 and isinstance(data, dict) and data.get("error"):
                    print(f"Ошибка (HTTP {r.status_code}): {data['error']}", file=sys.stderr)
                    sys.exit(1)
                return data
    except requests.RequestException as exc:
        print(f"Ошибка связи с демоном ({DAEMON_URL}): {exc}", file=sys.stderr)
        sys.exit(1)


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
            role = f" [{n['role']}]" if n.get("role") in ("relay", "exit") else ""
            print(f"{n['id']:18} [{n['group']:14}] [{n['engine']:8}] {str(ms)+'ms' if ms else '---':7} {n['name']}{role}")
    elif cmd == "start":
        print(json.dumps(call("POST", "/api/connect", {"node_id": arg}), ensure_ascii=False, indent=2))
    elif cmd == "restore-internet":
        result = call("POST", "/api/restore-internet", {}, timeout=30)
        if not result.get("ok") or result.get("kill_switch_active") is not False:
            sys.exit(1)
        print("Ga4iVPN disconnected. Kill Switch OFF.")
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
