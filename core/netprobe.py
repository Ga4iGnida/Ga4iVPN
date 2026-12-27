from __future__ import annotations

import concurrent.futures
import json
import os
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import requests

from .store import DEV_MODE
from .builders import pin_first_hop, relay_engine, normalize_xray_outbound, write_runtime_json
from .platform import (
    CREATION_NO_WINDOW,
    assign_pid_to_job,
    detect_interface as _detect_interface,
    stop_process_cleanly,
)

HTTP_204_URLS = [
    "https://cp.cloudflare.com/generate_204",
    "https://www.gstatic.com/generate_204",
]
PERF_DOWNLOAD_URL = "https://speed.cloudflare.com/__down?bytes=262144"

_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: set[subprocess.Popen] = set()


def stop_active_probes() -> None:
    """Terminate any in-flight probe subprocesses (called on probe_service shutdown)."""
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS)
        _ACTIVE_PROCS.clear()
    for p in procs:
        stop_process_cleanly(p, timeout=2.0)


def find_free_port(exclude: set[int] | None = None) -> int:
    for _ in range(32):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if not exclude or port not in exclude:
            return port
    raise RuntimeError("Не удалось выделить свободный локальный порт для пробы")


_interface_lock = threading.Lock()
_interface_until = 0.0
_interface: dict[str, str] = {}


def detect_physical_interface(*, force: bool = False) -> dict[str, str]:
    global _interface_until, _interface
    with _interface_lock:
        if force or time.monotonic() >= _interface_until:
            _interface = _detect_interface()
            _interface_until = time.monotonic() + (30 if _interface.get("ip") else 3)
        return _interface.copy()


def get_cached_physical_interface() -> dict[str, str]:
    """Non-blocking snapshot for /health so slow PowerShell calls never stall healthchecks."""
    with _interface_lock:
        return _interface.copy()


def cleanup_stale_probe_configs() -> None:
    from .store import RUNTIME_DIR
    if not RUNTIME_DIR.exists():
        return
    for path in RUNTIME_DIR.glob("_probe_*.json"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _wait_port(port: int, timeout: float = 4.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.08)
    return False


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if not proc:
        return
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS.discard(proc)
    stop_process_cleanly(proc, timeout=2.5)


def _http_204_test(proxy_url: str, timeout: float) -> dict[str, Any]:
    """Warm HTTP 204 RTT through isolated proxy bound to physical interface (matches Happ/Clash).
    1st request warms DNS + proxy/TLS handshake; 2nd request on keep-alive measures true RTT.
    """
    proxies = {"http": proxy_url, "https": proxy_url}
    last_reason = "таймаут"
    session = requests.Session()
    session.trust_env = False
    try:
        for url in HTTP_204_URLS:
            try:
                # Warm-up (DNS + TLS + proxy tunnel setup)
                t_cold = time.perf_counter()
                r1 = session.get(
                    url,
                    proxies=proxies,
                    timeout=timeout,
                    allow_redirects=False,
                    headers={"User-Agent": "Ga4iVPN/2.0", "Connection": "keep-alive"},
                )
                cold_ms = max(1, int((time.perf_counter() - t_cold) * 1000))
                if r1.status_code not in (200, 204):
                    last_reason = f"HTTP {r1.status_code}"
                    continue

                # Measured warm RTT + quick second sample for jitter
                t_warm = time.perf_counter()
                r2 = session.get(
                    url,
                    proxies=proxies,
                    timeout=timeout,
                    allow_redirects=False,
                    headers={"User-Agent": "Ga4iVPN/2.0", "Connection": "keep-alive"},
                )
                warm_ms = max(1, int((time.perf_counter() - t_warm) * 1000))
                if r2.status_code in (200, 204):
                    jitter_ms = 0
                    try:
                        t_warm2 = time.perf_counter()
                        r3 = session.get(
                            url,
                            proxies=proxies,
                            timeout=min(timeout, 3.0),
                            allow_redirects=False,
                            headers={"User-Agent": "Ga4iVPN/2.0", "Connection": "keep-alive"},
                        )
                        if r3.status_code in (200, 204):
                            warm2_ms = max(1, int((time.perf_counter() - t_warm2) * 1000))
                            jitter_ms = abs(warm_ms - warm2_ms)
                            warm_ms = int(round((warm_ms + warm2_ms) / 2))
                    except Exception:
                        pass
                    return {"ok": True, "ms": warm_ms, "cold_ms": cold_ms, "jitter_ms": jitter_ms, "status": r2.status_code, "url": url, "reason": "204 OK"}
                last_reason = f"HTTP {r2.status_code}"
            except requests.exceptions.Timeout:
                last_reason = "таймаут"
            except requests.exceptions.SSLError:
                last_reason = "SSL/DPI"
            except Exception:
                last_reason = "нет связи"
    finally:
        session.close()
    return {"ok": False, "ms": None, "jitter_ms": None, "status": 0, "url": HTTP_204_URLS[0], "reason": last_reason}


def _perf_test(proxy_url: str, timeout: float) -> dict[str, Any]:
    """Download a small 256 KB burst over the isolated proxy to measure TTFB & effective Mbps."""
    proxies = {"http": proxy_url, "https": proxy_url}
    t0 = time.perf_counter()
    deadline = t0 + max(timeout, 4.0)
    ttfb_ms: int | None = None
    total = 0
    session = requests.Session()
    session.trust_env = False
    try:
        with session.get(
            PERF_DOWNLOAD_URL,
            proxies=proxies,
            timeout=(timeout, max(timeout, 4.0)),
            stream=True,
            headers={"User-Agent": "Ga4iVPN/2.0"},
        ) as r:
            if r.status_code != 200:
                return {"perf_ok": False, "ttfb_ms": None, "speed_mbps": None, "bytes": 0, "perf_reason": f"HTTP {r.status_code}"}
            for chunk in r.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                if ttfb_ms is None:
                    ttfb_ms = max(1, int((time.perf_counter() - t0) * 1000))
                total += len(chunk)
                if time.perf_counter() >= deadline:
                    break
        elapsed = max(0.05, time.perf_counter() - t0)
        mbps = round((total * 8) / (elapsed * 1_000_000), 2)
        return {"perf_ok": total >= 32768, "ttfb_ms": ttfb_ms, "speed_mbps": mbps, "bytes": total, "perf_reason": "OK"}
    except requests.exceptions.Timeout:
        return {"perf_ok": False, "ttfb_ms": ttfb_ms, "speed_mbps": None, "bytes": total, "perf_reason": "таймаут"}
    except Exception:
        return {"perf_ok": False, "ttfb_ms": ttfb_ms, "speed_mbps": None, "bytes": total, "perf_reason": "ошибка"}
    finally:
        session.close()


def compute_perf_score(
    *,
    http204_ok: bool,
    http204_ms: int | None,
    jitter_ms: int | None,
    speed_mbps: float | None,
    services: list[dict[str, Any]],
    ttfb_ms: int | None = None,
    stability_rate: float | None = None,
) -> int:
    if not http204_ok or http204_ms is None:
        return 0
    lat_score = max(0.0, 100.0 - max(0, http204_ms - 80) * 0.16)
    jit_score = max(0.0, 100.0 - (jitter_ms or 0) * 0.5)
    if isinstance(speed_mbps, (int, float)):
        spd_score = min(100.0, speed_mbps * 12.0)
        base = 0.35 * lat_score + 0.45 * spd_score + 0.20 * jit_score
    else:
        base = (0.72 * lat_score + 0.28 * jit_score) * 0.60
    if ttfb_ms is not None:
        first_byte = max(0.0, 100.0 - max(0, ttfb_ms) / 10)
        base = 0.85 * base + 0.15 * first_byte
    if services:
        ratio = sum(1 for s in services if s.get("ok")) / len(services)
        base *= (0.4 + 0.6 * ratio)
    if isinstance(stability_rate, (int, float)):
        base *= (0.65 + 0.35 * max(0.0, min(1.0, float(stability_rate))))
    return max(0, min(100, int(round(base))))


def _check_single_service(svc: dict[str, str], proxy_url: str | None, timeout: float) -> dict[str, Any]:
    url = svc.get("check_url") or svc["url"]
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    session = requests.Session()
    session.trust_env = False
    t0 = time.perf_counter()
    try:
        r = session.get(
            url,
            proxies=proxies,
            timeout=timeout,
            allow_redirects=True,
            stream=True,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/134.0"},
        )
        ms = max(1, int((time.perf_counter() - t0) * 1000))
        code = r.status_code
        body_snip = ""
        if code in (200, 403, 451) and svc["id"] in ("gpt", "gemini", "deepseek"):
            try:
                chunk = next(r.iter_content(chunk_size=4096), b"")
                body_snip = chunk.decode("utf-8", errors="ignore").lower()
            except Exception:
                body_snip = ""
        hdrs_low = {k.lower() for k in r.headers.keys()}
        r.close()

        geo_block = False
        if svc["id"] == "gpt" and code in (403, 451) and ("unsupported" in body_snip or "country" in body_snip or "region" in body_snip):
            geo_block = True
        if svc["id"] == "gemini" and ("isn't currently supported in your country" in body_snip or "unsupported country" in body_snip):
            geo_block = True

        if code in (200, 204, 301, 302, 304) and not geo_block:
            return {"id": svc["id"], "name": svc["name"], "ok": True, "ms": ms, "status": code, "reason": "OK"}
        if code == 202 and svc["id"] == "deepseek":
            return {"id": svc["id"], "name": svc["name"], "ok": True, "ms": ms, "status": code, "reason": "WAF OK"}
        if geo_block:
            return {"id": svc["id"], "name": svc["name"], "ok": False, "ms": ms, "status": code, "reason": "геоблок"}
        if code == 403:
            if svc["id"] in ("gpt", "deepseek") and ("cf-mitigated" in hdrs_low or "just a moment" in body_snip):
                return {"id": svc["id"], "name": svc["name"], "ok": True, "ms": ms, "status": code, "reason": "CF OK"}
            return {"id": svc["id"], "name": svc["name"], "ok": False, "ms": ms, "status": code, "reason": "403 блок"}
        return {"id": svc["id"], "name": svc["name"], "ok": False, "ms": ms, "status": code, "reason": f"HTTP {code}"}
    except requests.exceptions.Timeout:
        return {"id": svc["id"], "name": svc["name"], "ok": False, "ms": None, "status": 0, "reason": "таймаут"}
    except requests.exceptions.SSLError:
        return {"id": svc["id"], "name": svc["name"], "ok": False, "ms": None, "status": 0, "reason": "SSL/DPI"}
    except Exception as exc:
        short = "таймаут" if "timed out" in str(exc).lower() else "нет связи"
        return {"id": svc["id"], "name": svc["name"], "ok": False, "ms": None, "status": 0, "reason": short}
    finally:
        session.close()


def summarize_services(results: list[dict[str, Any]]) -> tuple[int | None, str]:
    ok_ms = [r["ms"] for r in results if r["ok"] and isinstance(r["ms"], int)]
    failed = [r for r in results if not r["ok"]]
    avg = int(round(sum(ok_ms) / len(ok_ms))) if ok_ms else None
    if avg is None:
        return None, "Все сервисы мертвы ♂"
    if not failed:
        label = f"Все {len(results)} живы" if results else "Нет проверенных сервисов"
        return avg, f"Ответ сервисов {avg} мс · {label}"
    dead_txt = ", ".join(f"{r['name']} не работает ({r['reason']})" for r in failed)
    return avg, f"Ответ сервисов {avg} мс · {dead_txt}"


def _build_temp_sb_probe(
    nodes: list[dict[str, Any]],
    phys: dict[str, str],
    relay_node: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, int], int | None]:
    outbounds: list[dict[str, Any]] = []
    inbounds: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    port_map: dict[str, int] = {}
    used_ports: set[int] = set()
    used_tags: set[str] = {"direct", "ru-relay"}
    bind_iface = phys.get("alias") or None
    relay_port: int | None = None
    relay_id: str | None = None

    if relay_node is not None:
        if not (relay_node.get("id") and relay_node.get("supports_singbox", True) and relay_node.get("outbound_sb")):
            raise ValueError("Нет совместимого Relay для sing-box")
        relay_id = str(relay_node.get("id") or "")
        r_ob = json.loads(json.dumps(relay_node["outbound_sb"]))
        for forbidden in ("detour", "bind_interface", "routing_mark", "inet4_bind_address", "inet6_bind_address", "domain_resolver", "domain_strategy"):
            r_ob.pop(forbidden, None)
        r_ob["tag"] = "ru-relay"
        r_ob["domain_resolver"] = "local"
        if bind_iface:
            r_ob["bind_interface"] = bind_iface
        outbounds.append(r_ob)
        relay_port = find_free_port(used_ports)
        used_ports.add(relay_port)
        inbounds.append({"type": "http", "tag": "in-ru-relay", "listen": "127.0.0.1", "listen_port": relay_port})
        rules.append({"inbound": ["in-ru-relay"], "outbound": "ru-relay"})

    for n in nodes:
        if not n.get("supports_singbox", True) or not n.get("outbound_sb"):
            continue
        if relay_id and n["id"] == relay_id:
            continue
        tag = n["id"]
        if tag in used_tags:
            continue
        used_tags.add(tag)
        port = find_free_port(used_ports)
        used_ports.add(port)
        port_map[n["id"]] = port

        ob = json.loads(json.dumps(n["outbound_sb"]))
        for forbidden in ("detour", "bind_interface", "routing_mark", "inet4_bind_address", "inet6_bind_address", "domain_resolver", "domain_strategy"):
            ob.pop(forbidden, None)
        ob["tag"] = tag
        if relay_id:
            ob["detour"] = "ru-relay"
            ob["domain_resolver"] = "dns-relay"
        elif bind_iface:
            ob["bind_interface"] = bind_iface
        outbounds.append(ob)

        in_tag = f"in-{tag}"
        inbounds.append({"type": "http", "tag": in_tag, "listen": "127.0.0.1", "listen_port": port})
        rules.append({"inbound": [in_tag], "outbound": tag})

    direct_ob: dict[str, Any] = {"type": "direct", "tag": "direct"}
    if bind_iface:
        direct_ob["bind_interface"] = bind_iface
    outbounds.append(direct_ob)

    dns_servers: list[dict[str, Any]] = [{"type": "local", "tag": "local", "detour": "direct"}]
    if relay_id:
        dns_servers.append({"type": "https", "tag": "dns-relay", "server": "1.1.1.1", "detour": "ru-relay"})

    cfg: dict[str, Any] = {
        "log": {"level": "error"},
        "dns": {"servers": dns_servers, "strategy": "prefer_ipv4"},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {"rules": rules, "final": "ru-relay" if relay_id else "direct", "default_domain_resolver": "local"},
    }
    return cfg, port_map, relay_port


def _probe_on_http_port(
    port: int,
    services: list[dict[str, str]],
    timeout: float,
    full_services: bool,
    perf_check: bool = False,
) -> dict[str, Any]:
    proxy_url = f"http://127.0.0.1:{port}"
    t204 = _http_204_test(proxy_url, timeout)
    svcs: list[dict[str, Any]] = []
    perf: dict[str, Any] = {"perf_ok": None, "ttfb_ms": None, "speed_mbps": None, "bytes": 0, "perf_reason": ""}
    if t204["ok"] and full_services:
        # Run service checks before the bandwidth burst so they do not contend.
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(services) or 1) as ex:
            svcs = [f.result() for f in [ex.submit(_check_single_service, svc, proxy_url, timeout) for svc in services]]
    if t204["ok"] and perf_check:
        perf = _perf_test(proxy_url, timeout)

    if full_services and t204["ok"]:
        avg, summary = summarize_services(svcs)
        summary = f"HTTP 204: {t204['ms']} мс · {summary}"
    else:
        avg = t204["ms"]
        summary = f"HTTP 204: {avg} мс" if t204["ok"] else f"DEAD ({t204['reason']})"
    if isinstance(perf.get("speed_mbps"), (int, float)):
        summary = f"{summary} · {perf['speed_mbps']} Mbps"
    score = compute_perf_score(
        http204_ok=bool(t204["ok"]),
        http204_ms=t204["ms"],
        jitter_ms=t204.get("jitter_ms"),
        speed_mbps=perf.get("speed_mbps"),
        services=svcs,
        ttfb_ms=perf.get("ttfb_ms"),
    )
    return {
        "http204_ms": t204["ms"],
        "http204_ok": t204["ok"],
        "http204_reason": t204["reason"],
        "jitter_ms": t204.get("jitter_ms"),
        "ttfb_ms": perf.get("ttfb_ms"),
        "speed_mbps": perf.get("speed_mbps"),
        "perf_ok": perf.get("perf_ok"),
        "perf_reason": perf.get("perf_reason"),
        "perf_score": score,
        "avg_ms": avg,
        "service_avg_ms": avg if svcs else None,
        "services": svcs,
        "summary": summary,
    }


def _probe_xray_node(
    node: dict[str, Any] | None,
    settings: dict[str, Any],
    phys: dict[str, str],
    services: list[dict[str, str]],
    full_services: bool,
    perf_check: bool = False,
    *,
    relay_node: dict[str, Any] | None = None,
    relay_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    used_ports: set[int] = set()
    http_port = find_free_port(used_ports)
    used_ports.add(http_port)
    inbounds: list[dict[str, Any]] = []
    outbounds: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    relay_port: int | None = None

    def _strip(o: dict[str, Any]) -> None:
        o.pop("sendThrough", None)
        o.pop("proxySettings", None)
        rs = o.get("streamSettings")
        if isinstance(rs, dict) and isinstance(rs.get("sockopt"), dict):
            for f in ("dialerProxy", "interface", "mark"):
                rs["sockopt"].pop(f, None)

    if relay_node is not None:
        if not relay_node.get("id") or not relay_node.get("outbound_xr"):
            raise ValueError("Нет совместимого Relay для Xray")
        r_ob = normalize_xray_outbound(relay_node["outbound_xr"])
        _strip(r_ob)
        r_ob["tag"] = "ru-relay"
        if phys.get("ip"):
            r_ob["sendThrough"] = phys["ip"]
        outbounds.append(r_ob)
        relay_port = find_free_port(used_ports)
        used_ports.add(relay_port)
        inbounds.append({"tag": "in-relay", "listen": "127.0.0.1", "port": relay_port, "protocol": "http", "settings": {}})
        rules.append({"type": "field", "inboundTag": ["in-relay"], "outboundTag": "ru-relay"})

    if node and node.get("outbound_xr"):
        ob = normalize_xray_outbound(node["outbound_xr"])
        _strip(ob)
        ob["tag"] = "proxy"
        if relay_node and relay_node.get("outbound_xr"):
            ob.setdefault("streamSettings", {}).setdefault("sockopt", {})["dialerProxy"] = "ru-relay"
        elif phys.get("ip"):
            ob["sendThrough"] = phys["ip"]
        outbounds.insert(0, ob)
        inbounds.append({"tag": "http-in", "listen": "127.0.0.1", "port": http_port, "protocol": "http", "settings": {}})
        rules.append({"type": "field", "inboundTag": ["http-in"], "outboundTag": "proxy"})

    direct_ob: dict[str, Any] = {"tag": "direct", "protocol": "freedom", "streamSettings": {"sockopt": {"domainStrategy": "UseIP"}}}
    if phys.get("ip"):
        direct_ob["sendThrough"] = phys["ip"]
    outbounds.append(direct_ob)
    cfg: dict[str, Any] = {
        "log": {"loglevel": "error"},
        "inbounds": inbounds,
        "outbounds": outbounds,
    }
    if rules:
        cfg["routing"] = {"domainStrategy": "AsIs", "rules": rules}
    tag_name = node["id"] if node else f"relay_{relay_node['id'] if relay_node else 'none'}"
    cfg_path = write_runtime_json(f"_probe_xr_{tag_name}_{http_port}.json", cfg)
    env = os.environ.copy()
    env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
    proc = None
    timeout = float(settings.get("ping_timeout_sec", 5.0))
    try:
        proc = subprocess.Popen(
            [settings["xray_path"], "run", "-c", str(cfg_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=CREATION_NO_WINDOW,
        )
        assign_pid_to_job(proc.pid)
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.add(proc)
        check_ports = ([relay_port] if relay_port is not None else []) + ([http_port] if node else [])
        if not check_ports or not all(_wait_port(p, 3.5) for p in check_ports):
            return {"http204_ms": None, "http204_ok": False, "http204_reason": "probe error", "jitter_ms": None, "ttfb_ms": None, "speed_mbps": None, "perf_ok": False, "perf_score": 0, "avg_ms": None, "services": [], "summary": "Xray probe не стартовал"}
        if relay_port is not None and relay_out is not None and not relay_out:
            r_res = _probe_on_http_port(relay_port, [], timeout, False, perf_check=False)
            relay_out.update({
                **r_res,
                "phys_iface": phys.get("alias", ""),
                "phys_ip": phys.get("ip", ""),
                "phys_missing": not bool(phys.get("ip")),
                "checked_at": int(time.time()),
            })
        if not node:
            return dict(relay_out or {})
        return _probe_on_http_port(http_port, services, timeout, full_services, perf_check=perf_check)
    finally:
        _stop_proc(proc)
        try:
            cfg_path.unlink(missing_ok=True)
        except Exception:
            pass


def _probe_sb_batch(
    sb_nodes: list[dict[str, Any]],
    settings: dict[str, Any],
    phys: dict[str, str],
    services: list[dict[str, str]],
    timeout: float,
    full_services: bool,
    perf_check: bool,
    phys_missing: bool,
    now: int,
    relay_node: dict[str, Any] | None = None,
    relay_out: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    cfg, port_map, relay_port = _build_temp_sb_probe(sb_nodes, phys, relay_node=relay_node)
    # Windows system DNS can work even when a bound local DNS detour times out.
    # Never bootstrap chained exits on the physical network.
    first_hops = [o for o in cfg["outbounds"] if o.get("server") and not o.get("detour")]

    def resolve(ob):
        try:
            pin_first_hop(ob, True, {})
        except (ValueError, KeyError, OSError):
            pass  # Leave DNS to the core if the system resolver is unavailable.

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(resolve, first_hops))
    cfg_path = write_runtime_json(f"_probe_sb_{os.getpid()}_{uuid.uuid4().hex[:8]}.json", cfg)
    proc = None
    try:
        proc = subprocess.Popen(
            [settings["sing_box_path"], "run", "-c", str(cfg_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATION_NO_WINDOW,
        )
        assign_pid_to_job(proc.pid)
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.add(proc)
        # Scale startup deadline gently with batch size so large subscriptions don't time out.
        deadline = time.monotonic() + min(15.0, 5.0 + (len(port_map) + (1 if relay_port else 0)) * 0.08)
        all_ports = list(port_map.values()) + ([relay_port] if relay_port is not None else [])
        ports_ready = bool(all_ports) and all(
            proc.poll() is None and _wait_port(p, max(0.2, deadline - time.monotonic()))
            for p in all_ports
        )
        if ports_ready:
            time.sleep(0.15)
            # Probe RU Relay alone first (HTTP 204 only — AI services are expected to geo-block RU IPs).
            if relay_port is not None and relay_out is not None and not relay_out:
                r_res = _probe_on_http_port(relay_port, [], timeout, False, perf_check=False)
                relay_out.update({
                    **r_res,
                    "phys_iface": phys.get("alias", ""),
                    "phys_ip": phys.get("ip", ""),
                    "phys_missing": phys_missing,
                    "checked_at": now,
                })
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                futs = {
                    ex.submit(_probe_on_http_port, port, services, timeout, full_services, perf_check): nid
                    for nid, port in port_map.items()
                }
                for f, nid in futs.items():
                    r = f.result()
                    results[nid] = {
                        **r,
                        "via_relay_id": relay_node["id"] if relay_node else None,
                        "phys_iface": phys.get("alias", ""),
                        "phys_ip": phys.get("ip", ""),
                        "phys_missing": phys_missing,
                        "checked_at": now,
                    }
            return results
    finally:
        _stop_proc(proc)
        try:
            cfg_path.unlink(missing_ok=True)
        except Exception:
            pass

    # One malformed outbound in a multi-node batch crashes sing-box for all of them.
    # Split the batch recursively to isolate bad nodes instead of marking healthy ones dead.
    if len(sb_nodes) > 1:
        mid = len(sb_nodes) // 2
        results.update(_probe_sb_batch(sb_nodes[:mid], settings, phys, services, timeout, full_services, perf_check, phys_missing, now, relay_node=relay_node, relay_out=relay_out))
        results.update(_probe_sb_batch(sb_nodes[mid:], settings, phys, services, timeout, full_services, perf_check, phys_missing, now, relay_node=relay_node, relay_out=relay_out))
        return results

    for n in sb_nodes:
        results[n["id"]] = {
            "http204_ms": None,
            "http204_ok": False,
            "http204_reason": "probe error",
            "jitter_ms": None,
            "ttfb_ms": None,
            "speed_mbps": None,
            "perf_ok": False,
            "perf_score": 0,
            "avg_ms": None,
            "services": [],
            "summary": "sing-box probe не стартовал",
            "via_relay_id": relay_node["id"] if relay_node else None,
            "phys_iface": phys.get("alias", ""),
            "phys_ip": phys.get("ip", ""),
            "phys_missing": phys_missing,
            "checked_at": now,
        }
    return results


def probe_nodes(
    nodes: list[dict[str, Any]],
    settings: dict[str, Any],
    *,
    full_services: bool = True,
    perf_check: bool = False,
    relay_node: dict[str, Any] | None = None,
    relay_result: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Pure HTTP 204 + optional performance & 5-service probe, bound to physical interface."""
    if settings.get("routing_profile") == "ru_relay":
        expected = (settings.get("ru_relay") or {}).get("relay_node_id")
        if not expected or not relay_node or relay_node.get("id") != expected:
            raise ValueError("Нельзя проверять Exit в обход выбранного RU Relay")
    phys = {} if DEV_MODE else detect_physical_interface()
    services = settings.get("services") or []
    timeout = float(settings.get("ping_timeout_sec", 5.0))
    now = int(time.time())
    results: dict[str, dict[str, Any]] = {}

    sb_nodes: list[dict[str, Any]] = []
    xr_only_nodes: list[dict[str, Any]] = []
    relay_can_sb = bool(relay_node and relay_node.get("supports_singbox", True) and relay_node.get("outbound_sb"))
    relay_can_xr = bool(relay_node and relay_node.get("outbound_xr"))
    for n in nodes:
        if relay_node is not None:
            engine = relay_engine(relay_node, n)
            if engine == "sing-box":
                sb_nodes.append(n)
            elif engine == "xray":
                xr_only_nodes.append(n)
        elif n.get("supports_singbox", True) and n.get("outbound_sb"):
            sb_nodes.append(n)
        elif n.get("outbound_xr"):
            xr_only_nodes.append(n)
    phys_missing = not bool(phys.get("ip"))

    if sb_nodes:
        # Cap each sing-box batch to 40 nodes to avoid socket exhaustion and slow startup.
        for offset in range(0, len(sb_nodes), 40):
            chunk = sb_nodes[offset:offset + 40]
            results.update(
                _probe_sb_batch(
                    chunk,
                    settings,
                    phys,
                    services,
                    timeout,
                    full_services,
                    perf_check,
                    phys_missing,
                    now,
                    relay_node=relay_node,
                    relay_out=relay_result,
                )
            )
    elif relay_node and relay_can_sb and not xr_only_nodes and relay_result is not None:
        # Allow probing the sing-box relay node alone when no exit candidates were passed.
        _probe_sb_batch(
            [],
            settings,
            phys,
            services,
            timeout,
            False,
            False,
            phys_missing,
            now,
            relay_node=relay_node,
            relay_out=relay_result,
        )

    if xr_only_nodes:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(xr_only_nodes))) as ex:
            futs = {
                ex.submit(
                    _probe_xray_node,
                    n,
                    settings,
                    phys,
                    services,
                    full_services,
                    perf_check,
                    relay_node=relay_node if relay_can_xr else None,
                    relay_out=relay_result if (relay_can_xr and idx == 0 and relay_result is not None and not relay_result) else None,
                ): n["id"]
                for idx, n in enumerate(xr_only_nodes)
            }
            for f, nid in futs.items():
                xr_res = f.result()
                results[nid] = {
                    **xr_res,
                    "via_relay_id": relay_node["id"] if (relay_node and relay_can_xr) else None,
                    "phys_iface": phys.get("alias", ""),
                    "phys_ip": phys.get("ip", ""),
                    "phys_missing": phys_missing,
                    "checked_at": now,
                }
    elif relay_node and relay_can_xr and not relay_can_sb and relay_result is not None and not relay_result:
        _probe_xray_node(None, settings, phys, [], False, False, relay_node=relay_node, relay_out=relay_result)

    return results
