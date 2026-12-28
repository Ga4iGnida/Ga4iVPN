from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import ipaddress
import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
DEV_MODE = (ROOT_DIR / ".git").exists() and os.environ.get("GA4I_DEV") == "1"
DAEMON_PORT, PROBE_PORT = (18777, 18778) if DEV_MODE else (17777, 17778)
DEV_SETTINGS = dict(local_socks_port=11808, local_mixed_port=11809,
                    clash_api_listen="127.0.0.1:19091", tun_interface="ga4i-dev",
                    kill_switch=False, auto_connect=False)


def _resolve_data_dir() -> Path:
    if DEV_MODE:
        return ROOT_DIR / "data-dev"
    override = os.environ.get("GA4I_DATA_DIR", "").strip()
    if override:
        p = Path(override)
        if p.is_absolute() and not p.is_symlink() and not (hasattr(p, "is_junction") and p.is_junction()):
            return p
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles")
        local = os.environ.get("LOCALAPPDATA")
        if pf and local:
            try:
                if ROOT_DIR.resolve().is_relative_to(Path(pf).resolve()):
                    return Path(local) / "Ga4iVPN" / "data"
            except OSError:
                pass
    return ROOT_DIR / "data"


DATA_DIR = _resolve_data_dir()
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
    "geoip.dat": "0e5380f9386523be10408024796895cf020c723f5983beb16776ea6db697ed6a",
    "geosite.dat": "4abb2103fb786456108124e82271ea99ca6f9dd109937f33e7181da614f295ba",
}


def _verify_one_binary(name: str, digest: str) -> None:
    path = DEPS_DIR / name
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()) or not path.is_file():
        raise RuntimeError(f"Файл не найден или является ссылкой: {path}")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise RuntimeError(f"Контрольная сумма {name} не совпадает. Распакуйте официальный архив заново.")


def verify_binaries() -> None:
    if DEPS_DIR.is_symlink() or (hasattr(DEPS_DIR, "is_junction") and DEPS_DIR.is_junction()):
        raise RuntimeError(f"Каталог зависимостей является ссылкой: {DEPS_DIR}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_verify_one_binary, name, digest) for name, digest in BINARIES.items()]
        for fut in futs:
            fut.result()


DEFAULT_SERVICES: list[dict[str, str]] = [
    {"id": "gpt", "name": "GPT", "check_url": "https://chatgpt.com/"},
    {"id": "gemini", "name": "Gemini", "check_url": "https://gemini.google.com/"},
    {"id": "deepseek", "name": "DeepSeek", "check_url": "https://chat.deepseek.com/"},
    {"id": "youtube", "name": "YouTube", "check_url": "https://www.youtube.com/generate_204"},
    {"id": "steam", "name": "Steam", "check_url": "https://store.steampowered.com/"},
]

COUNTRY_PRESETS = [
    {"code": "ru", "label": "RU (Россия)", "geoip": "geoip-ru", "geosite": "geosite-category-ru"},
    {"code": "ua", "label": "UA (Украина)", "geoip": "geoip-ua", "geosite": ""},
    {"code": "by", "label": "BY (Беларусь)", "geoip": "geoip-by", "geosite": ""},
    {"code": "kz", "label": "KZ (Казахстан)", "geoip": "geoip-kz", "geosite": ""},
    {"code": "cn", "label": "CN (Китай)", "geoip": "geoip-cn", "geosite": "geosite-cn"},
]


POE_PROCESSES = (
    "PathOfExile.exe", "PathOfExile_x64.exe", "PathOfExileSteam.exe",
    "PathOfExile_x64Steam.exe", "PathOfExile2.exe", "PathOfExile2Steam.exe",
    "PathOfExile2_x64.exe", "PathOfExile2_x64Steam.exe",
)


def default_settings() -> dict[str, Any]:
    return {
        **{key: str(DEPS_DIR / name) for key, name in CORE_FILES.items()},
        "tun_interface": "ga4ivpn-tun",
        "tun_address": ["172.19.0.1/30", "fdfe:dcba:9876::1/126"],
        "tun_mtu": 1500,
        "ipv6_mode": "auto",
        "clash_api_listen": "127.0.0.1:9091",
        "clash_api_secret": secrets.token_hex(16),
        "local_socks_port": 10808,
        "local_mixed_port": 10809,
        "auto_switch": {
            "enabled": False,
            "mode": "fastest",
            "perf_check": True,
            "min_speed_mbps": 0.5,
            "max_jitter_ms": 250,
            "interval_sec": 45,
            "compare_interval_sec": 300,
            "user_paused": False,
            "game_mode": False,
            "game_processes": list(POE_PROCESSES),
            "max_avg_ping_ms": 450,
            "fail_threshold": 2,
            "cooldown_sec": 150,
            "require_services": ["gpt", "gemini"],
            "allow_cross_engine": True,
        },
        "ping_timeout_sec": 5.0,
        "auto_recovery": True,
        "kill_switch": False,
        "auto_connect": False,
        "sub_refresh_hours": 0,
        "dpi": {
            "enabled": False,
            "packets": "tlshello",
            "length": "100-200",
            "interval": "10-20",
        },
        "routing_profile": "ru_direct",
        "ru_relay": {
            "relay_node_id": None,
            "split_mode": "full_tunnel",
            "chain_mtu": 1400,
        },
        "services": DEFAULT_SERVICES,
        "srs_base_url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set",
        "geoip_srs_base_url": "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set",
        **(DEV_SETTINGS if DEV_MODE else {}),
    }


SPLIT_PRESETS = [
  {
    "id": "steam",
    "label": "Steam / Игры (обход)",
    "kind": "direct",
    "domains": ["steampowered.com", "steamcommunity.com", "steamstatic.com", "steamcontent.com", "steamusercontent.com", "steamgames.com", "steam-chat.com", "steamserver.net", "valvesoftware.com"],
    "procs": ["steam.exe", "steamwebhelper.exe", "steamservice.exe", "gameoverlayui.exe", "dota2.exe", "PathOfExile.exe", "PathOfExile_x64.exe", "PathOfExileSteam.exe", "PathOfExile_x64Steam.exe", "PathOfExile2.exe"],
  },
  {
    "id": "yandex",
    "label": "Яндекс (обход)",
    "kind": "direct",
    "domains": ["yandex.net", "yastatic.net", "yandex.com", "ya.ru", "yandex.ru"],
    "procs": [],
  },
  {
    "id": "banks",
    "label": "Банки РФ (обход)",
    "kind": "direct",
    "domains": ["sberbank.ru", "sber.ru", "tbank.ru", "tinkoff.ru", "vtb.ru", "alfabank.ru", "gosuslugi.ru", "nalog.gov.ru", "nspk.ru"],
    "procs": [],
  },
  {
    "id": "telegram",
    "label": "Telegram (VPN)",
    "kind": "proxy",
    "domains": ["t.me", "telegram.org", "telegram.me", "tdesktop.com", "telegra.ph", "web.telegram.org"],
    "procs": ["Telegram.exe"],
  },
  {
    "id": "discord",
    "label": "Discord (VPN)",
    "kind": "proxy",
    "domains": ["discord.com", "discord.gg", "discordapp.com", "discordapp.net", "discord.media", "discord.app"],
    "procs": ["Discord.exe"],
  },
]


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
        "presets": [],
        "route_overrides": [],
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
_JSON_CACHE: dict[Path, tuple[int, int, int, Any]] = {}


def load_json(path: Path, default: Any) -> Any:
    with _STORE_LOCK:
        ensure_dirs()
        if not path.exists():
            _JSON_CACHE.pop(path, None)
            save_json(path, default)
            return copy.deepcopy(default)
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size, st.st_ino)
            cached = _JSON_CACHE.get(path)
            if cached is not None and cached[:3] == sig:
                return copy.deepcopy(cached[3])
            parsed = json.loads(path.read_text(encoding="utf-8-sig"))
            _JSON_CACHE[path] = (*sig, copy.deepcopy(parsed))
            return parsed
        except Exception as exc:
            _JSON_CACHE.pop(path, None)
            backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
            try:
                os.replace(path, backup)
            except OSError:
                backup = path
            try:
                log_path = LOGS_DIR / "ga4ivpn.log"
                with log_path.open("a", encoding="utf-8") as lf:
                    lf.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Corrupt JSON {path.name} ({exc}); backed up to {backup.name}\n")
            except OSError:
                pass
            return copy.deepcopy(default)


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
            for attempt in range(3):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05)
            try:
                st = path.stat()
                _JSON_CACHE[path] = (st.st_mtime_ns, st.st_size, st.st_ino, copy.deepcopy(data))
            except OSError:
                _JSON_CACHE.pop(path, None)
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
    from .parsers import is_safe_remote_url
    s = str(value).strip()
    parsed = urlparse(s)
    if parsed.scheme != "https" or not parsed.netloc or not is_safe_remote_url(s, resolve_dns=True):
        raise ValueError(f"{label} должен быть безопасным HTTPS URL")
    return s


_DOMAIN_RE = re.compile(r"^[a-z0-9._-]+$", re.I)
_RANGE_RE = re.compile(r"^(\d+)(?:-(\d+))?$")


def _validate_range(value: Any, lo: int, hi: int, label: str) -> str:
    s = str(value).strip()
    m = _RANGE_RE.match(s)
    if not m:
        raise ValueError(f"Неверный диапазон для {label}")
    a = int(m.group(1))
    b = int(m.group(2)) if m.group(2) is not None else a
    if not (lo <= a <= b <= hi):
        raise ValueError(f"{label}: допустимо {lo}..{hi}")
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
                if ak in ("enabled", "perf_check", "allow_cross_engine", "user_paused", "game_mode"):
                    if not isinstance(av, bool):
                        raise ValueError(f"auto_switch.{ak} должен быть bool")
                    nxt[ak] = av
                elif ak == "mode":
                    if av not in ("fastest", "services", "rotate", "manual"):
                        raise ValueError("Неверный режим балансера")
                    nxt[ak] = av
                elif ak == "game_processes":
                    if not isinstance(av, list) or len(av) > 128:
                        raise ValueError("Укажите до 128 имён игровых процессов")
                    games = {}
                    for name in av:
                        if not isinstance(name, str) or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]{1,251}\.exe', name.strip(), re.I):
                            raise ValueError("Для игры укажите имя файла .exe без пути")
                        games.setdefault(name.strip().casefold(), name.strip())
                    nxt[ak] = list(games.values())
                elif ak == "compare_interval_sec":
                    nxt[ak] = _clamp_int(av, 60, 3600, ak)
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
                else:
                    raise ValueError(f"Неизвестный ключ auto_switch.{ak}")
            if nxt.get("game_mode") and not nxt.get("game_processes"):
                raise ValueError("Добавьте хотя бы один процесс для игрового режима")
            if nxt["mode"] == "manual":
                nxt["enabled"] = False
            elif "enabled" in v and "user_paused" not in v:
                nxt["user_paused"] = not nxt["enabled"]
            if nxt.get("user_paused"):
                nxt["enabled"] = False
            cur["auto_switch"] = nxt
        elif k == "clash_api_listen":
            cur[k] = _validate_loopback_listen(v, k)
        elif k in ("local_socks_port", "local_mixed_port"):
            cur[k] = _clamp_int(v, 1024, 65535, k)
        elif k == "tun_mtu":
            cur[k] = _clamp_int(v, 1280, 9000, k)
        elif k == "ping_timeout_sec":
            cur[k] = _clamp_float(v, 1.0, 30.0, k)
        elif k in ("auto_recovery", "auto_connect", "kill_switch"):
            if not isinstance(v, bool):
                raise ValueError(f"{k} должен быть bool")
            cur[k] = v
        elif k == "sub_refresh_hours":
            cur[k] = _clamp_int(v, 0, 168, "sub_refresh_hours")
        elif k == "dpi":
            if not isinstance(v, dict):
                raise ValueError("dpi должен быть объектом")
            nxt_dpi = dict(cur.get("dpi") or default_settings()["dpi"])
            for dk, dv in v.items():
                if dk == "enabled":
                    if not isinstance(dv, bool):
                        raise ValueError("dpi.enabled должен быть bool")
                    nxt_dpi[dk] = dv
                elif dk == "packets":
                    ps = str(dv).strip().lower()
                    if ps != "tlshello":
                        ps = _validate_range(ps, 1, 10, "dpi.packets")
                    nxt_dpi[dk] = ps
                elif dk == "length":
                    nxt_dpi[dk] = _validate_range(dv, 1, 1500, "dpi.length")
                elif dk == "interval":
                    nxt_dpi[dk] = _validate_range(dv, 0, 500, "dpi.interval")
                else:
                    raise ValueError(f"Неизвестный ключ dpi.{dk}")
            cur["dpi"] = nxt_dpi
        elif k == "routing_profile":
            if v not in ("ru_direct", "ru_exit", "ru_relay"):
                raise ValueError("routing_profile должен быть ru_direct, ru_exit или ru_relay")
            cur[k] = v
        elif k == "ru_relay":
            if not isinstance(v, dict):
                raise ValueError("ru_relay должен быть объектом")
            nxt_rr = dict(cur.get("ru_relay") or default_settings()["ru_relay"])
            for rk, rv in v.items():
                if rk == "exit_node_id":  # ignored in 2.6.0, Exit is the selected node
                    continue
                if rk == "relay_node_id":
                    if rv is None or rv == "":
                        nxt_rr[rk] = None
                    elif isinstance(rv, str):
                        nxt_rr[rk] = rv.strip()[:128]
                    else:
                        raise ValueError(f"ru_relay.{rk} должен быть строкой или null")
                elif rk == "split_mode":
                    if rv not in ("full_tunnel", "ru_direct_relay", "custom_split"):
                        raise ValueError("ru_relay.split_mode должен быть full_tunnel, ru_direct_relay или custom_split")
                    nxt_rr[rk] = rv
                elif rk == "chain_mtu":
                    nxt_rr[rk] = _clamp_int(rv, 1280, 9000, "ru_relay.chain_mtu")
                else:
                    raise ValueError(f"Неизвестный ключ ru_relay.{rk}")
            cur["ru_relay"] = nxt_rr
        elif k in ("srs_base_url", "geoip_srs_base_url"):
            cur[k] = _validate_https_url(v, k)
        elif k == "tun_interface":
            s = str(v).strip()
            if not s or len(s) > 32:
                raise ValueError("Неверное имя tun_interface")
            cur[k] = s
        elif k == "ipv6_mode":
            if v not in ("auto", "off", "on"):
                raise ValueError("ipv6_mode должен быть auto, off или on")
            cur[k] = v
        elif k == "clash_api_secret":
            s = str(v).strip()
            if len(s) < 8:
                raise ValueError("clash_api_secret слишком короткий")
            cur[k] = s
    socks_port = int(cur.get("local_socks_port", 10808))
    mixed_port = int(cur.get("local_mixed_port", 10809))
    clash_port = int(str(cur.get("clash_api_listen", "127.0.0.1:9091")).rpartition(":")[2])
    if DEV_MODE and any(cur.get(key) != value for key, value in DEV_SETTINGS.items()):
        raise ValueError("DEV: системный TUN, Kill Switch и изменение локальных портов недоступны")
    reserved = {17777, 17778, 18777, 18778}
    if socks_port == mixed_port or socks_port in reserved or mixed_port in reserved or clash_port in reserved or clash_port in (socks_port, mixed_port):
        raise ValueError("Конфликт портов (local_socks_port, local_mixed_port, clash_api_listen, API)")
    return cur


class Store:
    def __init__(self) -> None:
        ensure_dirs()
        self.lock = _STORE_LOCK

    def get_prefs(self) -> dict[str, Any]:
        prefs = load_json(
            DATA_DIR / "arcade.json",
            {"fighter": 0, "linked": True, "sound": True, "compact": False, "volume": 100, "intro_seen": False},
        )
        if type(prefs.get("compact")) is not bool:
            prefs["compact"] = False
        if type(prefs.get("intro_seen")) is not bool:
            prefs["intro_seen"] = False
        vol = prefs.get("volume", 100)
        prefs["volume"] = vol if type(vol) is int and 0 <= vol <= 100 else 100
        return prefs

    def save_prefs(self, prefs: dict[str, Any]) -> None:
        fighter = prefs.get("fighter")
        compact = prefs.get("compact", False)
        volume = prefs.get("volume", 100)
        intro_seen = prefs.get("intro_seen", False)
        if (
            type(fighter) is not int or fighter not in range(4)
            or type(compact) is not bool or type(intro_seen) is not bool
            or type(volume) is not int or not (0 <= volume <= 100)
            or any(type(prefs.get(key)) is not bool for key in ("linked", "sound"))
        ):
            raise ValueError("Неверные настройки бойца")
        save_json(
            DATA_DIR / "arcade.json",
            {
                "fighter": fighter,
                "sound": prefs["sound"],
                "linked": prefs["linked"],
                "compact": compact,
                "volume": volume,
                "intro_seen": intro_seen,
            },
        )

    def get_settings(self) -> dict[str, Any]:
        base = default_settings()
        cur = load_json(SETTINGS_FILE, base)
        merged = {**base, **{k: v for k, v in cur.items() if k not in CORE_FILES}}
        if isinstance(cur.get("auto_switch"), dict):
            merged["auto_switch"] = {**base["auto_switch"], **cur["auto_switch"]}
        if isinstance(cur.get("dpi"), dict):
            merged["dpi"] = {**base["dpi"], **cur["dpi"]}
        if isinstance(cur.get("ru_relay"), dict):
            merged["ru_relay"] = {**base["ru_relay"], **cur["ru_relay"]}
            merged["ru_relay"].pop("exit_node_id", None)
        if DEV_MODE:
            merged.update(DEV_SETTINGS)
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
        if not isinstance(data, dict):
            raise ValueError("Split-TUN должен быть JSON-объектом")
        cur = {**default_split_tun(), **data}
        if not isinstance(cur.get("enabled"), bool):
            raise ValueError("enabled должен быть bool")
        mode = str(cur.get("mode") or "").lower()
        if mode not in ("blacklist", "whitelist"):
            raise ValueError("mode должен быть blacklist или whitelist")
        cur["mode"] = mode
        presets = cur["presets"]
        known = {p["id"] for p in SPLIT_PRESETS}
        if not isinstance(presets, list) or not all(isinstance(i, str) and i in known for i in presets):
            raise ValueError("Неизвестный пресет Split-TUN")
        cur["presets"] = list(dict.fromkeys(presets))
        overrides = cur["route_overrides"]
        if not isinstance(overrides, list):
            raise ValueError("Ожидается список быстрых правил")
        normalized = {}
        for rule in overrides:
            if not isinstance(rule, dict) or rule.get("target") not in ("proxy", "direct"):
                raise ValueError("Некорректное направление правила")
            kind, value = rule.get("kind"), rule.get("value")
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Пустое правило")
            value = value.strip()
            if kind == "ip" and "%" not in value:
                value = str(ipaddress.ip_address(value))
            elif kind == "domain" and _DOMAIN_RE.fullmatch(value) and value.strip("."):
                value = value.lower().rstrip(".")
            elif kind != "process" or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.exe', value, re.I):
                raise ValueError("Некорректное быстрое правило")
            normalized[kind, value.lower()] = dict(kind=kind, value=value, target=rule["target"])
        cur["route_overrides"] = list(normalized.values())
        # Validate and normalize lists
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
            vals = cur.get(key)
            if vals is None:
                vals = []
            if not isinstance(vals, list) or not all(isinstance(item, str) for item in vals):
                raise ValueError(f"{key} должен быть списком строк")
            cleaned: list[str] = []
            seen: set[str] = set()
            for item in vals:
                s = item.strip()
                if not s:
                    continue
                if key in ("domain_suffix", "proxy_override_domains"):
                    if s.startswith("*."):
                        s = s[2:]
                    s = s.lower()
                    if not _DOMAIN_RE.match(s):
                        raise ValueError(f"Некорректный домен: {s}")
                elif key == "ip_cidr":
                    if "/" not in s:
                        s = f"{s}/128" if ":" in s else f"{s}/32"
                    try:
                        s = str(ipaddress.ip_network(s, strict=False))
                    except ValueError as exc:
                        raise ValueError(f"Некорректный IP/CIDR: {s}") from exc
                elif key == "process_path_regex":
                    try:
                        re.compile(s)
                    except re.error as exc:
                        raise ValueError(f"Некорректный regex ({s}): {exc}") from exc
                elif key in ("countries", "geosites", "geoips"):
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
            },
        )

    def save_state(self, state: dict[str, Any]) -> None:
        save_json(STATE_FILE, state)
