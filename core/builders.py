from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

from . import geo_rules
from .store import COUNTRY_PRESETS, SPLIT_PRESETS, RUNTIME_DIR, default_split_tun

ROUTE_EXCLUDE_PRIVATE = [
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "fc00::/7",
    "fe80::/10",
    "ff00::/8",
]

COUNTRY_MAP = {c["code"]: c for c in COUNTRY_PRESETS}


def pin_first_hop(ob, sb, cache):
    """Only call for the physical first hop. Never resolve a chained Exit locally."""
    import socket

    data = ob if sb else ob["settings"]
    key = "server" if sb else "address"
    host = data[key].strip("[]")
    port = int(data["server_port" if sb else "port"])
    if not 1 <= port <= 65535:
        raise ValueError("Неверный порт")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if host not in cache:
            answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(a[4][0]) for a in answers]
            cache[host] = min(ips, key=lambda a: a.version)
        ip = cache[host]
        if sb:
            if ob.get("tls", {}).get("enabled") and not ob["tls"].get("server_name"):
                ob["tls"]["server_name"] = host
            tr = ob.get("transport", {})
            if tr.get("type") == "ws":
                tr.setdefault("headers", {}).setdefault("Host", host)
        else:
            stream = ob.get("streamSettings", {})
            if stream.get("security") == "tls":
                stream.setdefault("tlsSettings", {}).setdefault("serverName", host)
            if stream.get("network") == "ws":
                ws = stream.setdefault("wsSettings", {})
                if not ws.get("headers", {}).get("Host"):
                    ws.setdefault("host", host)
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise ValueError("Недопустимый адрес первого узла")
    data[key] = str(ip)
    return str(ip), port


def relay_engine(relay: dict[str, Any] | None, exit_node: dict[str, Any]) -> str | None:
    """Use one engine decision for selection, probes and connection."""
    if not relay or not relay.get("id") or not exit_node.get("id") or relay["id"] == exit_node["id"]:
        return None
    sb = all(n.get("supports_singbox", True) and n.get("outbound_sb") for n in (relay, exit_node))
    xr = bool(relay.get("outbound_xr") and exit_node.get("outbound_xr"))
    if sb and (exit_node.get("engine") != "xray" or not xr):
        return "sing-box"
    return "xray" if xr else None


def _safe_tag(tag: str, used: set[str]) -> str:
    clean = re.sub(r"[\r\n\t]+", " ", tag).strip() or "node"
    base = clean
    i = 2
    while clean in used:
        clean = f"{base} #{i}"
        i += 1
    used.add(clean)
    return clean


def _collect_rule_sets(split: dict[str, Any], settings: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Collect source URLs for local sing-box snapshots for countries/geosites/geoips."""
    if not split.get("enabled", True):
        return [], []
    tags: list[str] = []
    seen: set[str] = set()

    def add_tag(t: str) -> None:
        t = t.strip().lower()
        if not t or t in seen:
            return
        if not re.fullmatch(r"(geoip|geosite)-[a-z0-9][a-z0-9._@!-]{0,127}", t):
            raise ValueError("Некорректное имя геобазы")
        seen.add(t)
        tags.append(t)

    for cc in split.get("countries") or []:
        preset = COUNTRY_MAP.get(cc.lower())
        if preset:
            if preset["geoip"]:
                add_tag(preset["geoip"])
            if preset["geosite"]:
                add_tag(preset["geosite"])
        else:
            add_tag(f"geoip-{cc.lower()}")

    for gs in split.get("geosites") or []:
        gs = gs.strip().lower()
        add_tag(gs if gs.startswith("geosite-") else f"geosite-{gs}")

    for gi in split.get("geoips") or []:
        gi = gi.strip().lower()
        add_tag(gi if gi.startswith("geoip-") else f"geoip-{gi}")

    rs_defs: list[dict[str, Any]] = []
    base_gs = settings.get("srs_base_url", "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set").rstrip("/")
    base_gi = settings.get("geoip_srs_base_url", "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set").rstrip("/")
    for t in tags:
        url = f"{base_gi}/{t}.srs" if t.startswith("geoip-") else f"{base_gs}/{t}.srs"
        rs_defs.append({"tag": t, "url": url})
    return rs_defs, tags


_SB_STRIP_KEYS = (
    "detour",
    "bind_interface",
    "routing_mark",
    "inet4_bind_address",
    "inet6_bind_address",
    "domain_resolver",
    "domain_strategy",
)


def effective_split_rules(split: dict[str, Any], profile: str, mode: str) -> dict[str, Any]:
    if profile == "ru_exit":
        return {"enabled": False}
    if profile != "ru_relay" or mode == "custom_split":
        return split
    if mode == "ru_direct_relay":
        return {**default_split_tun(), "proxy_override_domains": list(split.get("proxy_override_domains") or [])}
    return {"enabled": False}


def _priority_rules(split):
    """Same precedence for routing and DNS. Keep stored lists independent."""
    overrides = split.get("route_overrides") or []
    for kind in ("domain", "ip", "process"):
        for target in ("proxy", "direct"):
            values = [r["value"] for r in overrides if r["kind"] == kind and r["target"] == target]
            if values:
                if kind == "ip":
                    values = [v + ("/128" if ":" in v else "/32") for v in values]
                yield kind, target, values
        if kind == "ip" and split.get("proxy_override_domains"):
            yield "suffix", "proxy", split["proxy_override_domains"]
    for preset in SPLIT_PRESETS:
        if preset["id"] in (split.get("presets") or []):
            yield "suffix", preset["kind"], preset["domains"]
            if preset["procs"]:
                yield "process", preset["kind"], preset["procs"]


def _build_sb_split_rules(split: dict[str, Any], rs_tags: list[str], proxy_tag: str) -> tuple[list[dict[str, Any]], str]:
    rules: list[dict[str, Any]] = [
        {"action": "sniff"},
        {"protocol": "dns", "action": "hijack-dns"},
        {"ip_is_private": True, "outbound": "direct"},
    ]
    if not split.get("enabled", True):
        return rules, proxy_tag

    mode = (split.get("mode") or "blacklist").lower()
    target_outbound = "direct" if mode == "blacklist" else proxy_tag
    final_outbound = proxy_tag if mode == "blacklist" else "direct"

    keys = {"domain": "domain", "suffix": "domain_suffix", "ip": "ip_cidr", "process": "process_name"}
    for kind, target, values in _priority_rules(split):
        rules.append({keys[kind]: values, "outbound": proxy_tag if target == "proxy" else "direct"})

    if split.get("ip_cidr"):
        rules.append({"ip_cidr": split["ip_cidr"], "outbound": target_outbound})
    if split.get("domain_suffix"):
        rules.append({"domain_suffix": split["domain_suffix"], "outbound": target_outbound})
    if split.get("process_name"):
        rules.append({"process_name": split["process_name"], "outbound": target_outbound})
    if split.get("process_path"):
        rules.append({"process_path": split["process_path"], "outbound": target_outbound})
    if split.get("process_path_regex"):
        rules.append({"process_path_regex": split["process_path_regex"], "outbound": target_outbound})
    if rs_tags:
        rules.append({"rule_set": rs_tags, "outbound": target_outbound})

    return rules, final_outbound


def _resolve_tun_ipv6(settings: dict[str, Any], effective_split: dict[str, Any], direct_ipv6: bool) -> tuple[bool, bool]:
    """Return (enable_tun_ipv6, strip_direct_aaaa) for the configured ipv6_mode."""
    mode = str(settings.get("ipv6_mode") or "auto").lower()
    split_on = bool(effective_split.get("enabled", True))
    if mode == "off":
        return False, False
    if mode == "on":
        return True, split_on and not direct_ipv6
    return (not split_on or direct_ipv6), False


def _build_sb_dns(
    split: dict[str, Any],
    rs_tags: list[str],
    *,
    proxy_tag: str = "Imported",
    routing_profile: str = "ru_direct",
    strip_direct_aaaa: bool = False,
) -> dict[str, Any]:
    local_tag = "bootstrap" if routing_profile == "ru_relay" else "local"
    remote_tag = "dns-exit" if routing_profile == "ru_relay" else "remote"
    rules: list[dict[str, Any]] = []
    if split.get("enabled", True):
        mode = (split.get("mode") or "blacklist").lower()
        target_dns = local_tag if mode == "blacklist" else remote_tag
        for kind, target, values in _priority_rules(split):
            if kind not in ("domain", "suffix"):
                continue
            match = {"domain" if kind == "domain" else "domain_suffix": values}
            if strip_direct_aaaa and target == "direct":
                rules.append({**match, "query_type": ["AAAA"], "action": "predefined", "rcode": "NOERROR"})
            rules.append({**match, "server": remote_tag if target == "proxy" else local_tag})
        if split.get("domain_suffix"):
            if strip_direct_aaaa and mode == "blacklist":
                rules.append({"domain_suffix": split["domain_suffix"], "query_type": ["AAAA"], "action": "predefined", "rcode": "NOERROR"})
            rules.append({"domain_suffix": split["domain_suffix"], "server": target_dns})
        gs_tags = [t for t in rs_tags if t.startswith("geosite-")]
        if gs_tags:
            if strip_direct_aaaa and mode == "blacklist":
                rules.append({"rule_set": gs_tags, "query_type": ["AAAA"], "action": "predefined", "rcode": "NOERROR"})
            rules.append({"rule_set": gs_tags, "server": target_dns})
        if strip_direct_aaaa and mode == "whitelist":
            rules.append({"query_type": ["AAAA"], "action": "predefined", "rcode": "NOERROR"})
    final_dns = remote_tag if (not split.get("enabled", True) or (split.get("mode") or "blacklist").lower() == "blacklist") else local_tag
    if routing_profile == "ru_relay":
        servers: list[dict[str, Any]] = [
            {"type": "local", "tag": "bootstrap", "detour": "direct"},
            {"type": "https", "tag": "dns-relay", "server": "1.1.1.1", "detour": "ru-relay"},
            {"type": "https", "tag": "dns-exit", "server": "1.1.1.1", "detour": proxy_tag},
        ]
    else:
        servers = [
            {"type": "local", "tag": "local"},
            {"type": "https", "tag": "remote", "server": "1.1.1.1", "detour": proxy_tag},
        ]
    return {
        "servers": servers,
        "rules": rules,
        "final": final_dns,
        "strategy": "prefer_ipv4",
        "cache_capacity": 4096,
        "optimistic": {"enabled": True, "timeout": "1h"},
    }


def build_singbox_config(
    nodes: list[dict[str, Any]],
    selected_node_id: str | None,
    split: dict[str, Any],
    settings: dict[str, Any],
    *,
    tun_mode: bool = True,
    geo_sources: list | None = None,
    bind_interface: str | None = None,
    routing_profile: str = "ru_direct",
    relay_node: dict[str, Any] | None = None,
    split_mode: str = "full_tunnel",
    direct_ipv6: bool = True,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Return (sing-box config dict, map node_id -> outbound tag)."""
    is_relay = routing_profile == "ru_relay"
    selector_tag = "ChainExit" if is_relay else "Imported"
    used_tags: set[str] = {"direct", "block", "dns-out", "Imported", "ChainExit", "ru-relay", "tun-in", "mixed-in", "probe-socks"}
    node_tag_map: dict[str, str] = {}
    proxy_outbounds: list[dict[str, Any]] = []

    dpi = settings.get("dpi") or {}
    dpi_on = bool(tun_mode and dpi.get("enabled"))
    relay_ob: dict[str, Any] | None = None
    relay_id: str | None = None

    if is_relay:
        if not relay_node or not relay_node.get("supports_singbox", True) or not relay_node.get("outbound_sb"):
            raise ValueError("RU Relay требует выбранного sing-box сервера в качестве промежуточного узла")
        relay_id = str(relay_node.get("id") or "")
        if not relay_id:
            raise ValueError("Нет идентификатора Relay")
        relay_ob = json.loads(json.dumps(relay_node["outbound_sb"]))
        for forbidden in _SB_STRIP_KEYS:
            relay_ob.pop(forbidden, None)
        relay_ob["tag"] = "ru-relay"
        relay_ob["domain_resolver"] = "bootstrap"
        if bind_interface:
            relay_ob["bind_interface"] = bind_interface
        if dpi_on and isinstance(relay_ob.get("tls"), dict) and relay_ob["tls"].get("enabled"):
            relay_ob["tls"]["fragment"] = True
            relay_ob["tls"].setdefault("fragment_fallback_delay", "500ms")

    sb_nodes = [
        n for n in nodes
        if n.get("supports_singbox", True) and n.get("outbound_sb") and (not is_relay or n.get("id") != relay_id)
    ]
    if is_relay and not sb_nodes:
        raise ValueError("Нет доступных зарубежных Exit-серверов, совместимых с sing-box")

    for n in sb_nodes:
        tag = _safe_tag(n.get("name") or n.get("id") or "node", used_tags)
        ob = json.loads(json.dumps(n["outbound_sb"]))
        for forbidden in _SB_STRIP_KEYS:
            ob.pop(forbidden, None)
        ob["tag"] = tag
        if is_relay:
            ob["detour"] = "ru-relay"
            ob["domain_resolver"] = "dns-relay"
        else:
            if bind_interface:
                ob["bind_interface"] = bind_interface
            if dpi_on and isinstance(ob.get("tls"), dict) and ob["tls"].get("enabled"):
                ob["tls"]["fragment"] = True
                ob["tls"].setdefault("fragment_fallback_delay", "500ms")
        proxy_outbounds.append(ob)
        node_tag_map[n["id"]] = tag

    if is_relay and (not selected_node_id or selected_node_id not in node_tag_map):
        raise ValueError("Выбранный Exit-сервер недоступен для цепочки RU Relay")
    default_tag = node_tag_map.get(selected_node_id or "") or (proxy_outbounds[0]["tag"] if proxy_outbounds else "direct")
    selector_list = [ob["tag"] for ob in proxy_outbounds] or ["direct"]

    direct_ob: dict[str, Any] = {"type": "direct", "tag": "direct"}
    if bind_interface:
        direct_ob["bind_interface"] = bind_interface

    selector_ob: dict[str, Any] = {"type": "selector", "tag": selector_tag, "outbounds": selector_list, "default": default_tag}
    if is_relay:
        selector_ob["interrupt_exist_connections"] = True

    outbounds: list[dict[str, Any]] = [
        selector_ob,
        *([relay_ob] if relay_ob is not None else []),
        *proxy_outbounds,
        direct_ob,
        {"type": "block", "tag": "block"},
    ]

    inbounds: list[dict[str, Any]] = [
        {
            "type": "mixed",
            "tag": "mixed-in",
            "listen": "127.0.0.1",
            "listen_port": int(settings.get("local_mixed_port", 10809)),
        }
    ]
    effective_split = effective_split_rules(split, routing_profile, split_mode)

    tun_ipv6, strip_direct_aaaa = _resolve_tun_ipv6(settings, effective_split, direct_ipv6)
    if tun_mode:
        base_tun = settings.get("tun_interface", "ga4ivpn-tun")
        sb_tun = f"{base_tun}-sb" if not base_tun.endswith("-sb") else base_tun
        raw_mtu = (settings.get("ru_relay") or {}).get("chain_mtu", 1400) if is_relay else settings.get("tun_mtu", 1500)
        tun_addrs = list(settings.get("tun_address", ["172.19.0.1/30", "fdfe:dcba:9876::1/126"]))
        # Capture IPv6 even when blocked so it cannot default to the physical NIC.
        if not any(":" in str(a) for a in tun_addrs):
            tun_addrs.append("fdfe:dcba:9876::1/126")
        inbounds.insert(
            0,
            {
                "type": "tun",
                "tag": "tun-in",
                "interface_name": sb_tun,
                "address": tun_addrs,
                "mtu": min(9000, max(1280, int(raw_mtu))),
                "auto_route": True,
                "strict_route": True,
                "route_exclude_address": ROUTE_EXCLUDE_PRIVATE,
                "stack": "mixed",
            },
        )

    rs_defs, rs_tags = _collect_rule_sets(effective_split, settings)
    rules, final_ob = _build_sb_split_rules(effective_split, rs_tags, selector_tag)

    if tun_mode and not tun_ipv6:
        rules.insert(2, {"ip_version": 6, "action": "reject"})

    route: dict[str, Any] = {
        "rules": rules,
        "final": final_ob,
        "auto_detect_interface": True,
        "default_domain_resolver": "dns-exit" if is_relay else "local",
    }
    if rs_defs:
        if geo_sources is not None:
            geo_sources.extend(rs_defs)
        route["rule_set"] = geo_rules.prepare(rs_defs)

    experimental: dict[str, Any] = {
        "clash_api": {
            "external_controller": settings.get("clash_api_listen", "127.0.0.1:9091"),
            "secret": settings.get("clash_api_secret", ""),
        }
    }
    cfg: dict[str, Any] = {
        "log": {"level": "warn", "timestamp": True},
        "dns": _build_sb_dns(
            effective_split,
            rs_tags,
            proxy_tag=selector_tag,
            routing_profile=routing_profile,
            strip_direct_aaaa=strip_direct_aaaa,
        ),
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": route,
        "experimental": experimental,
    }
    if tun_mode and not tun_ipv6:
        cfg["dns"]["rules"].insert(0, {"query_type": ["AAAA"], "action": "predefined", "rcode": "NOERROR"})
        cfg["dns"]["strategy"] = "ipv4_only"
    return cfg, node_tag_map


def _build_xray_split_rules(split: dict[str, Any]) -> list[dict[str, Any]]:
    mode = (split.get("mode") or "blacklist").lower()
    rules: list[dict[str, Any]] = [
        {"type": "field", "inboundTag": ["tun-in"], "port": 53, "outboundTag": "dns-out"},
    ]
    # Built-in DoH must precede every split rule, including whitelist default-direct.
    rules.append({"type": "field", "inboundTag": ["dns-internal"], "outboundTag": "proxy"})
    rules.append({"type": "field", "ip": ["geoip:private"], "outboundTag": "direct"})
    if not split.get("enabled", True):
        return rules

    target = "direct" if mode == "blacklist" else "proxy"

    for kind, target_tag, values in _priority_rules(split):
        if kind in ("domain", "suffix"):
            prefix = "full:" if kind == "domain" else "domain:"
            match = {"domain": [prefix + v for v in values]}
        else:
            match = {kind: values}
        rules.append({"type": "field", **match, "outboundTag": target_tag})

    domains: list[str] = [f"domain:{d}" for d in (split.get("domain_suffix") or [])]
    ips: list[str] = list(split.get("ip_cidr") or [])

    for cc in split.get("countries") or []:
        c = cc.lower()
        ips.append(f"geoip:{c}")
        preset = COUNTRY_MAP.get(c)
        if preset and preset["geosite"]:
            gs_name = preset["geosite"].removeprefix("geosite-")
            domains.append(f"geosite:{gs_name}")

    for gs in split.get("geosites") or []:
        gs_name = gs.removeprefix("geosite-")
        domains.append(f"geosite:{gs_name}")
    for gi in split.get("geoips") or []:
        gi_name = gi.removeprefix("geoip-")
        ips.append(f"geoip:{gi_name}")

    if domains:
        rules.append({"type": "field", "domain": sorted(set(domains)), "outboundTag": target})
    if ips:
        rules.append({"type": "field", "ip": sorted(set(ips)), "outboundTag": target})
    if split.get("process_name"):
        rules.append({"type": "field", "process": split["process_name"], "outboundTag": target})
    if split.get("process_path"):
        rules.append({"type": "field", "process": split["process_path"], "outboundTag": target})
    if split.get("process_path_regex"):
        rules.append(
            {
                "type": "field",
                "process": [p if p.startswith("regexp:") else f"regexp:{p}" for p in split["process_path_regex"]],
                "outboundTag": target,
            }
        )

    if mode == "whitelist":
        rules.append({"type": "field", "network": "tcp,udp", "outboundTag": "direct"})
    return rules


def _build_xray_dns(split: dict[str, Any]) -> dict[str, Any]:
    if not split.get("enabled", True):
        return {"servers": ["https://1.1.1.1/dns-query", "https://8.8.8.8/dns-query"]}
    mode = (split.get("mode") or "blacklist").lower()
    domains: list[str] = [f"domain:{d}" for d in (split.get("domain_suffix") or [])]
    for cc in split.get("countries") or []:
        preset = COUNTRY_MAP.get(cc.lower())
        if preset and preset["geosite"]:
            domains.append(f"geosite:{preset['geosite'].removeprefix('geosite-')}")
    for gs in split.get("geosites") or []:
        domains.append(f"geosite:{gs.removeprefix('geosite-')}")
    servers: list[Any] = []
    for kind, target, values in _priority_rules(split):
        if kind in ("domain", "suffix"):
            prefix = "full:" if kind == "domain" else "domain:"
            servers.append({"address": "localhost" if target == "direct" else "https://1.1.1.1/dns-query",
                            "domains": [prefix + v for v in values]})
    if domains:
        servers.append(
            {
                "address": "localhost" if mode == "blacklist" else "https://1.1.1.1/dns-query",
                "domains": sorted(set(domains)),
            }
        )
    if mode == "blacklist":
        servers.extend(["https://1.1.1.1/dns-query", "https://8.8.8.8/dns-query"])
    else:
        servers.append("localhost")
    return {"servers": servers}


def normalize_xray_outbound(ob: dict[str, Any]) -> dict[str, Any]:
    """Flatten legacy Xray vnext/servers outbound settings for Xray 26.12+."""
    out = json.loads(json.dumps(ob))
    settings = out.get("settings")
    if not isinstance(settings, dict):
        return out
    if isinstance(settings.get("vnext"), list) and settings["vnext"]:
        vn = settings["vnext"][0]
        user = (vn.get("users") or [{}])[0]
        flat: dict[str, Any] = {"address": vn.get("address", ""), "port": vn.get("port", 443)}
        for k, v in user.items():
            flat[k] = v
        out["settings"] = flat
    elif isinstance(settings.get("servers"), list) and settings["servers"]:
        srv = settings["servers"][0]
        out["settings"] = dict(srv)
    return out


def _strip_xr_forbidden(ob: dict[str, Any]) -> None:
    ob.pop("sendThrough", None)
    ob.pop("proxySettings", None)
    raw_stream = ob.get("streamSettings")
    if isinstance(raw_stream, dict) and isinstance(raw_stream.get("sockopt"), dict):
        for forbidden in ("dialerProxy", "interface", "mark"):
            raw_stream["sockopt"].pop(forbidden, None)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _xray_outbound_host(ob: dict[str, Any]) -> str:
    settings = ob.get("settings")
    if isinstance(settings, dict):
        addr = settings.get("address")
        if isinstance(addr, str) and addr.strip():
            return addr.strip()
    return ""


def build_xray_config(
    node: dict[str, Any],
    split: dict[str, Any],
    settings: dict[str, Any],
    *,
    tun_mode: bool = True,
    socks_port: int | None = None,
    bind_ip: str | None = None,
    bind_interface: str | None = None,
    routing_profile: str = "ru_direct",
    relay_node: dict[str, Any] | None = None,
    split_mode: str = "full_tunnel",
    direct_ipv6: bool = True,
) -> dict[str, Any]:
    is_relay = routing_profile == "ru_relay"
    if not node.get("outbound_xr"):
        raise ValueError("Выбранный сервер не поддерживается Xray")
    ob = normalize_xray_outbound(node["outbound_xr"])
    _strip_xr_forbidden(ob)
    ob["tag"] = "proxy"

    relay_ob: dict[str, Any] | None = None
    relay_host = ""
    if is_relay:
        if not relay_node or not relay_node.get("outbound_xr"):
            raise ValueError("RU Relay на Xray требует совместимый с Xray промежуточный сервер")
        if relay_node.get("id") == node.get("id"):
            raise ValueError("RU Relay и Exit не могут совпадать")
        relay_ob = normalize_xray_outbound(relay_node["outbound_xr"])
        _strip_xr_forbidden(relay_ob)
        relay_ob["tag"] = "ru-relay"
        if bind_ip:
            relay_ob["sendThrough"] = bind_ip
        relay_host = _xray_outbound_host(relay_ob)
        ob.setdefault("streamSettings", {}).setdefault("sockopt", {})["dialerProxy"] = "ru-relay"
    elif bind_ip:
        ob["sendThrough"] = bind_ip

    effective_split = effective_split_rules(split, routing_profile, split_mode)

    direct_ob: dict[str, Any] = {
        "tag": "direct",
        "protocol": "freedom",
        "streamSettings": {"sockopt": {"domainStrategy": "UseIP"}},
    }
    if bind_ip:
        direct_ob["sendThrough"] = bind_ip

    inbounds: list[dict[str, Any]] = []
    if tun_mode:
        base_tun = settings.get("tun_interface", "ga4ivpn-tun")
        xr_tun = f"{base_tun}-xr" if not base_tun.endswith("-xr") else base_tun
        raw_mtu = (settings.get("ru_relay") or {}).get("chain_mtu", 1400) if is_relay else settings.get("tun_mtu", 1500)
        tun_ipv6, strip_direct_aaaa = _resolve_tun_ipv6(settings, effective_split, direct_ipv6)
        tun_settings: dict[str, Any] = {
            "name": xr_tun,
            "MTU": min(9000, max(1280, int(raw_mtu))),
            "gateway": ["172.19.0.5/30", "fdfe:dcba:9876::5/126"],
            "dns": ["1.1.1.1"],
            "autoSystemRoutingTable": ["0.0.0.0/1", "128.0.0.0/1", "::/1", "8000::/1"],
        }
        if bind_interface:
            tun_settings["autoOutboundsInterface"] = bind_interface
        inbounds.append(
            {
                "tag": "tun-in",
                "protocol": "tun",
                "settings": tun_settings,
                "sniffing": {"enabled": True, "routeOnly": not tun_ipv6, "destOverride": ["http", "tls", "quic"]},
            }
        )

    s_port = socks_port if socks_port is not None else int(settings.get("local_socks_port", 10808))
    inbounds.append(
        {
            "tag": "socks-in",
            "listen": "127.0.0.1",
            "port": s_port,
            "protocol": "socks",
            "settings": {"udp": True},
            "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"]},
        }
    )

    if tun_mode:
        inbounds.append(
            {
                "tag": "http-in",
                "listen": "127.0.0.1",
                "port": int(settings.get("local_mixed_port", 10809)),
                "protocol": "http",
                "settings": {},
            }
        )

    extra_outbounds: list[dict[str, Any]] = []
    dpi = settings.get("dpi") or {}
    # Apply DPI fragmentation to the first hop facing the ISP (ru-relay when chained).
    frag_target = relay_ob if relay_ob is not None else ob
    stream = frag_target.get("streamSettings")
    if (
        tun_mode
        and dpi.get("enabled")
        and isinstance(stream, dict)
        and str(stream.get("network") or "tcp").lower() in ("tcp", "raw", "")
        and str(stream.get("security") or "").lower() in ("tls", "reality")
    ):
        frag_ob: dict[str, Any] = {
            "tag": "fragment",
            "protocol": "freedom",
            "settings": {
                "fragment": {
                    "packets": str(dpi.get("packets") or "tlshello"),
                    "length": str(dpi.get("length") or "100-200"),
                    "interval": str(dpi.get("interval") or "10-20"),
                }
            },
            "streamSettings": {"sockopt": {"tcpNoDelay": True}},
        }
        if bind_ip:
            frag_ob["sendThrough"] = bind_ip
        stream.setdefault("sockopt", {})["dialerProxy"] = "fragment"
        extra_outbounds.append(frag_ob)

    dns_cfg = {**_build_xray_dns(effective_split), "tag": "dns-internal"} if tun_mode else {"servers": ["https://1.1.1.1/dns-query"]}
    routing_rules = _build_xray_split_rules(effective_split) if tun_mode else []
    dns_out = {"tag": "dns-out", "protocol": "dns"}
    if tun_mode and not tun_ipv6:
        routing_rules.insert(2, {"type": "field", "ip": ["::/0"], "outboundTag": "block"})
        dns_cfg["queryStrategy"] = "UseIPv4"
        dns_out["settings"] = {"rules": [{"action": "return", "qType": 28, "rCode": 0}]}
    elif tun_mode and strip_direct_aaaa:
        for i, server in enumerate(dns_cfg["servers"]):
            if server == "localhost":
                dns_cfg["servers"][i] = {"address": "localhost", "queryStrategy": "UseIPv4"}
            elif isinstance(server, dict) and server.get("address") == "localhost":
                server["queryStrategy"] = "UseIPv4"
    if tun_mode:
        # Never retry a failed DoH lookup on a domain-specific system resolver.
        dns_cfg["disableFallbackIfMatch"] = True
        for server in dns_cfg["servers"]:
            if isinstance(server, dict) and server.get("domains"):
                server["skipFallback"] = True
    if tun_mode and is_relay and relay_host and not _is_ip_literal(relay_host):
        # Bootstrap Relay's own domain locally to prevent DNS loops inside the chain.
        servers = list(dns_cfg.get("servers") or [])
        servers.insert(0, {"address": "localhost", "domains": [f"full:{relay_host.lower()}"], "skipFallback": True})
        dns_cfg["servers"] = servers
    return {
        "log": {"loglevel": "warning"},
        "dns": dns_cfg,
        "inbounds": inbounds,
        "outbounds": [
            ob,
            *([relay_ob] if relay_ob is not None else []),
            direct_ob,
            *extra_outbounds,
            *([dns_out] if tun_mode else []),
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            "domainStrategy": "IPIfNonMatch",
            "rules": routing_rules,
        },
    }


def write_runtime_json(filename: str, data: dict[str, Any]) -> Path:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    path = RUNTIME_DIR / filename
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
