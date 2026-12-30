from __future__ import annotations

import urllib.parse
from typing import Any

from .uri_fields import _bool_param, _valid_port, make_node_id


def _parse_tuic(uri: str, group: str) -> dict[str, Any]:
    u = urllib.parse.urlparse(uri)
    uuid = urllib.parse.unquote(u.username or "")
    password = urllib.parse.unquote(u.password or "")
    host = u.hostname or ""
    if not host:
        raise ValueError("Пустой хост в TUIC URI")
    port = _valid_port(u.port or 443)
    name = urllib.parse.unquote(u.fragment) if u.fragment else f"TUIC {host}:{port}"
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
    sni = q.get("sni") or host
    alpn = [a.strip() for a in q.get("alpn", "h3").split(",") if a.strip()]
    insecure = _bool_param(q.get("allow_insecure") or q.get("allowInsecure"))

    sb: dict[str, Any] = {
        "type": "tuic",
        "tag": name,
        "server": host,
        "server_port": port,
        "uuid": uuid,
        "password": password,
        "congestion_control": q.get("congestion_control", "bbr"),
        "udp_relay_mode": q.get("udp_relay_mode", "native"),
        "tls": {"enabled": True, "server_name": sni, "alpn": alpn},
    }
    if insecure:
        sb["tls"]["insecure"] = True

    return {
        "id": make_node_id(group, name, host, port, "tuic", f"{sni}"),
        "name": name,
        "group": group,
        "protocol": "tuic",
        "transport": "quic",
        "security": "tls",
        "server": host,
        "server_port": port,
        "engine": "sing-box",
        "supports_xray": False,
        "supports_singbox": True,
        "source_uri": uri,
        "outbound_sb": sb,
        "outbound_xr": None,
    }


def _parse_hysteria2(uri: str, group: str) -> dict[str, Any]:
    u = urllib.parse.urlparse(uri)
    password = urllib.parse.unquote(u.username or "")
    if u.password:
        password = f"{password}:{urllib.parse.unquote(u.password)}"
    host = u.hostname or ""
    if not host:
        raise ValueError("Пустой хост в Hysteria2 URI")
    port = _valid_port(u.port or 443)
    name = urllib.parse.unquote(u.fragment) if u.fragment else f"Hy2 {host}:{port}"
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
    sni = q.get("sni") or host
    insecure = _bool_param(q.get("insecure") or q.get("allowInsecure"))

    sb: dict[str, Any] = {
        "type": "hysteria2",
        "tag": name,
        "server": host,
        "server_port": port,
        "password": password,
        "tls": {"enabled": True, "server_name": sni, "alpn": ["h3"]},
    }
    if insecure:
        sb["tls"]["insecure"] = True
    if q.get("obfs"):
        sb["obfs"] = {"type": q["obfs"], "password": q.get("obfs-password", "")}

    return {
        "id": make_node_id(group, name, host, port, "hysteria2", sni),
        "name": name,
        "group": group,
        "protocol": "hysteria2",
        "transport": "quic",
        "security": "tls",
        "server": host,
        "server_port": port,
        "engine": "sing-box",
        "supports_xray": False,
        "supports_singbox": True,
        "source_uri": uri,
        "outbound_sb": sb,
        "outbound_xr": None,
    }
