from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
RUNTIME_DIR = DATA_DIR / "runtime"
LOGS_DIR = DATA_DIR / "logs"

SETTINGS_FILE = DATA_DIR / "settings.json"
NODES_FILE = DATA_DIR / "nodes.json"
SUBS_FILE = DATA_DIR / "subscriptions.json"
SPLIT_TUN_FILE = DATA_DIR / "split-tun.json"
STATE_FILE = DATA_DIR / "state.json"

DEPS_DIR = ROOT_DIR / "deps"
CORE_FILES = {
    "sing_box_path": "sing-box.exe",
    "xray_path": "xray.exe",
    "wintun_path": "wintun.dll",
    "geoip_dat_path": "geoip.dat",
    "geosite_dat_path": "geosite.dat",
}
BINARIES = {
    "sing-box.exe": "221a7ecb4e3caa723f77976ed4e085d625f54d776d1425492aeef4a90cb814d6",
    "libcronet.dll": "605af9efeb8daeab3926f6c3f34e0f075edf31645e2952be2e2a5dca13a97fc2",
    "xray.exe": "ae822a90c80378365c4656b6606b3f226d36aa7cd4c1255c37fb8f031fcab3eb",
    "wintun.dll": "e5da8447dc2c320edc0fc52fa01885c103de8c118481f683643cacc3220dafce",
}


def verify_binaries() -> None:
    for name, digest in BINARIES.items():
        path = DEPS_DIR / name
        if path.resolve() != path or not path.is_file():
            raise RuntimeError(f"Файл не найден или является ссылкой: {path}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise RuntimeError(f"Контрольная сумма {name} не совпадает. Распакуйте официальный архив заново.")


DEFAULT_SERVICES: list[dict[str, str]] = [
    {"id": "gpt", "name": "GPT", "url": "https://chatgpt.com/cdn-cgi/trace", "check_url": "https://chatgpt.com/"},
    {"id": "gemini", "name": "Gemini", "url": "https://gemini.google.com/", "check_url": "https://gemini.google.com/"},
    {"id": "deepseek", "name": "DeepSeek", "url": "https://chat.deepseek.com/", "check_url": "https://chat.deepseek.com/"},
    {"id": "youtube", "name": "YouTube", "url": "https://www.youtube.com/generate_204", "check_url": "https://www.youtube.com/generate_204"},
    {"id": "steam", "name": "Steam", "url": "https://store.steampowered.com/favicon.ico", "check_url": "https://store.steampowered.com/"},
]

COUNTRY_PRESETS = [
    {"code": "ru", "label": "RU (Россия)", "geoip": "geoip-ru", "geosite": "geosite-category-ru"},
    {"code": "ua", "label": "UA (Украина)", "geoip": "geoip-ua", "geosite": ""},
    {"code": "by", "label": "BY (Беларусь)", "geoip": "geoip-by", "geosite": ""},
    {"code": "kz", "label": "KZ (Казахстан)", "geoip": "geoip-kz", "geosite": ""},
    {"code": "cn", "label": "CN (Китай)", "geoip": "geoip-cn", "geosite": "geosite-cn"},
]


def default_settings() -> dict[str, Any]:
    return {
        **{key: str(DEPS_DIR / name) for key, name in CORE_FILES.items()},
        "tun_interface": "ga4ivpn-tun",
        "tun_address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"],
        "tun_mtu": 1500,
        "clash_api_listen": "127.0.0.1:9091",
        "clash_api_secret": secrets.token_hex(16),
        "xray_api_listen": "127.0.0.1:10001",
        "local_socks_port": 10808,
        "local_mixed_port": 10809,
        "auto_switch": {
            "enabled": False,
            "mode": "fastest",
            "perf_check": True,
            "min_speed_mbps": 0.5,
            "max_jitter_ms": 250,
            "interval_sec": 45,
            "max_avg_ping_ms": 450,
            "fail_threshold": 2,
            "cooldown_sec": 150,
            "require_services": ["gpt", "gemini"],
            "allow_cross_engine": True,
        },
        "ping_timeout_sec": 5.0,
        "services": DEFAULT_SERVICES,
        "srs_base_url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set",
        "geoip_srs_base_url": "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set",
    }


def default_split_tun() -> dict[str, Any]:
    return {
        "enabled": True,
        "mode": "blacklist",
        "countries": ["ru"],
        "geosites": [],
        "geoips": [],
        "ip_cidr": [],
        "domain_suffix": ["ru"],
        "process_name": [],
        "process_path": [],
        "process_path_regex": [],
        "proxy_override_domains": [],
    }


def ensure_dirs() -> None:
    for d in (DATA_DIR, RUNTIME_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default: Any) -> Any:
    ensure_dirs()
    if not path.exists():
        save_json(path, default)
        return json.loads(json.dumps(default))
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return json.loads(json.dumps(default))


def save_json(path: Path, data: Any) -> None:
    ensure_dirs()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Store:
    def __init__(self) -> None:
        ensure_dirs()

    def get_prefs(self) -> dict[str, Any]:
        return load_json(DATA_DIR / "arcade.json", {"fighter": 0, "linked": True, "sound": True})

    def save_prefs(self, prefs: dict[str, Any]) -> None:
        fighter = prefs.get("fighter")
        if type(fighter) is not int or fighter not in range(3) or any(
            type(prefs.get(key)) is not bool for key in ("linked", "sound")
        ):
            raise ValueError("Неверные настройки бойца")
        save_json(DATA_DIR / "arcade.json", {key: prefs[key] for key in ("fighter", "sound", "linked")})

    def get_settings(self) -> dict[str, Any]:
        base = default_settings()
        cur = load_json(SETTINGS_FILE, base)
        merged = {**base, **{k: v for k, v in cur.items() if k not in CORE_FILES}}
        if isinstance(cur.get("auto_switch"), dict):
            merged["auto_switch"] = {**base["auto_switch"], **cur["auto_switch"]}
        if not cur.get("services"):
            merged["services"] = base["services"]
        return merged

    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_settings()
        for k, v in data.items():
            if k in CORE_FILES:
                continue
            if k == "auto_switch" and isinstance(v, dict):
                cur["auto_switch"] = {**cur["auto_switch"], **v}
            else:
                cur[k] = v
        save_json(SETTINGS_FILE, cur)
        return cur

    def get_nodes(self) -> list[dict[str, Any]]:
        return load_json(NODES_FILE, [])

    def save_nodes(self, nodes: list[dict[str, Any]]) -> None:
        save_json(NODES_FILE, nodes)

    def get_subs(self) -> list[dict[str, Any]]:
        return load_json(SUBS_FILE, [])

    def save_subs(self, subs: list[dict[str, Any]]) -> None:
        save_json(SUBS_FILE, subs)

    def get_split_tun(self) -> dict[str, Any]:
        base = default_split_tun()
        cur = load_json(SPLIT_TUN_FILE, base)
        return {**base, **cur}

    def save_split_tun(self, data: dict[str, Any]) -> dict[str, Any]:
        cur = {**default_split_tun(), **data}
        # Normalize lists
        for key in (
            "countries",
            "geosites",
            "geoips",
            "ip_cidr",
            "domain_suffix",
            "process_name",
            "process_path",
            "process_path_regex",
            "proxy_override_domains",
        ):
            vals = cur.get(key) or []
            cleaned: list[str] = []
            seen: set[str] = set()
            for item in vals:
                s = str(item).strip()
                if not s:
                    continue
                if key == "domain_suffix" or key == "proxy_override_domains":
                    if s.startswith("*."):
                        s = s[2:]
                    s = s.lower()
                if key == "ip_cidr" and "/" not in s and ":" not in s:
                    s = f"{s}/32"
                if key in ("countries", "geosites", "geoips"):
                    s = s.lower()
                if s not in seen:
                    seen.add(s)
                    cleaned.append(s)
            cur[key] = cleaned
        save_json(SPLIT_TUN_FILE, cur)
        return cur

    def get_state(self) -> dict[str, Any]:
        return load_json(
            STATE_FILE,
            {
                "selected_node_id": None,
                "active_engine": None,
                "connected": False,
                "last_probe": {},
                "history": [],
            },
        )

    def save_state(self, state: dict[str, Any]) -> None:
        save_json(STATE_FILE, state)
