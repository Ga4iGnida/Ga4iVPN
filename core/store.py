from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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


def rotate_log(path: Path, max_bytes: int = 1_000_000, backups: int = 2) -> None:
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        for i in range(backups, 0, -1):
            src = path if i == 1 else path.with_name(f"{path.name}.{i - 1}")
            dst = path.with_name(f"{path.name}.{i}")
            if src.exists():
                os.replace(src, dst)
    except OSError:
        return


_STORE_LOCK = threading.RLock()


def load_json(path: Path, default: Any) -> Any:
    with _STORE_LOCK:
        ensure_dirs()
        if not path.exists():
            save_json(path, default)
            return json.loads(json.dumps(default))
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            try:
                backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
                os.replace(path, backup)
            except OSError:
                pass
            return json.loads(json.dumps(default))


def save_json(path: Path, data: Any) -> None:
    with _STORE_LOCK:
        ensure_dirs()
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


def _validate_loopback_listen(value: Any, label: str) -> str:
    s = str(value).strip()
    if ":" not in s:
        raise ValueError(f"Неверный адрес {label}")
    host, _, port_s = s.rpartition(":")
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError(f"{label} должен слушать только на 127.0.0.1")
    port = int(port_s)
    if not (1024 <= port <= 65535):
        raise ValueError(f"Порт {label} должен быть в диапазоне 1024..65535")
    return f"{host}:{port}"


def _clamp_int(value: Any, lo: int, hi: int, label: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Неверное число для {label}")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Неверное число для {label}") from exc
    if not (lo <= n <= hi):
        raise ValueError(f"{label}: допустимо {lo}..{hi}")
    return n


def _clamp_float(value: Any, lo: float, hi: float, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Неверное число для {label}")
    try:
        n = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Неверное число для {label}") from exc
    if not (lo <= n <= hi):
        raise ValueError(f"{label}: допустимо {lo}..{hi}")
    return n


def _validate_https_url(value: Any, label: str) -> str:
    s = str(value).strip()
    parsed = urlparse(s)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"{label} должен быть корректным HTTPS URL")
    return s


def _validate_settings_patch(cur: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    allowed_service_ids = {s["id"] for s in DEFAULT_SERVICES}
    for k, v in data.items():
        if k in CORE_FILES:
            continue
        if k == "auto_switch":
            if not isinstance(v, dict):
                raise ValueError("auto_switch должен быть объектом")
            nxt = dict(cur["auto_switch"])
            for ak, av in v.items():
                if ak in ("enabled", "perf_check", "allow_cross_engine"):
                    if not isinstance(av, bool):
                        raise ValueError(f"auto_switch.{ak} должен быть bool")
                    nxt[ak] = av
                elif ak == "mode":
                    if av not in ("fastest", "services", "rotate"):
                        raise ValueError("Неверный режим балансера")
                    nxt[ak] = av
                elif ak == "interval_sec":
                    nxt[ak] = _clamp_int(av, 15, 600, "interval_sec")
                elif ak == "max_avg_ping_ms":
                    nxt[ak] = _clamp_int(av, 80, 5000, "max_avg_ping_ms")
                elif ak == "max_jitter_ms":
                    nxt[ak] = _clamp_int(av, 20, 2000, "max_jitter_ms")
                elif ak == "fail_threshold":
                    nxt[ak] = _clamp_int(av, 1, 10, "fail_threshold")
                elif ak == "cooldown_sec":
                    nxt[ak] = _clamp_int(av, 0, 1800, "cooldown_sec")
                elif ak == "min_speed_mbps":
                    nxt[ak] = _clamp_float(av, 0.0, 1000.0, "min_speed_mbps")
                elif ak == "require_services":
                    if not isinstance(av, list):
                        raise ValueError("require_services должен быть списком")
                    nxt[ak] = [s for s in av if isinstance(s, str) and s in allowed_service_ids]
            cur["auto_switch"] = nxt
        elif k in ("clash_api_listen", "xray_api_listen"):
            cur[k] = _validate_loopback_listen(v, k)
        elif k in ("local_socks_port", "local_mixed_port"):
            cur[k] = _clamp_int(v, 1024, 65535, k)
        elif k == "tun_mtu":
            cur[k] = _clamp_int(v, 1280, 9000, k)
        elif k == "ping_timeout_sec":
            cur[k] = _clamp_float(v, 1.0, 30.0, k)
        elif k in ("srs_base_url", "geoip_srs_base_url"):
            cur[k] = _validate_https_url(v, k)
        elif k == "tun_interface":
            s = str(v).strip()
            if not s or len(s) > 32:
                raise ValueError("Неверное имя tun_interface")
            cur[k] = s
        elif k == "clash_api_secret":
            s = str(v).strip()
            if len(s) < 8:
                raise ValueError("clash_api_secret слишком короткий")
            cur[k] = s
    return cur


class Store:
    def __init__(self) -> None:
        ensure_dirs()
        self.lock = _STORE_LOCK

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
        with self.lock:
            cur = self.get_settings()
            cur = _validate_settings_patch(cur, data)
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
