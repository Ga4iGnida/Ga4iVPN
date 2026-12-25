from __future__ import annotations

import json
import secrets
from typing import Any

import requests

from .store import DATA_DIR, ensure_dirs

DAEMON_HOST = "127.0.0.1"
DAEMON_PORT = 17777
PROBE_HOST = "127.0.0.1"
PROBE_PORT = 17778

DAEMON_URL = f"http://{DAEMON_HOST}:{DAEMON_PORT}"
PROBE_URL = f"http://{PROBE_HOST}:{PROBE_PORT}"
TOKEN_FILE = DATA_DIR / "api_token.txt"

_SESSION = requests.Session()
_SESSION.trust_env = False


def get_or_create_token() -> str:
    ensure_dirs()
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_hex(24)
    TOKEN_FILE.write_text(tok, encoding="utf-8")
    return tok


def sanitize_node(n: dict[str, Any], probe: dict[str, Any] | None = None) -> dict[str, Any]:
    """Strip credentials before sending node metadata over API/UI."""
    return {
        "id": n["id"],
        "name": n["name"],
        "group": n.get("group", "Imported"),
        "protocol": n.get("protocol", ""),
        "transport": n.get("transport", ""),
        "security": n.get("security", ""),
        "server": n.get("server", ""),
        "server_port": n.get("server_port", 0),
        "engine": n.get("engine", "sing-box"),
        "supports_xray": bool(n.get("supports_xray", False)),
        "supports_singbox": bool(n.get("supports_singbox", True)),
        "probe": probe or {},
    }


def api_request(base_url: str, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
    token = get_or_create_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = f"{base_url}{path}"
    try:
        resp = _SESSION.request(
            method.upper(),
            url,
            headers=headers,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            timeout=timeout,
        )
        return resp.json()
    except Exception as exc:
        return {"ok": False, "error": f"Сервис недоступен ({base_url}): {exc}"}


def is_service_up(base_url: str, timeout: float = 0.6) -> bool:
    try:
        r = _SESSION.get(f"{base_url}/health", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False
