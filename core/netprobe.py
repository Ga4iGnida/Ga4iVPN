from __future__ import annotations

import concurrent.futures
import json
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import requests

from .builders import write_runtime_json

IGNORE_IFACE_RE = re.compile(
    r"loopback|singbox|ga4ivpn|wintun|tailscale|radmin|zerotier|hamachi|tun|tap|vethernet|wsl|docker",
    re.I,
)

CREATION_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

HTTP_204_URLS = [
    "https://cp.cloudflare.com/generate_204",
    "https://www.gstatic.com/generate_204",
]
PERF_DOWNLOAD_URL = "https://speed.cloudflare.com/__down?bytes=262144"


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_interface_lock = threading.Lock()
_interface_until = 0.0
_interface: dict[str, str] = {}


def detect_physical_interface() -> dict[str, str]:
    global _interface_until, _interface
    with _interface_lock:
        if time.monotonic() >= _interface_until:
            _interface = _detect_interface()
            _interface_until = time.monotonic() + (30 if _interface.get("ip") else 3)
        return _interface.copy()


def _detect_interface() -> dict[str, str]:
    """Detect real physical IPv4 interface alias & IP to bypass any active TUN."""
    fallback = {"alias": "", "ip": "", "gateway": ""}
    if os.name != "nt":
        return fallback
    ps = r"""
$routes = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object RouteMetric
$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue
$out = @()
foreach ($r in $routes) {
  $ip = ($ips | Where-Object { $_.InterfaceIndex -eq $r.InterfaceIndex } | Select-Object -First 1).IPAddress
  if ($ip) {
    $out += [PSCustomObject]@{ alias=$r.InterfaceAlias; ip=$ip; gateway=$r.NextHop; metric=$r.RouteMetric }
  }
}
$out | ConvertTo-Json -Compress
"""
    try:
        raw = subprocess.check_output(
            [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", ps],
            text=True,
            timeout=6,
            creationflags=CREATION_NO_WINDOW,
        ).strip()
        if not raw:
            return fallback
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        for row in data:
            alias = str(row.get("alias", ""))
            if not IGNORE_IFACE_RE.search(alias):
                return {"alias": alias, "ip": str(row.get("ip", "")), "gateway": str(row.get("gateway", ""))}
        if data:
            return {"alias": str(data[0].get("alias", "")), "ip": str(data[0].get("ip", "")), "gateway": str(data[0].get("gateway", ""))}
    except Exception:
        pass
    return fallback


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
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _http_204_test(proxy_url: str, timeout: float) -> dict[str, Any]:
    """Warm HTTP 204 RTT through isolated proxy bound to physical interface (matches Happ/Clash).
    1st request warms DNS + proxy/TLS handshake; 2nd request on keep-alive measures true RTT.
    """
    proxies = {"http": proxy_url, "https": proxy_url}
    last_reason = "таймаут"
    session = requests.Session()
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
                return {"ok": True, "ms": cold_ms, "cold_ms": cold_ms, "jitter_ms": 0, "status": r1.status_code, "url": url, "reason": "204 OK"}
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
    try:
        with requests.get(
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


def compute_perf_score(
    *,
    http204_ok: bool,
    http204_ms: int | None,
    jitter_ms: int | None,
    speed_mbps: float | None,
    services: list[dict[str, Any]],
    ttfb_ms: int | None = None,
) -> int:
    if not http204_ok or http204_ms is None:
        return 0
    lat_score = max(0.0, 100.0 - max(0, http204_ms - 80) * 0.16)
    jit_score = max(0.0, 100.0 - (jitter_ms or 0) * 0.5)
    if isinstance(speed_mbps, (int, float)):
        spd_score = min(100.0, speed_mbps * 8.0)
        base = 0.40 * lat_score + 0.40 * spd_score + 0.20 * jit_score
    else:
        base = 0.72 * lat_score + 0.28 * jit_score
    if ttfb_ms is not None:
        first_byte = max(0.0, 100.0 - max(0, ttfb_ms) / 10)
        base = 0.85 * base + 0.15 * first_byte
    if services:
        ratio = sum(1 for s in services if s.get("ok")) / len(services)
        base *= (0.4 + 0.6 * ratio)
    return max(0, min(100, int(round(base))))


def _check_single_service(svc: dict[str, str], proxy_url: str | None, timeout: float) -> dict[str, Any]:
    url = svc.get("check_url") or svc["url"]
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    t0 = time.perf_counter()
    try:
        r = requests.get(
            url,
            proxies=proxies,
            timeout=timeout,
            allow_redirects=True,
            stream=True,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"},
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


def summarize_services(results: list[dict[str, Any]]) -> tuple[int | None, str]:
    ok_ms = [r["ms"] for r in results if r["ok"] and isinstance(r["ms"], int)]
    failed = [r for r in results if not r["ok"]]
    avg = int(round(sum(ok_ms) / len(ok_ms))) if ok_ms else None
    if avg is None:
        return None, "Все сервисы мертвы ♂"
    if not failed:
        return avg, f"Пинг {avg} мс · Все 5 живы"
    dead_txt = ", ".join(f"{r['name']} не работает ({r['reason']})" for r in failed)
    return avg, f"Пинг {avg} мс · {dead_txt}"


def _build_temp_sb_probe(nodes: list[dict[str, Any]], phys: dict[str, str]) -> tuple[dict[str, Any], dict[str, int]]:
    outbounds: list[dict[str, Any]] = []
    inbounds: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    port_map: dict[str, int] = {}
    used_tags: set[str] = {"direct"}
    bind_iface = phys.get("alias") or None

    for n in nodes:
        if not n.get("supports_singbox", True) or not n.get("outbound_sb"):
            continue
        tag = n["id"]
        if tag in used_tags:
            continue
        used_tags.add(tag)
        port = find_free_port()
        port_map[n["id"]] = port

        ob = json.loads(json.dumps(n["outbound_sb"]))
        ob["tag"] = tag
        if bind_iface:
            ob["bind_interface"] = bind_iface
        outbounds.append(ob)

        in_tag = f"in-{tag}"
        inbounds.append({"type": "http", "tag": in_tag, "listen": "127.0.0.1", "listen_port": port})
        rules.append({"inbound": [in_tag], "outbound": tag})

    direct_ob: dict[str, Any] = {"type": "direct", "tag": "direct"}
    if bind_iface:
        direct_ob["bind_interface"] = bind_iface
    outbounds.append(direct_ob)

    cfg: dict[str, Any] = {
        "log": {"level": "error"},
        "dns": {"servers": [{"type": "udp", "tag": "local", "server": "77.88.8.8"}], "strategy": "prefer_ipv4"},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "route": {"rules": rules, "final": "direct", "default_domain_resolver": "local"},
    }
    return cfg, port_map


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
    if t204["ok"] and (full_services or perf_check):
        with concurrent.futures.ThreadPoolExecutor(max_workers=(len(services) if full_services else 1) + (1 if perf_check else 0)) as ex:
            svc_futs = [ex.submit(_check_single_service, svc, proxy_url, timeout) for svc in services] if full_services else []
            perf_fut = ex.submit(_perf_test, proxy_url, timeout) if perf_check else None
            if full_services:
                svcs = [f.result() for f in svc_futs]
            if perf_fut is not None:
                perf = perf_fut.result()
    elif full_services:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(services) or 1) as ex:
            svcs = [f.result() for f in [ex.submit(_check_single_service, svc, proxy_url, timeout) for svc in services]]

    if full_services:
        avg, summary = summarize_services(svcs)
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
        "services": svcs,
        "summary": summary,
    }


def _probe_xray_node(
    node: dict[str, Any],
    settings: dict[str, Any],
    phys: dict[str, str],
    services: list[dict[str, str]],
    full_services: bool,
    perf_check: bool = False,
) -> dict[str, Any]:
    http_port = find_free_port()
    ob = json.loads(json.dumps(node["outbound_xr"]))
    ob["tag"] = "proxy"
    if phys.get("ip"):
        ob["sendThrough"] = phys["ip"]
    direct_ob: dict[str, Any] = {"tag": "direct", "protocol": "freedom", "streamSettings": {"sockopt": {"domainStrategy": "UseIP"}}}
    if phys.get("ip"):
        direct_ob["sendThrough"] = phys["ip"]
    cfg = {
        "log": {"loglevel": "error"},
        "inbounds": [{"tag": "http-in", "listen": "127.0.0.1", "port": http_port, "protocol": "http", "settings": {}}],
        "outbounds": [ob, direct_ob],
    }
    cfg_path = write_runtime_json(f"_probe_xr_{node['id']}_{http_port}.json", cfg)
    env = os.environ.copy()
    env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
    proc = None
    try:
        proc = subprocess.Popen(
            [settings["xray_path"], "run", "-c", str(cfg_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=CREATION_NO_WINDOW,
        )
        if not _wait_port(http_port, 3.5):
            return {"http204_ms": None, "http204_ok": False, "http204_reason": "probe error", "jitter_ms": None, "ttfb_ms": None, "speed_mbps": None, "perf_ok": False, "perf_score": 0, "avg_ms": None, "services": [], "summary": "Xray probe не стартовал"}
        return _probe_on_http_port(http_port, services, float(settings.get("ping_timeout_sec", 5.0)), full_services, perf_check=perf_check)
    finally:
        _stop_proc(proc)
        try:
            cfg_path.unlink(missing_ok=True)
        except Exception:
            pass


def probe_nodes(
    nodes: list[dict[str, Any]],
    settings: dict[str, Any],
    *,
    full_services: bool = True,
    perf_check: bool = False,
) -> dict[str, dict[str, Any]]:
    """Pure HTTP 204 + optional performance & 5-service probe, bound to physical interface."""
    phys = detect_physical_interface()
    services = settings.get("services") or []
    timeout = float(settings.get("ping_timeout_sec", 5.0))
    now = int(time.time())
    results: dict[str, dict[str, Any]] = {}

    sb_nodes = [n for n in nodes if n.get("supports_singbox", True) and n.get("outbound_sb")]
    xr_only_nodes = [n for n in nodes if n not in sb_nodes and n.get("outbound_xr")]

    if sb_nodes:
        cfg, port_map = _build_temp_sb_probe(sb_nodes, phys)
        cfg_path = write_runtime_json(f"_probe_sb_{find_free_port()}.json", cfg)
        proc = None
        try:
            proc = subprocess.Popen(
                [settings["sing_box_path"], "run", "-c", str(cfg_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATION_NO_WINDOW,
            )
            first_port = next(iter(port_map.values()), None)
            if first_port and _wait_port(first_port, 5.0):
                time.sleep(0.25)
                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                    futs = {
                        ex.submit(_probe_on_http_port, port, services, timeout, full_services, perf_check): nid
                        for nid, port in port_map.items()
                    }
                    for f, nid in futs.items():
                        r = f.result()
                        results[nid] = {
                            **r,
                            "phys_iface": phys.get("alias", ""),
                            "phys_ip": phys.get("ip", ""),
                            "checked_at": now,
                        }
            else:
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
                        "phys_iface": phys.get("alias", ""),
                        "phys_ip": phys.get("ip", ""),
                        "checked_at": now,
                    }
        finally:
            _stop_proc(proc)
            try:
                cfg_path.unlink(missing_ok=True)
            except Exception:
                pass

    for n in xr_only_nodes:
        xr_res = _probe_xray_node(n, settings, phys, services, full_services, perf_check=perf_check)
        results[n["id"]] = {
            **xr_res,
            "phys_iface": phys.get("alias", ""),
            "phys_ip": phys.get("ip", ""),
            "checked_at": now,
        }

    return results
