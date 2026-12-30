from __future__ import annotations

import ipaddress
import json
import socket
import urllib.parse
from typing import Any

import requests

from .outbound_import import (
    _node_from_sb_outbound,
    _node_from_xr_outbound,
    _nodes_from_clash_yaml,
)
from .uri_fields import _b64_decode
from .uri_fields import make_node_id as make_node_id
from .uri_quic import _parse_hysteria2, _parse_tuic
from .uri_trojan_ss import _parse_ss, _parse_trojan
from .uri_vless_vmess import _parse_vless, _parse_vmess

MAX_SUBSCRIPTION_BYTES = 5 * 1024 * 1024
MAX_PARSE_DEPTH = 3


_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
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
