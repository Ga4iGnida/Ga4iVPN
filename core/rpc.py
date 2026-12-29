from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests

from .store import DAEMON_PORT, PROBE_PORT, DATA_DIR, ensure_dirs, parse_json

DAEMON_HOST = "127.0.0.1"
PROBE_HOST = "127.0.0.1"

DAEMON_URL = f"http://{DAEMON_HOST}:{DAEMON_PORT}"
PROBE_URL = f"http://{PROBE_HOST}:{PROBE_PORT}"
TOKEN_FILE = DATA_DIR / "api_token.txt"

_THREAD_LOCAL = threading.local()
_TOKEN_LOCK = threading.Lock()
MAX_JSON_BODY_BYTES = 2 * 1024 * 1024


def get_session() -> requests.Session:
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.trust_env = False
        _THREAD_LOCAL.session = sess
    return sess


class ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _read_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def get_or_create_token() -> str:
    with _TOKEN_LOCK:
        ensure_dirs()
        if existing := _read_token():
            return existing
        # The launcher, daemon and probe can all start at once. Serialize only
        # first creation and recovery of a previously empty file across processes.
        with TOKEN_FILE.with_suffix(".lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if existing := _read_token():
                return existing
            token = secrets.token_hex(24)
            fd, tmp = tempfile.mkstemp(dir=TOKEN_FILE.parent, prefix=".token-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(token)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, TOKEN_FILE)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            return token


def host_ok(host_header: str | None, port: int) -> bool:
    """Defense-in-depth against browser DNS rebinding to localhost."""
    if not host_header:
        return True
    h = host_header.strip().lower()
    return h in (f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost")


def auth_ok(header: str | None, token: str) -> bool:
    if not header or not token or not header.isascii() or not token.isascii():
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
    raw_len = handler.headers.get("Content-Length", "0").strip()
    if not raw_len.isascii() or not raw_len.isdigit():
        raise ValueError("Некорректный Content-Length")
    try:
        ln = int(raw_len)
    except ValueError as exc:
        raise ValueError("Некорректный Content-Length") from exc
    if ln > max_bytes:
        raise ValueError("Слишком большой запрос")
    if ln == 0:
        return {}
    raw = handler.rfile.read(ln)
    if len(raw) != ln:
        raise ValueError("Получен неполный запрос")
    try:
        data = parse_json(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Некорректный JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Ожидался JSON-объект")
    return data


def sanitize_node(n: dict[str, Any], probe: dict[str, Any] | None = None) -> dict[str, Any]:
    """Strip credentials before sending node metadata over API/UI."""
    return {
        "id": n.get("id", ""),
        "name": n.get("name") or n.get("id", "Без имени"),
        "group": n.get("group", "Imported"),
        "protocol": n.get("protocol", ""),
        "transport": n.get("transport", ""),
        "security": n.get("security", ""),
        "server": n.get("server", ""),
        "server_port": n.get("server_port", 0),
        "engine": n.get("engine", "sing-box"),
        "supports_xray": bool(n.get("supports_xray", False)),
        "supports_singbox": bool(n.get("supports_singbox", True)),
        "role": n.get("role", "auto") if n.get("role") in ("auto", "relay", "exit") else "auto",
        "probe": probe or {},
    }


def api_request(base_url: str, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
    token = get_or_create_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = f"{base_url}{path}"
    try:
        with get_session().request(
            method.upper(),
            url,
            headers=headers,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            timeout=timeout,
            allow_redirects=False,
        ) as resp:
            try:
                data = resp.json()
            except ValueError:
                return {"ok": False, "error": f"HTTP {resp.status_code} ({base_url})"}
            if not isinstance(data, dict):
                return {"ok": False, "error": f"Некорректный ответ HTTP {resp.status_code} ({base_url})"}
            return data
    except Exception as exc:
        return {"ok": False, "error": f"Сервис недоступен ({base_url}): {exc}"}


def is_service_up(base_url: str, timeout: float = 0.6) -> bool:
    try:
        with get_session().get(f"{base_url}/health", timeout=timeout, allow_redirects=False) as r:
            return r.status_code == 200
    except Exception:
        return False
