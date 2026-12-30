from __future__ import annotations

import copy
import secrets
from pathlib import Path
from typing import Any

CORE_FILES = {
    "sing_box_path": "sing-box.exe",
    "xray_path": "xray.exe",
    "wintun_path": "wintun.dll",
    "geoip_dat_path": "geoip.dat",
    "geosite_dat_path": "geosite.dat",
}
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


def build_defaults(deps_dir: Path, overrides: dict) -> dict[str, Any]:
    return {
        **{key: str(deps_dir / name) for key, name in CORE_FILES.items()},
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
        "services": copy.deepcopy(DEFAULT_SERVICES),
        "srs_base_url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set",
        "geoip_srs_base_url": "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set",
        **overrides,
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
