from __future__ import annotations

import json
import urllib.parse
from typing import Any

from .uri_fields import _b64_decode, _bool_param, _valid_port, make_node_id


def _parse_vless(uri: str, group: str) -> dict[str, Any]:
    u = urllib.parse.urlparse(uri)
    uuid = urllib.parse.unquote(u.username or "")
    host = u.hostname or ""
    if not host:
        raise ValueError("Пустой хост в VLESS URI")
    port = _valid_port(u.port or 443)
    name = urllib.parse.unquote(u.fragment) if u.fragment else f"VLESS {host}:{port}"
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}

    net_type = q.get("type", "tcp").lower()
    security = q.get("security", "none").lower()
    sni = q.get("sni") or q.get("peer") or host
    fp = q.get("fp") or "chrome"
    alpn = [a.strip() for a in q.get("alpn", "").split(",") if a.strip()]
    flow = q.get("flow", "")
    insecure = _bool_param(q.get("allowInsecure") or q.get("allow_insecure") or q.get("insecure"))
    has_pq = _bool_param(q.get("support-x25519mlkem768")) or bool(q.get("pqv"))

    # Sing-box outbound
    sb: dict[str, Any] = {
        "type": "vless",
        "tag": name,
        "server": host,
        "server_port": port,
        "uuid": uuid,
    }
    if flow:
        sb["flow"] = flow
    if security in ("tls", "reality"):
        tls: dict[str, Any] = {"enabled": True, "server_name": sni}
        if insecure:
            tls["insecure"] = True
        if alpn:
            tls["alpn"] = alpn
        if fp:
            tls["utls"] = {"enabled": True, "fingerprint": fp}
        if security == "reality":
            tls["reality"] = {
                "enabled": True,
                "public_key": q.get("pbk", ""),
                "short_id": q.get("sid", ""),
            }
        sb["tls"] = tls

    if net_type == "ws":
        tr: dict[str, Any] = {"type": "ws", "path": q.get("path", "/")}
        ws_host = q.get("host")
        if ws_host:
            tr["headers"] = {"Host": ws_host}
        sb["transport"] = tr
    elif net_type == "grpc":
        sb["transport"] = {"type": "grpc", "service_name": q.get("serviceName") or q.get("service_name") or ""}
    elif net_type in ("httpupgrade",):
        tr = {"type": "httpupgrade", "path": q.get("path", "/")}
        if q.get("host"):
            tr["host"] = q["host"]
        sb["transport"] = tr

    # Xray outbound (preserves REALITY PQ flags like support-x25519mlkem768 / spiderX)
    user_obj: dict[str, Any] = {"id": uuid, "encryption": q.get("encryption", "none")}
    if flow:
        user_obj["flow"] = flow
    xr_stream: dict[str, Any] = {"network": net_type, "security": security if security in ("tls", "reality") else "none"}
    if security == "tls":
        tls_settings: dict[str, Any] = {"serverName": sni, "allowInsecure": insecure}
        if alpn:
            tls_settings["alpn"] = alpn
        if fp:
            tls_settings["fingerprint"] = fp
        xr_stream["tlsSettings"] = tls_settings
    elif security == "reality":
        reality_settings: dict[str, Any] = {
            "serverName": sni,
            "fingerprint": fp or "chrome",
            "publicKey": q.get("pbk", ""),
            "shortId": q.get("sid", ""),
            "spiderX": q.get("spx", "/"),
        }
        if q.get("pqv"):
            reality_settings["mldsa65Verify"] = q["pqv"]
        xr_stream["realitySettings"] = reality_settings

    if net_type == "ws":
        ws_s: dict[str, Any] = {"path": q.get("path", "/")}
        if q.get("host"):
            ws_s["host"] = q["host"]
            ws_s["headers"] = {"Host": q["host"]}
        xr_stream["wsSettings"] = ws_s
    elif net_type == "grpc":
        xr_stream["grpcSettings"] = {"serviceName": q.get("serviceName") or q.get("service_name") or ""}
    elif net_type == "httpupgrade":
        hu_s: dict[str, Any] = {"path": q.get("path", "/")}
        if q.get("host"):
            hu_s["host"] = q["host"]
        xr_stream["httpupgradeSettings"] = hu_s
    elif net_type in ("xhttp", "splithttp"):
        xr_stream["network"] = "xhttp"
        xh_s: dict[str, Any] = {"path": q.get("path", "/")}
        if q.get("host"):
            xh_s["host"] = q["host"]
        if q.get("mode"):
            xh_s["mode"] = q["mode"]
        xr_stream["xhttpSettings"] = xh_s

    xr: dict[str, Any] = {
        "tag": "proxy",
        "protocol": "vless",
        "settings": {"address": host, "port": port, **user_obj},
        "streamSettings": xr_stream,
    }

    xray_only = has_pq or net_type in ("xhttp", "splithttp")
    engine = "xray" if xray_only else "sing-box"
    extra = f"{net_type}|{security}|{q.get('path','')}|{q.get('sid','')}|{q.get('spx','')}"
    return {
        "id": make_node_id(group, name, host, port, "vless", extra),
        "name": name,
        "group": group,
        "protocol": "vless",
        "transport": net_type,
        "security": security,
        "server": host,
        "server_port": port,
        "engine": engine,
        "supports_xray": True,
        "supports_singbox": not xray_only,
        "source_uri": uri,
        "outbound_sb": None if xray_only else sb,
        "outbound_xr": xr,
    }


def _parse_vmess(uri: str, group: str) -> dict[str, Any]:
    raw = uri[len("vmess://"):]
    data = json.loads(_b64_decode(raw))
    if not isinstance(data, dict):
        raise ValueError("Некорректный формат VMess JSON")
    host = str(data.get("add", "")).strip()
    if not host:
        raise ValueError("Пустой хост в VMess URI")
    port = _valid_port(data.get("port", 443))
    uuid = str(data.get("id", ""))
    aid = int(data.get("aid", 0) or 0)
    scy = str(data.get("scy") or "auto")
    net = str(data.get("net") or "tcp").lower()
    tls_flag = str(data.get("tls", "")).lower() == "tls"
    sni = str(data.get("sni") or data.get("host") or host)
    name = str(data.get("ps") or f"VMess {host}:{port}")
    path = str(data.get("path") or "/")
    ws_host = str(data.get("host") or "")
    fp = str(data.get("fp") or "chrome")
    alpn = [a.strip() for a in str(data.get("alpn", "")).split(",") if a.strip()]

    sb: dict[str, Any] = {
        "type": "vmess",
        "tag": name,
        "server": host,
        "server_port": port,
        "uuid": uuid,
        "security": scy,
        "alter_id": aid,
    }
    if tls_flag:
        tls: dict[str, Any] = {"enabled": True, "server_name": sni, "utls": {"enabled": True, "fingerprint": fp}}
        if alpn:
            tls["alpn"] = alpn
        sb["tls"] = tls
    if net == "ws":
        tr: dict[str, Any] = {"type": "ws", "path": path}
        if ws_host:
            tr["headers"] = {"Host": ws_host}
        sb["transport"] = tr
    elif net == "grpc":
        sb["transport"] = {"type": "grpc", "service_name": path}

    xr_stream: dict[str, Any] = {"network": net, "security": "tls" if tls_flag else "none"}
    if tls_flag:
        ts: dict[str, Any] = {"serverName": sni, "fingerprint": fp}
        if alpn:
            ts["alpn"] = alpn
        xr_stream["tlsSettings"] = ts
    if net == "ws":
        ws_s: dict[str, Any] = {"path": path}
        if ws_host:
            ws_s["host"] = ws_host
            ws_s["headers"] = {"Host": ws_host}
        xr_stream["wsSettings"] = ws_s
    elif net == "grpc":
        xr_stream["grpcSettings"] = {"serviceName": path}

    xr: dict[str, Any] = {
        "tag": "proxy",
        "protocol": "vmess",
        "settings": {"address": host, "port": port, "id": uuid, "alterId": aid, "security": scy},
        "streamSettings": xr_stream,
    }
    return {
        "id": make_node_id(group, name, host, port, "vmess", f"{net}|{path}"),
        "name": name,
        "group": group,
        "protocol": "vmess",
        "transport": net,
        "security": "tls" if tls_flag else "none",
        "server": host,
        "server_port": port,
        "engine": "sing-box",
        "supports_xray": True,
        "supports_singbox": True,
        "source_uri": uri,
        "outbound_sb": sb,
        "outbound_xr": xr,
    }
