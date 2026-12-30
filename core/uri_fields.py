from __future__ import annotations

import base64
import hashlib
from typing import Any


def _valid_port(val: Any) -> int:
    port = int(val)
    if not (1 <= port <= 65535):
        raise ValueError(f"Некорректный порт: {port}")
    return port


def _b64_decode(s: str) -> str:
    raw = s.strip().replace("\r", "").replace("\n", "")
    # URL-safe variants too
    pad = (-len(raw)) % 4
    raw += "=" * pad
    try:
        return base64.b64decode(raw).decode("utf-8", errors="ignore")
    except Exception:
        return base64.urlsafe_b64decode(raw).decode("utf-8", errors="ignore")


def make_node_id(group: str, name: str, server: str, port: int, proto: str, extra: str = "") -> str:
    h = hashlib.sha1(f"{group}|{name}|{server}|{port}|{proto}|{extra}".encode("utf-8")).hexdigest()[:10]
    return f"{proto}-{h}"


def _bool_param(val: Any) -> bool:
    return str(val).strip().lower() in ("1", "true", "yes", "on")
