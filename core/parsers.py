from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import socket
import urllib.parse
from typing import Any

import requests
import yaml

MAX_SUBSCRIPTION_BYTES = 5 * 1024 * 1024
MAX_PARSE_DEPTH = 3


def _valid_port(val: Any) -> int:
    port = int(val)
    if not (1 <= port <= 65535):
        raise ValueError(f"Некорректный порт: {port}")
    return port


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_SB_ALLOWED_TYPES = {"vless", "vmess", "trojan", "tuic", "hysteria2", "shadowsocks"}
_XR_ALLOWED_PROTOCOLS = {"vless", "vmess", "trojan", "shadowsocks"}
_SB_FORBIDDEN_FIELDS = {
    "bind_interface", "detour", "routing_mark", "inet4_bind_address", "inet6_bind_address",
    "domain_resolver", "domain_strategy", "bind_address_no_port",
}
_XR_FORBIDDEN_FIELDS = {"sendThrough", "proxySettings"}


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return True
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


def is_safe_remote_url(url: str, *, resolve_dns: bool = False) -> bool:
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host = u.hostname.strip().lower().rstrip(".")
    if not host or host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
        return False
    # Handle standard IPv4/IPv6 literals (including IPv4-mapped IPv6).
    try:
        return not _is_blocked_ip(ipaddress.ip_address(host))
    except ValueError:
        pass
    # Handle legacy decimal/octal/hex IPv4 forms such as 2130706433 or 0x7f000001.
    try:
        packed = socket.inet_aton(host)
        return not _is_blocked_ip(ipaddress.IPv4Address(packed))
    except OSError:
        pass
    if resolve_dns:
        port = u.port or (443 if u.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except ValueError:
                return False
            if _is_blocked_ip(ip):
                return False
    return True


_is_safe_sub_url = is_safe_remote_url


def _sanitize_sb_outbound(ob: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in json.loads(json.dumps(ob)).items() if k not in _SB_FORBIDDEN_FIELDS}
    tls = clean.get("tls")
    if isinstance(tls, dict):
        tls.pop("certificate_path", None)
        tls.pop("key_path", None)
        ech = tls.get("ech")
        if isinstance(ech, dict):
            ech.pop("config_path", None)
            ech.pop("key_path", None)
    return clean


def _sanitize_xr_outbound(ob: dict[str, Any]) -> dict[str, Any]:
    clean = {k: v for k, v in json.loads(json.dumps(ob)).items() if k not in _XR_FORBIDDEN_FIELDS}
    stream = clean.get("streamSettings")
    if isinstance(stream, dict):
        stream.pop("uds", None)
        sockopt = stream.get("sockopt")
        if isinstance(sockopt, dict):
            sockopt.pop("interface", None)
            sockopt.pop("mark", None)
            sockopt.pop("dialerProxy", None)
        tls_s = stream.get("tlsSettings")
        if isinstance(tls_s, dict):
            tls_s.pop("certificates", None)
    return clean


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


def parse_uri(uri: str, group: str = "Imported") -> dict[str, Any] | None:
    s = uri.strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith("vless://"):
        return _parse_vless(s, group)
    if low.startswith("vmess://"):
        return _parse_vmess(s, group)
    if low.startswith("trojan://"):
        return _parse_trojan(s, group)
    if low.startswith("tuic://"):
        return _parse_tuic(s, group)
    if low.startswith("hysteria2://") or low.startswith("hy2://"):
        return _parse_hysteria2(s, group)
    if low.startswith("ss://"):
        return _parse_ss(s, group)
    return None


def _node_from_sb_outbound(ob: dict[str, Any], group: str) -> dict[str, Any] | None:
    otype = str(ob.get("type", "")).lower()
    if otype not in _SB_ALLOWED_TYPES:
        return None
    name = str(ob.get("tag") or f"{otype} {ob.get('server', '')}")
    server = str(ob.get("server") or "").strip()
    if not server:
        return None
    port = _valid_port(ob.get("server_port") or 443)
    tr = ob.get("transport") or {}
    net = tr.get("type") or ("quic" if otype in ("tuic", "hysteria2") else "tcp")
    tls = ob.get("tls") or {}
    sec = "reality" if (tls.get("reality") or {}).get("enabled") else ("tls" if tls.get("enabled") else "none")
    copy_ob = _sanitize_sb_outbound(ob)
    supports_xr = otype in ("vless", "vmess", "trojan", "shadowsocks")
    return {
        "id": make_node_id(group, name, server, port, otype, f"{net}|{sec}"),
        "name": name,
        "group": group,
        "protocol": otype,
        "transport": net,
        "security": sec,
        "server": server,
        "server_port": port,
        "engine": "sing-box",
        "supports_xray": supports_xr,
        "supports_singbox": True,
        "source_uri": "",
        "outbound_sb": copy_ob,
        "outbound_xr": _sb_to_xray_outbound(copy_ob) if supports_xr else None,
    }


def _sb_to_xray_outbound(ob: dict[str, Any]) -> dict[str, Any] | None:
    otype = ob.get("type", "").lower()
    server = ob.get("server", "")
    port = int(ob.get("server_port", 443))
    tls = ob.get("tls") or {}
    tr = ob.get("transport") or {}
    net = tr.get("type", "tcp")

    stream: dict[str, Any] = {"network": net, "security": "none"}
    if tls.get("enabled"):
        if (tls.get("reality") or {}).get("enabled"):
            stream["security"] = "reality"
            stream["realitySettings"] = {
                "serverName": tls.get("server_name", server),
                "fingerprint": (tls.get("utls") or {}).get("fingerprint", "chrome"),
                "publicKey": tls["reality"].get("public_key", ""),
                "shortId": tls["reality"].get("short_id", ""),
                "spiderX": "/",
            }
        else:
            stream["security"] = "tls"
            ts: dict[str, Any] = {
                "serverName": tls.get("server_name", server),
                "allowInsecure": bool(tls.get("insecure", False)),
            }
            if tls.get("alpn"):
                ts["alpn"] = tls["alpn"]
            if (tls.get("utls") or {}).get("fingerprint"):
                ts["fingerprint"] = tls["utls"]["fingerprint"]
            stream["tlsSettings"] = ts

    if net == "ws":
        ws_s: dict[str, Any] = {"path": tr.get("path", "/")}
        if tr.get("headers"):
            ws_s["headers"] = tr["headers"]
        stream["wsSettings"] = ws_s
    elif net == "grpc":
        stream["grpcSettings"] = {"serviceName": tr.get("service_name", "")}
    elif net == "httpupgrade":
        hu: dict[str, Any] = {"path": tr.get("path", "/")}
        if tr.get("host"):
            hu["host"] = tr["host"]
        stream["httpupgradeSettings"] = hu

    if otype == "vless":
        u: dict[str, Any] = {"address": server, "port": port, "id": ob.get("uuid", ""), "encryption": "none"}
        if ob.get("flow"):
            u["flow"] = ob["flow"]
        return {"tag": "proxy", "protocol": "vless", "settings": u, "streamSettings": stream}
    if otype == "vmess":
        return {
            "tag": "proxy",
            "protocol": "vmess",
            "settings": {"address": server, "port": port, "id": ob.get("uuid", ""), "alterId": int(ob.get("alter_id", 0)), "security": ob.get("security", "auto")},
            "streamSettings": stream,
        }
    if otype == "trojan":
        return {"tag": "proxy", "protocol": "trojan", "settings": {"address": server, "port": port, "password": ob.get("password", "")}, "streamSettings": stream}
    if otype == "shadowsocks":
        return {"tag": "proxy", "protocol": "shadowsocks", "settings": {"address": server, "port": port, "method": ob.get("method", ""), "password": ob.get("password", "")}}
    return None


def _nodes_from_clash_yaml(text: str, group: str) -> list[dict[str, Any]]:
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("proxies"), list):
        return []
    out: list[dict[str, Any]] = []
    for p in data["proxies"]:
        if not isinstance(p, dict):
            continue
        ptype = str(p.get("type", "")).lower()
        name = str(p.get("name", ptype))
        server = str(p.get("server", "")).strip()
        if not server:
            continue
        port = _valid_port(p.get("port", 443))
        if ptype == "vless":
            ob: dict[str, Any] = {"type": "vless", "tag": name, "server": server, "server_port": port, "uuid": p.get("uuid", "")}
            if p.get("flow"):
                ob["flow"] = p["flow"]
            if p.get("tls"):
                tls: dict[str, Any] = {"enabled": True, "server_name": p.get("servername") or server}
                if p.get("skip-cert-verify"):
                    tls["insecure"] = True
                if p.get("alpn"):
                    tls["alpn"] = p["alpn"]
                if p.get("client-fingerprint"):
                    tls["utls"] = {"enabled": True, "fingerprint": p["client-fingerprint"]}
                if isinstance(p.get("reality-opts"), dict):
                    tls["reality"] = {
                        "enabled": True,
                        "public_key": p["reality-opts"].get("public-key", ""),
                        "short_id": str(p["reality-opts"].get("short-id", "")),
                    }
                ob["tls"] = tls
            net = p.get("network", "tcp")
            if net == "ws" and isinstance(p.get("ws-opts"), dict):
                ob["transport"] = {"type": "ws", "path": p["ws-opts"].get("path", "/"), **({"headers": p["ws-opts"]["headers"]} if p["ws-opts"].get("headers") else {})}
            elif net == "grpc" and isinstance(p.get("grpc-opts"), dict):
                ob["transport"] = {"type": "grpc", "service_name": p["grpc-opts"].get("grpc-service-name", "")}
            n = _node_from_sb_outbound(ob, group)
            if n:
                out.append(n)
        elif ptype == "vmess":
            ob = {
                "type": "vmess",
                "tag": name,
                "server": server,
                "server_port": port,
                "uuid": p.get("uuid", ""),
                "alter_id": int(p.get("alterId", 0) or 0),
                "security": p.get("cipher") or "auto",
            }
            if p.get("tls"):
                tls = {"enabled": True, "server_name": p.get("servername") or p.get("sni") or server}
                if p.get("skip-cert-verify"):
                    tls["insecure"] = True
                if p.get("alpn"):
                    tls["alpn"] = p["alpn"]
                if p.get("client-fingerprint"):
                    tls["utls"] = {"enabled": True, "fingerprint": p["client-fingerprint"]}
                ob["tls"] = tls
            net = p.get("network", "tcp")
            if net == "ws" and isinstance(p.get("ws-opts"), dict):
                ob["transport"] = {"type": "ws", "path": p["ws-opts"].get("path", "/"), **({"headers": p["ws-opts"]["headers"]} if p["ws-opts"].get("headers") else {})}
            elif net == "grpc" and isinstance(p.get("grpc-opts"), dict):
                ob["transport"] = {"type": "grpc", "service_name": p["grpc-opts"].get("grpc-service-name", "")}
            n = _node_from_sb_outbound(ob, group)
            if n:
                out.append(n)
        elif ptype == "trojan":
            tls = {
                "enabled": True,
                "server_name": p.get("sni") or server,
                "insecure": bool(p.get("skip-cert-verify", False)),
            }
            if p.get("alpn"):
                tls["alpn"] = p["alpn"]
            if p.get("client-fingerprint"):
                tls["utls"] = {"enabled": True, "fingerprint": p["client-fingerprint"]}
            ob = {
                "type": "trojan",
                "tag": name,
                "server": server,
                "server_port": port,
                "password": p.get("password", ""),
                "tls": tls,
            }
            net = p.get("network", "tcp")
            if net == "ws" and isinstance(p.get("ws-opts"), dict):
                ob["transport"] = {"type": "ws", "path": p["ws-opts"].get("path", "/"), **({"headers": p["ws-opts"]["headers"]} if p["ws-opts"].get("headers") else {})}
            elif net == "grpc" and isinstance(p.get("grpc-opts"), dict):
                ob["transport"] = {"type": "grpc", "service_name": p["grpc-opts"].get("grpc-service-name", "")}
            n = _node_from_sb_outbound(ob, group)
            if n:
                out.append(n)
        elif ptype == "hysteria2":
            ob = {
                "type": "hysteria2",
                "tag": name,
                "server": server,
                "server_port": port,
                "password": p.get("password", ""),
                "tls": {"enabled": True, "server_name": p.get("sni") or server, "alpn": ["h3"], "insecure": bool(p.get("skip-cert-verify", False))},
            }
            if p.get("obfs"):
                ob["obfs"] = {"type": p["obfs"], "password": p.get("obfs-password", "")}
            n = _node_from_sb_outbound(ob, group)
            if n:
                out.append(n)
        elif ptype == "tuic":
            ob = {
                "type": "tuic",
                "tag": name,
                "server": server,
                "server_port": port,
                "uuid": p.get("uuid", ""),
                "password": p.get("password", ""),
                "congestion_control": p.get("congestion-controller", "bbr"),
                "udp_relay_mode": p.get("udp-relay-mode", "native"),
                "tls": {"enabled": True, "server_name": p.get("sni") or server, "alpn": p.get("alpn") or ["h3"], "insecure": bool(p.get("skip-cert-verify", False))},
            }
            n = _node_from_sb_outbound(ob, group)
            if n:
                out.append(n)
        elif ptype == "ss":
            ob = {"type": "shadowsocks", "tag": name, "server": server, "server_port": port, "method": p.get("cipher", ""), "password": p.get("password", "")}
            n = _node_from_sb_outbound(ob, group)
            if n:
                out.append(n)
    return out


def _node_from_xr_outbound(ob: dict[str, Any], group: str) -> dict[str, Any] | None:
    proto = str(ob.get("protocol", "")).lower()
    if proto not in _XR_ALLOWED_PROTOCOLS:
        return None
    settings = ob.get("settings") or {}
    server = ""
    port = 443
    if isinstance(settings.get("address"), str) and settings["address"]:
        server = settings["address"]
        port = _valid_port(settings.get("port") or 443)
    elif proto in ("vless", "vmess") and isinstance(settings.get("vnext"), list) and settings["vnext"]:
        server = str(settings["vnext"][0].get("address") or "")
        port = _valid_port(settings["vnext"][0].get("port") or 443)
    elif proto in ("trojan", "shadowsocks") and isinstance(settings.get("servers"), list) and settings["servers"]:
        server = str(settings["servers"][0].get("address") or "")
        port = _valid_port(settings["servers"][0].get("port") or 443)
    if not server:
        return None
    stream = ob.get("streamSettings") or {}
    net = str(stream.get("network") or "tcp").lower()
    sec = str(stream.get("security") or "none").lower()
    name = str(ob.get("tag") or f"{proto} {server}:{port}")
    return {
        "id": make_node_id(group, name, server, port, proto, f"{net}|{sec}"),
        "name": name,
        "group": group,
        "protocol": proto,
        "transport": net,
        "security": sec,
        "server": server,
        "server_port": port,
        "engine": "xray",
        "supports_xray": True,
        "supports_singbox": False,
        "source_uri": "",
        "outbound_sb": None,
        "outbound_xr": _sanitize_xr_outbound(ob),
    }


def parse_text_or_config(text: str, group: str = "Imported", _depth: int = 0) -> list[dict[str, Any]]:
    if _depth > MAX_PARSE_DEPTH:
        return []
    s = text.strip()
    if not s:
        return []

    # 1. Try JSON (sing-box config or single outbound or xray config)
    if s.startswith("{") or s.startswith("["):
        try:
            data = json.loads(s)
            if isinstance(data, dict) and isinstance(data.get("outbounds"), list):
                nodes: list[dict[str, Any]] = []
                for ob in data["outbounds"]:
                    if not isinstance(ob, dict):
                        continue
                    if "type" in ob:
                        n = _node_from_sb_outbound(ob, group)
                        if n:
                            nodes.append(n)
                    elif "protocol" in ob:
                        n = _node_from_xr_outbound(ob, group)
                        if n:
                            nodes.append(n)
                if nodes:
                    return nodes
            if isinstance(data, dict) and "type" in data:
                n = _node_from_sb_outbound(data, group)
                return [n] if n else []
            if isinstance(data, dict) and "protocol" in data:
                n = _node_from_xr_outbound(data, group)
                return [n] if n else []
        except Exception:
            pass

    # 2. Try direct URIs line by line (skip individual malformed lines so 1 bad URI doesn't break all)
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    uri_nodes: list[dict[str, Any]] = []
    for ln in lines:
        try:
            n = parse_uri(ln, group)
        except ValueError:
            continue
        if n:
            uri_nodes.append(n)
    if uri_nodes:
        return uri_nodes

    # 3. Try Clash YAML
    if "proxies:" in s:
        try:
            nodes = _nodes_from_clash_yaml(s, group)
            if nodes:
                return nodes
        except Exception:
            pass

    # 4. Try base64-encoded subscription
    decoded = _b64_decode(s)
    if decoded and decoded != s and any(p in decoded for p in ("://", "proxies:", '"outbounds"')):
        return parse_text_or_config(decoded, group, _depth=_depth + 1)

    return []


def _verify_connected_peer(resp: requests.Response) -> None:
    """Reject DNS-rebinding connections whose actual peer IP landed in a blocked range."""
    sock = getattr(getattr(resp.raw, "_connection", None), "sock", None)
    if sock is None:
        raise ValueError("Не удалось проверить IP-адрес сервера подписки")
    try:
        peer = sock.getpeername()
        if not peer or not isinstance(peer[0], str):
            raise ValueError("Не удалось определить IP-адрес сервера подписки")
        ip = ipaddress.ip_address(peer[0].split("%", 1)[0])
        if _is_blocked_ip(ip):
            raise ValueError("Ответ получен с недопустимого IP-адреса (DNS rebinding)")
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError("Ошибка проверки IP-адреса сервера подписки") from exc


def fetch_subscription(url: str, group: str | None = None, timeout: int = 12) -> tuple[str, list[dict[str, Any]]]:
    if not is_safe_remote_url(url, resolve_dns=True):
        raise ValueError("Недопустимый URL подписки")
    cur_url = url
    with requests.Session() as sess:
        sess.trust_env = False
        for _ in range(6):
            with sess.get(
                cur_url,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
                headers={"User-Agent": "Ga4iVPN/2.4 (sing-box; xray)"},
            ) as resp:
                _verify_connected_peer(resp)
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                    nxt = urllib.parse.urljoin(cur_url, resp.headers["Location"])
                    if not is_safe_remote_url(nxt, resolve_dns=True):
                        raise ValueError("Редирект на недопустимый адрес")
                    cur_url = nxt
                    continue
                resp.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_content(chunk_size=65536):
                    total += len(chunk)
                    if total > MAX_SUBSCRIPTION_BYTES:
                        raise ValueError("Ответ подписки превышает 5 МБ")
                    chunks.append(chunk)
                ctype = resp.headers.get("content-type", "").lower()
                enc = resp.encoding if "charset=" in ctype and resp.encoding else "utf-8-sig"
                text = b"".join(chunks).decode(enc, errors="replace")
                derived_group = group or urllib.parse.urlparse(cur_url).hostname or "Subscription"
                if not group:
                    pt = resp.headers.get("profile-title") or resp.headers.get("Profile-Title")
                    if pt:
                        pt = pt.strip()
                        if pt.lower().startswith("base64:"):
                            pt = _b64_decode(pt[7:]).strip() or derived_group
                        derived_group = pt[:64]
                nodes = parse_text_or_config(text, group=derived_group)
                return derived_group, nodes
    raise ValueError("Слишком много редиректов")
