from __future__ import annotations

import json
from typing import Any

import yaml

from .uri_fields import _valid_port, make_node_id

_SB_ALLOWED_TYPES = {"vless", "vmess", "trojan", "tuic", "hysteria2", "shadowsocks"}
_XR_ALLOWED_PROTOCOLS = {"vless", "vmess", "trojan", "shadowsocks"}
_SB_FORBIDDEN_FIELDS = {
    "bind_interface", "detour", "routing_mark", "inet4_bind_address", "inet6_bind_address",
    "domain_resolver", "domain_strategy", "bind_address_no_port",
}
_XR_FORBIDDEN_FIELDS = {"sendThrough", "proxySettings"}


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
