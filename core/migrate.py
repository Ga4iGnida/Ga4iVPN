"""Import subscriptions, nodes, and Split-TUN rules from popular Windows VPN clients.
Focused scope: Hiddify, v2rayN, Clash/Mihomo, plus manual JSON/YAML config files.
Always read-only on source files and non-destructive (merges into existing Ga4iVPN state).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from .parsers import is_safe_remote_url, parse_text_or_config
from .store import COUNTRY_PRESETS

MAX_CONFIG_BYTES = 2 * 1024 * 1024
_KNOWN_COUNTRIES = {c["code"] for c in COUNTRY_PRESETS}
_URL_RE = re.compile(r"https?://[^\s\"'<>\\\x00-\x1f]{8,512}")


def _empty_rules() -> dict[str, list[str]]:
    return {
        "countries": [],
        "geosites": [],
        "geoips": [],
        "domain_suffix": [],
        "ip_cidr": [],
        "process_name": [],
    }


def _add_unique(bucket: list[str], values: Any, *, lower: bool = False) -> None:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return
    for raw in values:
        if not isinstance(raw, str):
            continue
        val = raw.strip().lstrip(".")
        if lower:
            val = val.lower()
        if val and val not in bucket:
            bucket.append(val)


def _add_geo(rules: dict[str, list[str]], kind: str, raw: str) -> None:
    code = raw.strip().lower()
    for prefix in ("geoip-", "geosite-category-", "geosite-"):
        if code.startswith(prefix):
            code = code[len(prefix):]
    if code in _KNOWN_COUNTRIES:
        _add_unique(rules["countries"], code, lower=True)
    elif kind == "geoip":
        _add_unique(rules["geoips"], f"geoip-{code}" if not code.startswith("geoip-") else code, lower=True)
    else:
        _add_unique(rules["geosites"], f"geosite-{code}" if not code.startswith("geosite-") else code, lower=True)


def _extract_singbox_rules(data: dict[str, Any], rules: dict[str, list[str]]) -> None:
    route = data.get("route")
    if not isinstance(route, dict):
        return
    for rule in route.get("rules") or []:
        if not isinstance(rule, dict):
            continue
        outbound = str(rule.get("outbound") or rule.get("action") or "").lower()
        if outbound not in ("direct", "bypass"):
            continue
        _add_unique(rules["domain_suffix"], rule.get("domain_suffix") or [], lower=True)
        _add_unique(rules["domain_suffix"], rule.get("domain") or [], lower=True)
        _add_unique(rules["ip_cidr"], rule.get("ip_cidr") or [])
        _add_unique(rules["process_name"], rule.get("process_name") or [])
        for rs in rule.get("rule_set") or []:
            if isinstance(rs, str):
                _add_geo(rules, "geoip" if "geoip" in rs.lower() else "geosite", rs)
        for g in rule.get("geoip") or []:
            if isinstance(g, str):
                _add_geo(rules, "geoip", g)
        for g in rule.get("geosite") or []:
            if isinstance(g, str):
                _add_geo(rules, "geosite", g)
    # Hiddify settings often store direct regions / rule toggles at top level.
    region = data.get("region")
    if isinstance(region, str) and region.strip().lower() in _KNOWN_COUNTRIES:
        _add_unique(rules["countries"], region.strip().lower(), lower=True)


def _extract_clash_rules(data: dict[str, Any], rules: dict[str, list[str]]) -> None:
    for entry in data.get("rules") or []:
        if not isinstance(entry, str):
            continue
        parts = [p.strip() for p in entry.split(",")]
        if len(parts) < 3 or parts[2].upper() not in ("DIRECT", "BYPASS"):
            continue
        kind, val = parts[0].upper(), parts[1]
        if kind in ("DOMAIN-SUFFIX", "DOMAIN"):
            _add_unique(rules["domain_suffix"], val, lower=True)
        elif kind in ("IP-CIDR", "IP-CIDR6"):
            _add_unique(rules["ip_cidr"], val)
        elif kind == "PROCESS-NAME":
            _add_unique(rules["process_name"], val)
        elif kind == "GEOIP":
            _add_geo(rules, "geoip", val)
        elif kind == "GEOSITE":
            _add_geo(rules, "geosite", val)


def _extract_v2rayn_rules(data: dict[str, Any], rules: dict[str, list[str]]) -> None:
    routing = data.get("routingBasicItem") or {}
    if isinstance(routing, dict) and str(routing.get("domainStrategy") or ""):
        pass
    for rule in (data.get("routing") or {}).get("rules") or []:
        if not isinstance(rule, dict):
            continue
        if str(rule.get("outboundTag") or "").lower() != "direct":
            continue
        for dom in rule.get("domain") or []:
            if not isinstance(dom, str):
                continue
            if dom.startswith("geosite:"):
                _add_geo(rules, "geosite", dom.split(":", 1)[1])
            elif dom.startswith(("domain:", "full:")):
                _add_unique(rules["domain_suffix"], dom.split(":", 1)[1], lower=True)
        for ip in rule.get("ip") or []:
            if not isinstance(ip, str):
                continue
            if ip.startswith("geoip:"):
                _add_geo(rules, "geoip", ip.split(":", 1)[1])
            elif "/" in ip:
                _add_unique(rules["ip_cidr"], ip)
        _add_unique(rules["process_name"], rule.get("process") or [])


def _client_paths() -> dict[str, list[Path]]:
    appdata = Path(os.environ.get("APPDATA", ""))
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    home = Path.home()
    return {
        "hiddify": [
            appdata / "Hiddify" / "hiddify",
            local / "Hiddify",
            appdata / "app.hiddify.com",
        ],
        "v2rayn": [
            appdata / "v2rayN",
            local / "v2rayN",
        ],
        "clash": [
            home / ".config" / "clash",
            home / ".config" / "mihomo",
            appdata / "clash-verge",
            appdata / "io.github.clash-verge-rev.clash-verge-rev",
        ],
    }


def detect_clients() -> list[dict[str, str]]:
    labels = {"hiddify": "Hiddify", "v2rayn": "v2rayN", "clash": "Clash / Mihomo"}
    found: list[dict[str, str]] = []
    for key, dirs in _client_paths().items():
        for d in dirs:
            if d and d.is_dir():
                found.append({"id": key, "name": labels[key], "path": str(d)})
                break
    return found


def _read_text_limited(path: Path) -> str:
    if not path.is_file() or path.stat().st_size > MAX_CONFIG_BYTES:
        return ""
    return path.read_text(encoding="utf-8", errors="ignore")


def _extract_urls_from_text(text: str, out: list[str]) -> None:
    for m in _URL_RE.findall(text):
        url = m.rstrip(".,;)]}")
        low = url.lower()
        if any(skip in low for skip in ("github.com", "githubusercontent.com", "cloudflare", "google", "jsdelivr")):
            continue
        if is_safe_remote_url(url) and url not in out:
            out.append(url)


def _extract_sqlite_subs(db_path: Path, out: list[str]) -> None:
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        try:
            cur = conn.cursor()
            tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for tbl in tables:
                if tbl.lower() not in ("subitem", "profiles", "profile", "profile_entries"):
                    continue
                cols = [r[1] for r in cur.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
                url_cols = [c for c in cols if "url" in c.lower()]
                for col in url_cols:
                    for (val,) in cur.execute(f'SELECT "{col}" FROM "{tbl}" LIMIT 100').fetchall():
                        if isinstance(val, str):
                            url = val.strip()
                            if url.lower().startswith(("http://", "https://")) and is_safe_remote_url(url) and url not in out:
                                out.append(url)
        finally:
            conn.close()
    except Exception:
        pass


def extract_from_text(text: str, group: str = "Imported") -> dict[str, Any]:
    rules = _empty_rules()
    subs: list[str] = []
    nodes: list[dict[str, Any]] = []
    raw = text.strip()
    if not raw or len(raw) > MAX_CONFIG_BYTES:
        return {"subs": subs, "nodes": nodes, "rules": rules}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                _extract_singbox_rules(data, rules)
                _extract_v2rayn_rules(data, rules)
                for key in ("url", "subscription", "subscription_url", "sub_url"):
                    v = data.get(key)
                    if isinstance(v, str) and v.lower().startswith(("http://", "https://")) and is_safe_remote_url(v) and v not in subs:
                        subs.append(v)
        except Exception:
            pass
    elif any(k in raw for k in ("rules:", "proxies:", "items:")):
        try:
            data = yaml.safe_load(raw)
            if isinstance(data, dict):
                _extract_clash_rules(data, rules)
                for item in data.get("items") or []:
                    if isinstance(item, dict) and isinstance(item.get("url"), str):
                        url = item["url"].strip()
                        if url.lower().startswith(("http://", "https://")) and is_safe_remote_url(url) and url not in subs:
                            subs.append(url)
        except Exception:
            pass
    try:
        nodes = parse_text_or_config(raw, group=group)
    except Exception:
        nodes = []
    if not subs and not nodes:
        _extract_urls_from_text(raw, subs)
    return {"subs": subs, "nodes": nodes, "rules": rules}


def extract_from_client(client_id: str) -> dict[str, Any]:
    dirs = [d for d in _client_paths().get(client_id, []) if d and d.is_dir()]
    if not dirs:
        raise ValueError(f"Папка клиента «{client_id}» не найдена")
    root = dirs[0]
    group = {"hiddify": "Hiddify", "v2rayn": "v2rayN", "clash": "Clash"}.get(client_id, "Imported")
    subs: list[str] = []
    nodes: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    rules = _empty_rules()

    for path in list(root.rglob("*"))[:200]:
        if not path.is_file():
            continue
        suf = path.suffix.lower()
        if suf in (".db", ".sqlite", ".sqlite3"):
            _extract_sqlite_subs(path, subs)
        elif suf in (".json", ".yaml", ".yml"):
            text = _read_text_limited(path)
            if not text:
                continue
            part = extract_from_text(text, group=group)
            for u in part["subs"]:
                if u not in subs:
                    subs.append(u)
            for n in part["nodes"]:
                if n["id"] not in seen_ids:
                    seen_ids.add(n["id"])
                    nodes.append(n)
            for k in rules:
                _add_unique(rules[k], part["rules"][k], lower=k in ("countries", "geosites", "geoips", "domain_suffix"))
    return {"group": group, "subs": subs[:20], "nodes": nodes, "rules": rules}


def merge_split_tun(current: dict[str, Any], incoming: dict[str, list[str]]) -> tuple[dict[str, Any], int]:
    merged = {k: (list(v) if isinstance(v, list) else v) for k, v in current.items()}
    added = 0
    for key in ("countries", "geosites", "geoips", "domain_suffix", "ip_cidr", "process_name"):
        vals = incoming.get(key) or []
        if not vals:
            continue
        dst = list(merged.get(key) or [])
        before = len(dst)
        _add_unique(dst, vals, lower=key in ("countries", "geosites", "geoips", "domain_suffix"))
        added += len(dst) - before
        merged[key] = dst
    return merged, added
