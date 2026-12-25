from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler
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
_TOKEN_LOCK = threading.Lock()
MAX_JSON_BODY_BYTES = 2 * 1024 * 1024


def get_or_create_token() -> str:
    with _TOKEN_LOCK:
        ensure_dirs()
        if TOKEN_FILE.exists():
            tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if tok:
                return tok
        tok = secrets.token_hex(24)
        tmp = TOKEN_FILE.with_name(f".{TOKEN_FILE.name}.{os.getpid()}.tmp")
        tmp.write_text(tok, encoding="utf-8")
        os.replace(tmp, TOKEN_FILE)
        return tok


def auth_ok(header: str | None, token: str) -> bool:
    if not header or not token:
        return False
    return hmac.compare_digest(header, f"Bearer {token}")


def send_json(handler: BaseHTTPRequestHandler, code: int, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
        return


def read_json_body(handler: BaseHTTPRequestHandler, max_bytes: int = MAX_JSON_BODY_BYTES) -> dict[str, Any]:
    raw_len = handler.headers.get("Content-Length", "0")
    try:
        ln = int(raw_len or "0")
    except ValueError as exc:
        raise ValueError("Некорректный Content-Length") from exc
    if ln < 0 or ln > max_bytes:
        raise ValueError("Слишком большой запрос")
    if ln == 0:
        return {}
    try:
        data = json.loads(handler.rfile.read(ln).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Некорректный JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Ожидался JSON-объект")
    return data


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
