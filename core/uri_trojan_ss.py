from __future__ import annotations

import urllib.parse
from typing import Any

from .uri_fields import _b64_decode, _bool_param, _valid_port, make_node_id


def _parse_trojan(uri: str, group: str) -> dict[str, Any]:
    u = urllib.parse.urlparse(uri)
    password = urllib.parse.unquote(u.username or "")
    host = u.hostname or ""
    if not host:
        raise ValueError("Пустой хост в Trojan URI")
    port = _valid_port(u.port or 443)
    name = urllib.parse.unquote(u.fragment) if u.fragment else f"Trojan {host}:{port}"
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
    net = q.get("type", "tcp").lower()
    sni = q.get("sni") or q.get("peer") or host
    fp = q.get("fp") or "chrome"
    alpn = [a.strip() for a in q.get("alpn", "").split(",") if a.strip()]
    insecure = _bool_param(q.get("allowInsecure") or q.get("allow_insecure"))

    sb: dict[str, Any] = {
        "type": "trojan",
        "tag": name,
        "server": host,
        "server_port": port,
        "password": password,
        "tls": {"enabled": True, "server_name": sni, "utls": {"enabled": True, "fingerprint": fp}},
    }
    if insecure:
        sb["tls"]["insecure"] = True
    if alpn:
        sb["tls"]["alpn"] = alpn
    if net == "ws":
        tr: dict[str, Any] = {"type": "ws", "path": q.get("path", "/")}
        if q.get("host"):
            tr["headers"] = {"Host": q["host"]}
        sb["transport"] = tr
    elif net == "grpc":
        sb["transport"] = {"type": "grpc", "service_name": q.get("serviceName") or q.get("service_name") or ""}

    xr_stream: dict[str, Any] = {"network": net, "security": "tls", "tlsSettings": {"serverName": sni, "allowInsecure": insecure, "fingerprint": fp}}
    if alpn:
        xr_stream["tlsSettings"]["alpn"] = alpn
    if net == "ws":
        ws_s: dict[str, Any] = {"path": q.get("path", "/")}
        if q.get("host"):
            ws_s["host"] = q["host"]
            ws_s["headers"] = {"Host": q["host"]}
        xr_stream["wsSettings"] = ws_s
    elif net == "grpc":
        xr_stream["grpcSettings"] = {"serviceName": q.get("serviceName") or q.get("service_name") or ""}

    xr: dict[str, Any] = {
        "tag": "proxy",
        "protocol": "trojan",
        "settings": {"address": host, "port": port, "password": password},
        "streamSettings": xr_stream,
    }
    return {
        "id": make_node_id(group, name, host, port, "trojan", f"{net}|{q.get('serviceName','')}"),
        "name": name,
        "group": group,
        "protocol": "trojan",
        "transport": net,
        "security": "tls",
        "server": host,
        "server_port": port,
        "engine": "sing-box",
        "supports_xray": True,
        "supports_singbox": True,
        "source_uri": uri,
        "outbound_sb": sb,
        "outbound_xr": xr,
    }


def _parse_ss(uri: str, group: str) -> dict[str, Any]:
    u = urllib.parse.urlparse(uri)
    name = urllib.parse.unquote(u.fragment) if u.fragment else "SS"
    if u.hostname and u.port and u.username:
        user_info = urllib.parse.unquote(u.username)
        if ":" not in user_info:
            user_info = _b64_decode(user_info)
        method, _, password = user_info.partition(":")
        host, port = u.hostname, _valid_port(u.port)
    else:
        body = uri[len("ss://"):].split("#", 1)[0]
        decoded = _b64_decode(body)
        creds, _, addr = decoded.rpartition("@")
        method, _, password = creds.partition(":")
        host, _, port_s = addr.rpartition(":")
        if not host:
            raise ValueError("Пустой хост в SS URI")
        port = _valid_port(port_s)
    if name == "SS":
        name = f"SS {host}:{port}"

    sb = {"type": "shadowsocks", "tag": name, "server": host, "server_port": port, "method": method, "password": password}
    xr = {
        "tag": "proxy",
        "protocol": "shadowsocks",
        "settings": {"address": host, "port": port, "method": method, "password": password},
    }
    return {
        "id": make_node_id(group, name, host, port, "shadowsocks", method),
        "name": name,
        "group": group,
        "protocol": "shadowsocks",
        "transport": "tcp",
        "security": "none",
        "server": host,
        "server_port": port,
        "engine": "sing-box",
        "supports_xray": True,
        "supports_singbox": True,
        "source_uri": uri,
        "outbound_sb": sb,
        "outbound_xr": xr,
    }
