from __future__ import annotations

from collections import deque
import copy
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import wfp, geo_rules
from .builders import effective_split_rules, relay_engine, build_singbox_config, build_xray_config, write_runtime_json
from .diagnostics import log_tail
from .netprobe import detect_physical_interface
from .platform import (
    CREATE_NEW_PROCESS_GROUP,
    CREATION_NO_WINDOW,
    assign_pid_to_job,
    has_public_ipv6,
    is_admin,
    query_unbiased_time_sec,
    running_game,
    stop_orphan,
    stop_process_cleanly,
)
from .store import DEV_MODE, DATA_DIR, LOGS_DIR, RUNTIME_DIR, Store, rotate_log

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_PROXY_ERR_RE = re.compile(
    r"(?:\bERROR\b.*(?:i/o timeout|connection reset|refused|unexpected EOF|handshake failed|context deadline|use of closed network connection)"
    r"|failed to process outbound traffic.*(?:i/o timeout|connection reset|refused|EOF|use of closed network connection))",
    re.I,
)
CORE_PID_FILE = DATA_DIR / "core.pid"
SESSION_CHANGED = {"ok": False, "conflict": True, "error": "Подключение уже изменилось. Повторите действие."}


_SENSITIVE_LOG = re.compile(
    r"[a-z][a-z0-9+.-]*://\S+|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
    r"|(?:password|token|private_key|privatekey|secret)\s*[:=]\s*\S+", re.I)


def _safe_log_text(text: str) -> str:
    return _SENSITIVE_LOG.sub("[скрыто]", text.replace("\r", " ").replace("\n", " "))


def _relay_exits(nodes, relay, required_engine=None):
    marked = any(n.get("role") == "exit" for n in nodes)
    for node in nodes:
        if node.get("role") == "relay" or (marked and node.get("role") != "exit"):
            continue
        engine = relay_engine(relay, node)
        if engine and (not required_engine or engine == required_engine):
            yield node


class Supervisor:
    """Single-TUN dual-core supervisor managing sing-box.exe and xray.exe."""

    def __init__(self, store: Store, on_event: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.store = store
        self.guard = wfp.Guard()
        self._pinned = {}
        self._guard_endpoint = None
        self.on_event = on_event
        self.proc: subprocess.Popen | None = None
        self.active_engine: str | None = None
        self.connection_source = ""
        self.active_node_id: str | None = None
        self.sb_tag_map: dict[str, str] = {}
        self.lock = threading.RLock()
        self.log_file = LOGS_DIR / "ga4ivpn.log"
        self.core_log_file = LOGS_DIR / "core.log"
        self._active_cmd: list[str] | None = None
        self._active_env: dict[str, str] | None = None
        self._active_tun_mode = True
        self._core_log_thread: threading.Thread | None = None
        self._should_be_connected = False
        self._last_phys_sig: tuple[str, str, str] = ("", "", "")
        self._net_was_offline = False
        self._last_hb_mono = time.monotonic()
        self._last_hb_unbiased = query_unbiased_time_sec()
        self._last_balance_mono = time.monotonic()
        self._last_net_check_mono = 0.0
        self._last_sub_check_mono = 0.0
        self._sub_thread: threading.Thread | None = None
        self._crash_restarts = 0
        self._last_crash_mono = 0.0
        self._connected_since_mono = 0.0
        self._connected_since_wall = 0
        self._session_id = secrets.token_hex(8)
        self._geo_sources = []
        self._geo_route = {}
        self._geo_missing = []
        self._geo_next = 0.0
        self._geo_thread = None
        self._active_profile = "ru_direct"
        self.split_pending = False
        self._active_relay_id: str | None = None
        self._active_split_mode = "full_tunnel"
        self._active_selector_tag = "Imported"
        self._relay_status = "idle"
        self._exit_status = "idle"
        self._chain_error = ""
        self.last_relay_probe: dict[str, Any] = {}

        # Background balancer / watchdog state
        self._generation = 0
        self._committing: tuple[str | None, dict[str, Any]] | None = None
        self._scan_seq = 0
        self._scan: dict[str, Any] | None = None
        self._stop_watchdog = threading.Event()
        self._balancer_wake = threading.Event()
        self._balancer_force = False
        self._balancer_connect_if_idle = False
        self._balancer_state = "idle"
        self._balancer_last_run = 0
        self._balancer_last_action = ""
        self._balancer_history: deque[dict[str, Any]] = deque(maxlen=32)
        self._game_hold = ""
        self._watchdog_thread: threading.Thread | None = None
        self._consecutive_fails = 0
        self._last_switch_ts = float("-inf")
        self._last_deep_ts = self._last_compare_ts = time.monotonic()
        self._proxy_err_ts: deque[float] = deque(maxlen=16)
        self._deep_check_due = False
        self._deep_trigger_ts = float("-inf")
        self.last_status_msg = "RESTING IN LOCKER ROOM"
        self.last_probe_map: dict[str, dict[str, Any]] = {}
        self.probe_history: dict[str, list[dict[str, Any]]] = {}
        self.probe_stats: dict[str, list[dict[str, int]]] = {}
        self.on_connected_hook: Callable[[str], None] | None = None
        self.on_sub_refresh_hook: Callable[[], None] | None = None
        self.external_probe_fn: Callable[..., dict[str, Any]] | None = None

        # The daemon is the sole writer. Keep the saved choice separate from
        # the live core, including after a fresh start with no active VPN.
        state = self.store.get_state()
        selected = state.get("selected_node_id")
        self._selected_node_id = selected if isinstance(selected, str) else None
        if isinstance(state.get("last_probe"), dict):
            for nid, sample in state["last_probe"].items():
                if not isinstance(sample, dict):
                    continue
                services = sample.get("services") or []
                if not isinstance(services, list) or not all(isinstance(s, dict) for s in services):
                    sample.pop("services", None)
                    sample.pop("service_avg_ms", None)
                stability = sample.get("stability")
                if not isinstance(stability, dict) or type(stability.get("samples", 0)) is not int:
                    sample.pop("stability", None)
                for key in ("http204_ms", "ttfb_ms", "jitter_ms", "speed_mbps", "checked_at"):
                    if sample.get(key) is not None and type(sample[key]) not in (int, float):
                        sample.pop(key)
                self.last_probe_map[nid] = sample
        if isinstance(state.get("probe_history"), dict):
            self.probe_history = {
                nid: [s for s in history[-10:] if isinstance(s, dict) and type(s.get("ok")) is bool]
                for nid, history in state["probe_history"].items() if isinstance(history, list)}
        if isinstance(state.get("probe_stats"), dict):
            self.probe_stats = {nid: buckets[-168:] for nid, buckets in state["probe_stats"].items()
                                if isinstance(buckets, list)}

    def _cleanup_orphan_core(self) -> None:
        """Only the process that owns the exclusive daemon socket may reap a core."""
        if not CORE_PID_FILE.exists():
            return
        try:
            old_pid = int(CORE_PID_FILE.read_text(encoding="utf-8").strip())
            stop_orphan(old_pid)
        except Exception:
            pass
        try:
            CORE_PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        msg = _safe_log_text(msg)
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            rotate_log(self.log_file, max_bytes=1_000_000, backups=2)
            with self.log_file.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        if self.on_event:
            try:
                self.on_event({"type": "log", "message": line})
            except Exception:
                pass

    def _emit_status(self) -> None:
        if self.on_event:
            try:
                self.on_event({"type": "status", "data": self.get_status()})
            except Exception:
                pass

    def get_log_tail(self, lines: int = 80) -> list[str]:
        return log_tail(self.log_file, lines)

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def session_changed(self, expected: dict[str, Any] | None) -> bool:
        """Check the UI snapshot while holding the start lock. Legacy clients omit it."""
        if expected is None:
            return False
        running = self.is_running()
        if not isinstance(expected, dict) or expected.get("connected") is not running:
            return True
        if "session_id" in expected and expected["session_id"] != self._session_id:
            return True
        return running and (expected.get("node_id") != self.active_node_id or
                            expected.get("connected_since") != self._connected_since_wall)

    def _begin_session(self, phys: dict[str, Any]) -> None:
        """A newly started or rolled-back core has its own recovery clock."""
        self._session_id = secrets.token_hex(8)
        self._should_be_connected = True
        self._net_was_offline = False
        self._last_phys_sig = (phys.get("alias", ""), phys.get("ip", ""), phys.get("gateway", ""))
        self._connected_since_mono = time.monotonic()
        self._connected_since_wall = int(time.time())
        self._last_switch_ts = self._last_deep_ts = self._last_compare_ts = self._connected_since_mono

    def _balancer_schedule(self, auto, running):
        """Remaining seconds on the watchdog's monotonic clock, independent of wall time."""
        schedule = {"check_in_sec": None, "compare_in_sec": None}
        if not running or not auto.get("enabled") or auto.get("mode") == "manual":
            return schedule
        if self._balancer_state in ("checking", "switching"):
            return schedule
        now = time.monotonic()
        interval = self._check_interval(auto)
        check = 0 if self._deep_check_due or self._balancer_force else self._last_balance_mono + interval - now
        comparison = self._comparison_wake(auto, now)
        if comparison is not None:
            # During a game the same deadline still triggers a light connection check.
            check = min(check, comparison)
            if not self._game_hold:
                schedule["compare_in_sec"] = max(0, comparison)
        schedule["check_in_sec"] = max(0, check)
        return schedule

    def poll_status(self):
        # A cold start holds self.lock while waiting for the core. UI polls can
        # still show the chosen node until the start succeeds or fails.
        commit = self._committing
        return commit[1] if commit else self.get_status()

    def probe_for_route(self, node_id, profile, relay_id):
        sample = self.last_probe_map.get(node_id, {})
        if profile == "ru_relay":
            return sample if relay_id and sample.get("via_relay_id") == relay_id else {}
        return {} if sample.get("via_relay_id") else sample

    def _offline_choice(self, nodes, settings):
        """One choice for the disconnected display, tray and unattended startup."""
        if not nodes:
            return None, ""
        if settings.get("routing_profile") == "ru_relay":
            rid = (settings.get("ru_relay") or {}).get("relay_node_id")
            relay = next((n for n in nodes if n["id"] == rid), None)
            if not relay:
                return None, "Выберите промежуточный сервер RU Relay"
            nodes = list(_relay_exits(nodes, relay))
            if not nodes:
                return None, "Нет совместимого Exit. Проверьте роли серверов и поддержку общего ядра"
        selected = self.active_node_id or self._selected_node_id
        return next((n for n in nodes if n["id"] == selected), nodes[0]), ""

    def get_status(self) -> dict[str, Any]:
        with self.lock:
            running = self.is_running()
            nodes = self.store.get_nodes()
            settings = self.store.get_settings()
            issue = ""
            if running:
                node = next((n for n in nodes if n["id"] == self.active_node_id), None)
            else:
                node, issue = self._offline_choice(nodes, settings)
            node_id = node.get("id") if node else (self.active_node_id if running else None)
            node_name = self._node_label(node, nodes) if node else ("Удалённый сервер" if running else "Нет нод")
            if issue:
                node_name = "Выберите Exit"
            auto = settings.get("auto_switch") or {}
            profile = self._active_profile if running else (settings.get("routing_profile") or "ru_direct")
            rr = settings.get("ru_relay") or {}
            relay_id = self._active_relay_id if running else rr.get("relay_node_id")
            active_probe = dict(self.probe_for_route(node_id, profile, relay_id)) if node_id else {}
            relay_node = next((n for n in nodes if n["id"] == relay_id), None) if relay_id else None
            split_mode = self._active_split_mode if running else (rr.get("split_mode") or "full_tunnel")
            return {
                "connected": running,
                "connection_source": self.connection_source if running else "",
                "dev_mode": DEV_MODE,
                "geo_status": geo_rules.status(
                    (self._geo_sources if running else []) + self._geo_missing,
                    self._geo_route if running else {},
                ),
                "kill_switch": settings.get("kill_switch") is True,
                "kill_switch_active": self.guard.active,
                "connected_since": self._connected_since_wall if running else 0,
                "session_id": self._session_id,
                "engine": self.active_engine if running else (node.get("engine") if node else None),
                "node_id": node_id,
                "node_name": node_name,
                "node_group": (node.get("group") or "Imported") if node else "",
                "node_protocol": (node.get("protocol") or "") if node else "",
                "routing_profile": profile,
                "split_pending": running and self.split_pending,
                "split_mode": split_mode,
                "relay_node_id": relay_id if profile == "ru_relay" else None,
                "relay_node_name": (relay_node.get("name") or relay_id) if (profile == "ru_relay" and relay_node) else "",
                "relay_status": self._relay_status if profile == "ru_relay" else "idle",
                "exit_status": self._exit_status if profile == "ru_relay" else "idle",
                "chain_error": (self._chain_error or issue) if profile == "ru_relay" else "",
                "relay_probe": dict(self.last_relay_probe) if profile == "ru_relay" else {},
                "status_msg": self.last_status_msg,
                "is_admin": is_admin(),
                "active_probe": active_probe,
                "balancer": {
                    "enabled": bool(auto.get("enabled", False)),
                    "mode": auto.get("mode", "fastest"),
                    "perf_check": bool(auto.get("perf_check", True)),
                    "state": self._balancer_state,
                    "search": ({k: self._scan[k] for k in ("id", "stage", "source", "mode", "total", "count")}
                               if self._scan else None),
                    "game_hold": self._game_hold,
                    "game_mode": bool(auto.get("game_mode")),
                    "compare_after_game": bool(self._game_hold and self._comparison_due(auto)),
                    **self._balancer_schedule(auto, running),
                    "last_run": self._balancer_last_run,
                    "last_action": self._balancer_last_action,
                    "history": list(self._balancer_history),
                },
            }

    def validate_config(self, engine: str, cfg_path: Path) -> tuple[bool, str]:
        settings = self.store.get_settings()
        env = os.environ.copy()
        if engine == "xray":
            env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
            cmd = [settings["xray_path"], "run", "-test", "-c", str(cfg_path)]
        else:
            cmd = [settings["sing_box_path"], "check", "-c", str(cfg_path)]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=15, env=env, creationflags=CREATION_NO_WINDOW)
            if p.returncode == 0:
                return True, "OK"
            return False, (p.stderr or p.stdout).strip()[-600:]
        except Exception as exc:
            return False, str(exc)

    def _clash_switch(self, tag: str, selector: str | None = None) -> bool:
        from .rpc import get_session
        settings = self.store.get_settings()
        listen = settings.get("clash_api_listen", "127.0.0.1:9091")
        secret = settings.get("clash_api_secret", "")
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        sel = selector or self._active_selector_tag or "Imported"
        try:
            with get_session().put(
                f"http://{listen}/proxies/{sel}",
                json={"name": tag},
                headers=headers,
                timeout=3,
            ) as r:
                return r.status_code in (200, 204)
        except Exception as exc:
            self._log(f"Clash API switch error: {exc}")
            return False

    def get_connections(self) -> dict[str, Any]:
        from .rpc import get_session
        with self.lock:
            running = self.is_running()
            engine = self.active_engine
            settings = self.store.get_settings()
        if not running:
            return {"ok": True, "available": False, "reason": "VPN отключён", "connections": []}
        if engine != "sing-box":
            return {"ok": True, "available": False, "reason": "Живые соединения доступны при активном sing-box", "connections": []}
        listen = settings.get("clash_api_listen", "127.0.0.1:9091")
        secret = settings.get("clash_api_secret", "")
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        try:
            with get_session().get(f"http://{listen}/connections", headers=headers, timeout=2.5) as r:
                if r.status_code != 200:
                    return {"ok": False, "available": False, "reason": f"Clash API HTTP {r.status_code}", "connections": []}
                data = r.json()
        except Exception as exc:
            return {"ok": False, "available": False, "reason": f"Clash API недоступен: {exc}", "connections": []}
        raw_conns = data.get("connections") or []
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for c in raw_conns:
            if not isinstance(c, dict):
                continue
            meta = c.get("metadata") or {}
            proc_path = str(meta.get("processPath") or "")
            proc_name = Path(proc_path).name if proc_path else str(meta.get("process") or "")
            host = str(meta.get("host") or "").strip().lower()
            ip = str(meta.get("destinationIP") or "").strip()
            target = host or ip
            if not target:
                continue
            chains = [str(x) for x in (c.get("chains") or [])]
            chains_low = {x.lower() for x in chains}
            outbound = "direct" if "direct" in chains_low else ("block" if "block" in chains_low else "proxy")
            raw_rule = str(c.get("rule") or "")
            rule = re.sub(r"=\[[^\]]*\]", "", raw_rule).split("=>", 1)[0].strip()[:40]
            key = (proc_name.lower(), target, outbound)
            ul = int(c.get("upload") or 0)
            dl = int(c.get("download") or 0)
            if key in groups:
                g = groups[key]
                g["upload"] += ul
                g["download"] += dl
                g["count"] += 1
            else:
                groups[key] = {
                    "process": proc_name,
                    "process_path": proc_path,
                    "host": host,
                    "ip": ip,
                    "port": str(meta.get("destinationPort") or ""),
                    "network": str(meta.get("network") or "").lower(),
                    "outbound": outbound,
                    "chain": chains[0] if chains else outbound,
                    "rule": rule,
                    "matched_by": "process" if raw_rule.startswith("process_") else "",
                    "upload": ul,
                    "download": dl,
                    "count": 1,
                }
        items = sorted(groups.values(), key=lambda x: (-(x["upload"] + x["download"]), -x["count"], x["host"] or x["ip"]))[:200]
        return {
            "ok": True,
            "available": True,
            "count": len(raw_conns),
            "upload_total": int(data.get("uploadTotal") or 0),
            "download_total": int(data.get("downloadTotal") or 0),
            "memory": int(data.get("memory") or 0),
            "connections": items,
        }

    def start(self, node_id: str | None = None, *, tun_mode: bool = True, force_cold: bool = False, source: str = "api") -> dict[str, Any]:
        # Covers UI, hot-switch fallback, profile reload and watchdog restarts.
        if DEV_MODE:
            tun_mode = False
        with self.lock:
            if self._scan:
                self._cancel_scan("Прямое подключение · " + source)
            self._log(f"Connect · source={source}")
            nodes = self.store.get_nodes()
            if not nodes:
                return {"ok": False, "error": "Нет ни одной ноды. Сначала импортируй ссылку."}

            if self._stop_watchdog.is_set():
                return {"ok": False, "error": "Демон завершает работу"}
            settings = self.store.get_settings()
            if node_id:
                node = next((n for n in nodes if n["id"] == node_id), None)
                if not node:
                    return {"ok": False, "error": "Сервер больше не доступен"}
            else:
                node, issue = self._offline_choice(nodes, settings)
                if not node:
                    return {"ok": False, "error": issue}
                node_id = node["id"]

            routing_profile = settings.get("routing_profile") or "ru_direct"
            rr = settings.get("ru_relay") or {}
            protected = self.guard.active or settings.get("kill_switch") is True
            if protected and not tun_mode:
                return {"ok": False, "error": "Kill Switch требует TUN"}
            split_mode = "full_tunnel" if protected else rr.get("split_mode") or "full_tunnel"
            relay_id: str | None = None
            relay_node: dict[str, Any] | None = None

            if routing_profile == "ru_relay":
                relay_id = rr.get("relay_node_id") or None
                if not relay_id:
                    self._chain_error = "Не выбран российский Relay-сервер"
                    self._relay_status = "error"
                    self._exit_status = "idle"
                    self._emit_status()
                    return {"ok": False, "error": "В режиме RU Relay сначала выберите российский Relay-сервер (без прямого отката)."}
                relay_node = next((n for n in nodes if n["id"] == relay_id), None)
                if not relay_node:
                    self._chain_error = "Выбранный RU Relay не найден"
                    self._relay_status = "error"
                    self._emit_status()
                    return {"ok": False, "error": "Выбранный RU Relay больше не доступен. Подключение остановлено (fail-closed)."}
                if relay_id == node["id"]:
                    self._chain_error = "Relay и Exit не могут совпадать"
                    self._relay_status = "error"
                    self._exit_status = "error"
                    self._emit_status()
                    return {"ok": False, "error": "RU Relay и зарубежный Exit не могут быть одним и тем же сервером."}
                engine = relay_engine(relay_node, node)
                if not engine:
                    self._chain_error = "Несовместимые ядра Relay и Exit"
                    self._relay_status = "idle"
                    self._exit_status = "error"
                    self._emit_status()
                    return {"ok": False, "error": "Выбранные RU Relay и Exit не имеют общего поддерживаемого ядра (оба должны поддерживать sing-box или оба — Xray)."}
            else:
                # Pick engine honestly
                engine = node.get("engine") or "sing-box"
                if engine == "xray" and not node.get("outbound_xr"):
                    engine = "sing-box"
                if engine == "sing-box" and not node.get("supports_singbox", True):
                    engine = "xray"

            selector_tag = "ChainExit" if routing_profile == "ru_relay" else "Imported"

            # Fast path: already running sing-box with identical routing profile/relay and switching Exit!
            if (
                not force_cold
                and not self.split_pending
                and (not protected or (self.guard.active and relay_id))
                and self.is_running()
                and self.active_engine == "sing-box"
                and engine == "sing-box"
                and self._active_tun_mode == tun_mode
                and self._active_profile == routing_profile
                and self._active_relay_id == relay_id
                and self._active_split_mode == split_mode
                and node["id"] in self.sb_tag_map
            ):
                tag = self.sb_tag_map[node["id"]]
                if self._clash_switch(tag, selector_tag):
                    self._session_id = secrets.token_hex(8)
                    self.active_node_id = node["id"]
                    self.connection_source = source
                    self._chain_error = ""
                    if relay_id:
                        self._exit_status = "checking"
                    self._cancel_scan()
                    self._last_switch_ts = self._last_deep_ts = self._last_compare_ts = time.monotonic()
                    self.last_status_msg = (
                        f"RU RELAY · {relay_node['name']} → {node['name']}"
                        if routing_profile == "ru_relay" and relay_node
                        else f"DUNGEON MASTER · {node['name']}"
                    )
                    self._save_state(connected=True, node_id=node["id"], engine="sing-box")
                    self._log(f"Switched (hot) sing-box ({routing_profile}) -> {self._node_label(node, nodes)} · source={source}")
                    if self.on_connected_hook:
                        self.on_connected_hook(node["id"])
                    self._emit_status()
                    return {"ok": True, "hot": True, "status": self.get_status()}

            if tun_mode and not is_admin():
                self.last_status_msg = "НУЖНЫ ПРАВА АДМИНА ДЛЯ TUN ♂"
                self._log("Cannot raise TUN without Administrator rights.")
                self._emit_status()
                return {
                    "ok": False,
                    "error": "Для поднятия TUN-интерфейса запусти Ga4iVPN от имени Администратора (правый клик на start.bat → От имени администратора).",
                }

            split = {"enabled": False} if protected else self.store.get_split_tun()
            try:
                phys = detect_physical_interface(force=True)
            except TypeError:
                phys = detect_physical_interface()
            if DEV_MODE:
                phys = {}  # Follow Windows routing, including an existing VPN.
            env = os.environ.copy()

            # Snapshot current session BEFORE overwriting active_*.json so rollback restores the working config.
            prev_engine = self.active_engine
            prev_node_id = self.active_node_id
            prev_source = self.connection_source
            prev_profile = self._active_profile
            prev_relay_id = self._active_relay_id
            prev_split_mode = self._active_split_mode
            prev_selector = self._active_selector_tag
            prev_tag_map = dict(self.sb_tag_map)
            prev_cmd = list(self._active_cmd) if self._active_cmd else None
            prev_env = dict(self._active_env) if self._active_env is not None else None
            prev_tun = self._active_tun_mode
            prev_status = self.last_status_msg
            prev_backup: Path | None = None
            was_running = self.is_running()
            if was_running and prev_engine in ("sing-box", "xray"):
                src_cfg = RUNTIME_DIR / ("active_singbox.json" if prev_engine == "sing-box" else "active_xray.json")
                if src_cfg.is_file():
                    prev_backup = RUNTIME_DIR / f".rollback_{prev_engine}.json"
                    try:
                        prev_backup.write_bytes(src_cfg.read_bytes())
                    except OSError:
                        prev_backup = None

            def _restore_backup_and_abort(error_msg: str) -> dict[str, Any]:
                if prev_backup and prev_backup.is_file():
                    restore_path = RUNTIME_DIR / ("active_singbox.json" if prev_engine == "sing-box" else "active_xray.json")
                    try:
                        restore_path.write_bytes(prev_backup.read_bytes())
                    except OSError:
                        pass
                    prev_backup.unlink(missing_ok=True)
                return {"ok": False, "error": error_msg}

            def _pin_error(eng: str, exc: BaseException) -> dict[str, Any]:
                self._log(f"Kill Switch pin failed ({eng}): {exc}")
                if isinstance(exc, socket.gaierror):
                    msg = "Kill Switch: не удалось разрешить адрес сервера (DNS заблокирован защитой) — отключите VPN для смены"
                elif isinstance(exc, ValueError) and str(exc).startswith("Kill Switch:"):
                    msg = str(exc)
                else:
                    msg = f"Kill Switch: {exc}"
                return _restore_backup_and_abort(msg)

            # Build and validate BEFORE stopping an existing working VPN connection.
            endpoint = None
            previous_endpoint = self._guard_endpoint
            sources = []
            ipv6_mode = str(settings.get("ipv6_mode") or "auto").lower()
            split_active = effective_split_rules(split, routing_profile, split_mode).get("enabled", True)
            need_ipv6_probe = tun_mode and not DEV_MODE and split_active and ipv6_mode != "off"
            direct_ipv6 = has_public_ipv6() if need_ipv6_probe else True
            if engine == "sing-box":
                try:
                    cfg, tag_map = build_singbox_config(
                        nodes,
                        node["id"],
                        split,
                        settings,
                        tun_mode=tun_mode,
                        geo_sources=sources,
                        routing_profile=routing_profile,
                        relay_node=relay_node,
                        split_mode=split_mode,
                        direct_ipv6=direct_ipv6,
                    )
                    if protected:
                        endpoint = wfp.pin_server(cfg, engine, relay_id, self._pinned)
                        if (not self._guard_endpoint or self._guard_endpoint[2] != endpoint[2]) and wfp.interface_luid(endpoint[2]):
                            raise ValueError("Kill Switch: имя TUN занято другим адаптером")
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    if sources and isinstance(exc, geo_rules.Missing):
                        self._geo_missing = sources
                        self._ensure_watchdog()
                        return _restore_backup_and_abort(str(exc))
                    if protected:
                        return _pin_error("sing-box", exc)
                    self._chain_error = str(exc) if routing_profile == "ru_relay" else ""
                    self._emit_status()
                    return _restore_backup_and_abort(str(exc))
                cfg_path = write_runtime_json("active_singbox.json", cfg)
                ok, err = self.validate_config("sing-box", cfg_path)
                if not ok:
                    self._log(f"sing-box config check failed: {err}")
                    return _restore_backup_and_abort(f"Ошибка конфига sing-box: {err}")
                cmd = [settings["sing_box_path"], "run", "-c", str(cfg_path)]
            else:
                try:
                    cfg = build_xray_config(
                        node,
                        split,
                        settings,
                        tun_mode=tun_mode,
                        bind_ip=phys.get("ip") or None,
                        bind_interface=phys.get("alias") or None,
                        routing_profile=routing_profile,
                        relay_node=relay_node,
                        split_mode=split_mode,
                        direct_ipv6=direct_ipv6,
                    )
                    if protected:
                        endpoint = wfp.pin_server(cfg, engine, relay_id, self._pinned)
                        if (not self._guard_endpoint or self._guard_endpoint[2] != endpoint[2]) and wfp.interface_luid(endpoint[2]):
                            raise ValueError("Kill Switch: имя TUN занято другим адаптером")
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    if protected:
                        return _pin_error("xray", exc)
                    self._chain_error = str(exc) if routing_profile == "ru_relay" else ""
                    self._emit_status()
                    return _restore_backup_and_abort(str(exc))
                cfg_path = write_runtime_json("active_xray.json", cfg)
                ok, err = self.validate_config("xray", cfg_path)
                if not ok:
                    self._log(f"xray config check failed: {err}")
                    return _restore_backup_and_abort(f"Ошибка конфига xray: {err}")
                tag_map = {}
                env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
                cmd = [settings["xray_path"], "run", "-c", str(cfg_path)]

            # Need cold start / engine switch — wait for the previous wintun adapter to disappear.
            self.stop(silent=True)
            base_tun = str(settings.get("tun_interface", "ga4ivpn-tun"))
            next_alias = self._tun_alias(base_tun, engine) if tun_mode else ""
            if was_running and tun_mode:
                if prev_engine in ("sing-box", "xray") and prev_tun:
                    prev_alias = self._tun_alias(base_tun, prev_engine)
                    self._wait_tun_released(prev_alias)
                    if next_alias != prev_alias:
                        self._wait_tun_released(next_alias)
                else:
                    self._wait_tun_released(next_alias)
            elif was_running:
                time.sleep(0.4)
            self.sb_tag_map = tag_map

            res = self._launch(engine, cmd, env, tun_mode, endpoint, next_alias)
            if not res["ok"]:
                rolled_back = False
                # Fail-closed: NEVER roll back from ru_relay onto a direct/non-relay session or different relay.
                rollback_allowed = (
                    routing_profile != "ru_relay"
                    or (prev_profile == "ru_relay" and prev_relay_id == relay_id
                        and prev_split_mode == split_mode and prev_tun == tun_mode)
                )
                if rollback_allowed and was_running and prev_engine and prev_cmd and prev_env is not None and prev_backup and prev_backup.is_file():
                    restore_path = RUNTIME_DIR / ("active_singbox.json" if prev_engine == "sing-box" else "active_xray.json")
                    try:
                        backup = prev_backup.read_bytes()
                        # A hot selection exists only in Clash memory. Restore that Exit,
                        # not the selector default from the original cold start.
                        if prev_engine == "sing-box" and prev_node_id in prev_tag_map:
                            cfg = json.loads(backup)
                            selector = next((ob for ob in cfg["outbounds"] if ob["tag"] == prev_selector), None)
                            if not selector or prev_tag_map[prev_node_id] not in selector["outbounds"]:
                                raise ValueError("Missing previous Exit")
                            selector["default"] = prev_tag_map[prev_node_id]
                            backup = json.dumps(cfg).encode()
                        restore_path.write_bytes(backup)
                        self._log(f"Rolling back to {prev_engine} ({prev_node_id}) after failed start.")
                        prev_alias = self._tun_alias(base_tun, prev_engine) if prev_tun else ""
                        if prev_alias:
                            self._wait_tun_released(prev_alias)
                        else:
                            time.sleep(0.4)
                        rb = self._launch(prev_engine, prev_cmd, prev_env, prev_tun, previous_endpoint, prev_alias)
                        if rb["ok"]:
                            self.active_engine = prev_engine
                            self.active_node_id = prev_node_id
                            self.connection_source = prev_source
                            self._active_profile = prev_profile
                            self._active_relay_id = prev_relay_id
                            self._active_split_mode = prev_split_mode
                            self._active_selector_tag = prev_selector
                            self.sb_tag_map = prev_tag_map
                            self._active_cmd = prev_cmd
                            self._active_env = prev_env
                            self._active_tun_mode = prev_tun
                            self._begin_session(phys)
                            self.last_status_msg = prev_status
                            self._save_state(connected=True, node_id=prev_node_id, engine=prev_engine)
                            self._ensure_watchdog()
                            self._emit_status()
                            rolled_back = True
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        self._log(f"Rollback restore failed: {exc}")
                if prev_backup:
                    prev_backup.unlink(missing_ok=True)
                if not rolled_back:
                    if was_running:
                        # A failed switch isn't a crash. Never resurrect the old route.
                        self._should_be_connected = False
                    self._cleanup_active_configs()
                    if routing_profile == "ru_relay":
                        self._relay_status = "error"
                        self._exit_status = "error"
                        hint = ""
                        if split_mode != "full_tunnel" and "rule-set" in res.get("raw_err", "").lower():
                            hint = " (ошибка локальной геобазы, проверьте файлы SRS)"
                        self._chain_error = (res["error"] + hint)[:200]
                        self._emit_status()
                return {"ok": False, "rolled_back": rolled_back, "error": res["error"]}

            if prev_backup:
                prev_backup.unlink(missing_ok=True)
            self._geo_sources = sources
            self._geo_missing = []
            self._geo_route = cfg.get("route", {})
            self._geo_next = 0
            self.active_engine = engine
            self.active_node_id = node["id"]
            self.connection_source = source
            self._active_profile = routing_profile
            self.split_pending = False
            self._active_relay_id = relay_id
            self._active_split_mode = split_mode
            self._active_selector_tag = selector_tag
            if relay_id != prev_relay_id:
                self.last_relay_probe = {}
            self._relay_status = "checking" if routing_profile == "ru_relay" else "idle"
            self._exit_status = "checking" if routing_profile == "ru_relay" else "idle"
            self._chain_error = ""
            self._active_cmd = list(cmd)
            self._active_env = dict(env)
            self._active_tun_mode = tun_mode
            self._begin_session(phys)
            self.last_status_msg = (
                f"RU RELAY · {relay_node['name']} → {node['name']}"
                if routing_profile == "ru_relay" and relay_node
                else f"DUNGEON MASTER · {node['name']}"
            )
            self._save_state(connected=True, node_id=node["id"], engine=engine)
            self._log(f"Started {engine} ({routing_profile}) -> {self._node_label(node, nodes)} (mode={'TUN' if tun_mode else 'SOCKS'}) · source={source}")
            if self.on_connected_hook:
                self.on_connected_hook(node["id"])
            self._ensure_watchdog()
            self._emit_status()
            return {"ok": True, "hot": False, "status": self.get_status()}

    @staticmethod
    def _tun_alias(base_tun: str, engine: str) -> str:
        sfx = "-sb" if engine == "sing-box" else "-xr"
        return base_tun if base_tun.endswith(sfx) else f"{base_tun}{sfx}"

    def _wait_tun_released(self, alias: str, timeout: float = 5.0) -> None:
        if os.name != "nt" or not alias:
            return
        deadline = time.monotonic() + timeout
        while wfp.interface_luid(alias) and time.monotonic() < deadline:
            time.sleep(0.15)

    def _spawn_with_tun_retry(self, engine: str, cmd: list[str], env: dict[str, str], *, tun_mode: bool, alias: str) -> dict[str, Any]:
        res = self._spawn_core(engine, cmd, env, tun_mode=tun_mode)
        if not res["ok"] and tun_mode and "already exists" in res.get("raw_err", "").lower():
            self._log(f"TUN {alias or engine} still releasing; waiting and retrying once.")
            self._wait_tun_released(alias, timeout=5.0)
            time.sleep(0.5)
            res = self._spawn_core(engine, cmd, env, tun_mode=tun_mode)
        return res

    def _launch(self, engine, cmd, env, tun_mode, endpoint, tun_alias=""):
        if not endpoint:
            if self.guard.active:
                return {"ok": False, "error": "Kill Switch: отсутствует защищённый маршрут"}
            return self._spawn_with_tun_retry(engine, cmd, env, tun_mode=tun_mode, alias=tun_alias)
        ip, port, alias = endpoint
        first = not self.guard.active
        try:
            # Block before the core starts. No interface exception while changing TUN.
            self.guard.apply(Path(cmd[0]), ip, port)
            res = self._spawn_with_tun_retry(engine, cmd, env, tun_mode=tun_mode, alias=alias)
            if not res["ok"]:
                raise RuntimeError(res["error"])
            for _ in range(50):
                luid = wfp.interface_luid(alias)
                if luid or not self.is_running():
                    break
                time.sleep(.1)
            if not luid or not self.is_running():
                raise RuntimeError("TUN не запустился")
            self.guard.apply(Path(cmd[0]), ip, port, luid)
            if first and (not self._check_protected_link() or not self.is_running()):
                raise RuntimeError("нет ответа через VPN, временная блокировка снята")
            self._guard_endpoint = endpoint
            return res
        except Exception as exc:
            try:
                self.stop(silent=True)
            finally:
                if first:
                    self._release_guard()
            return {"ok": False, "error": f"Kill Switch: {exc}"}

    def _check_protected_link(self):
        from .rpc import get_session
        from .netprobe import HTTP_204_URLS
        port = self.store.get_settings()["local_mixed_port"]
        for url in HTTP_204_URLS:
            try:
                with get_session().get(url, proxies={"https": f"http://127.0.0.1:{port}"},
                                       allow_redirects=False, timeout=3) as r:
                    if r.status_code == 204:
                        return True
            except Exception:
                continue
        return False

    def _release_guard(self):
        self.guard.close()
        self._guard_endpoint = None
        self._pinned.clear()

    def _record_core_log_line(self, raw: bytes) -> None:
        if not self.is_running():
            return
        line = ANSI_RE.sub("", raw.decode("utf-8", errors="ignore"))
        if "outbound/direct" in line or "[direct]" in line or "outbound/freedom" in line:
            return
        if "dns" in line.lower() and "dns: exchange failed" not in line.lower():
            return
        if not _PROXY_ERR_RE.search(line):
            return
        now = time.monotonic()
        self._proxy_err_ts.append(now)
        while self._proxy_err_ts and now - self._proxy_err_ts[0] > 60.0:
            self._proxy_err_ts.popleft()
        if len(self._proxy_err_ts) >= 3 and now - self._deep_trigger_ts >= 15.0:
            self._proxy_err_ts.clear()
            if not (self.store.get_settings().get("auto_switch") or {}).get("enabled"):
                return
            self._deep_trigger_ts = now
            self._deep_check_due = True
            self._set_balancer_action("Сбой прокси (≥3/60с) → проверка", record=True)
            self._balancer_wake.set()

    def _pump_core_log(self, proc: subprocess.Popen) -> None:
        max_bytes = 1_000_000
        stream = proc.stdout
        if stream is None:
            return
        fh = None
        written = 0
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            fh = self.core_log_file.open("ab")
            for raw in iter(stream.readline, b""):
                if not raw or not isinstance(raw, (bytes, bytearray)):
                    break
                try:
                    if written >= 65536:
                        fh.close()
                        rotate_log(self.core_log_file, max_bytes=max_bytes, backups=2)
                        fh = self.core_log_file.open("ab")
                        written = 0
                    fh.write(raw)
                    fh.flush()
                    written += len(raw)
                    self._record_core_log_line(raw)
                except OSError:
                    pass
        except OSError:
            pass
        finally:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            try:
                stream.close()
            except OSError:
                pass

    def _spawn_core(self, engine: str, cmd: list[str], env: dict[str, str], *, tun_mode: bool) -> dict[str, Any]:
        proc: subprocess.Popen | None = None
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            if self._core_log_thread and self._core_log_thread.is_alive():
                self._core_log_thread.join(timeout=0.6)
            if self.core_log_file.exists():
                try:
                    os.replace(self.core_log_file, self.core_log_file.with_name(f"{self.core_log_file.name}.1"))
                except OSError:
                    pass
            self.core_log_file.write_text("", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=CREATION_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
            self.proc = proc
            if os.name == "nt" and not assign_pid_to_job(proc.pid):
                self._log(f"Warning: could not assign {engine} (pid {proc.pid}) to Job Object.")
            self._core_log_thread = threading.Thread(target=self._pump_core_log, args=(proc,), daemon=True)
            self._core_log_thread.start()
            CORE_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
        except Exception as exc:
            if proc is not None:
                stop_process_cleanly(proc, timeout=2.0)
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except OSError:
                    pass
            self.proc = None
            try:
                CORE_PID_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            self._log(f"Failed to start {engine}: {exc}")
            return {"ok": False, "error": str(exc), "raw_err": str(exc)}

        # Wait long enough to catch early startup failures (e.g., rule-set download timeout).
        deadline = time.monotonic() + (12.0 if engine == "sing-box" and tun_mode else 2.5)
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            if engine == "sing-box" and self._clash_ready():
                return {"ok": True}
            time.sleep(0.25)

        if self.proc.poll() is None:
            return {"ok": True}

        code = self.proc.returncode
        self.proc = None
        if self._core_log_thread:
            self._core_log_thread.join(timeout=0.5)
        try:
            CORE_PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        self.last_status_msg = "JABRONI CRASH ♂"
        self._emit_status()
        raw_err = ""
        try:
            raw_err = self.core_log_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pass
        clean_lines = [ANSI_RE.sub("", ln).strip() for ln in raw_err.splitlines() if ln.strip()]
        tail = " | ".join(clean_lines[-5:])[-300:] or "см. data/logs/core.log"
        self._log(f"{engine} exited immediately (code {code}): {tail}")
        return {"ok": False, "error": f"{engine} завершился (код {code}): {tail}", "raw_err": raw_err}

    def _clash_ready(self) -> bool:
        from .rpc import get_session
        settings = self.store.get_settings()
        listen = settings.get("clash_api_listen", "127.0.0.1:9091")
        secret = settings.get("clash_api_secret", "")
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        try:
            with get_session().get(f"http://{listen}/version", headers=headers, timeout=0.4) as r:
                return r.status_code == 200
        except Exception:
            return False

    def _cleanup_active_configs(self) -> None:
        for fname in ("active_singbox.json", "active_xray.json", ".rollback_sing-box.json", ".rollback_xray.json"):
            try:
                (RUNTIME_DIR / fname).unlink(missing_ok=True)
            except OSError:
                pass

    def stop(self, *, silent: bool = False, unexpected: bool = False) -> dict[str, Any]:
        with self.lock:
            self._cancel_scan("Остановка VPN")
            self._balancer_last_action = ""
            if self.proc:
                stop_process_cleanly(self.proc, timeout=3.5)
                self.proc = None
            if self._core_log_thread and self._core_log_thread.is_alive():
                self._core_log_thread.join(timeout=0.8)
            self._core_log_thread = None
            try:
                CORE_PID_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            if not silent:
                if not unexpected:
                    self._release_guard()
                self._should_be_connected = False
                self._net_was_offline = False
                self._geo_missing = []
                self._crash_restarts = 0
                self._cleanup_active_configs()
                self._active_cmd = None
                self._active_env = None
            self._connected_since_wall = 0
            self._session_id = secrets.token_hex(8)
            self.active_engine = None
            self.connection_source = ""
            self.sb_tag_map = {}
            if not silent:
                self._active_profile = self.store.get_settings().get("routing_profile") or "ru_direct"
                self.split_pending = False
                self._active_relay_id = None
                self._active_selector_tag = "Imported"
                self._relay_status = "idle"
                self._exit_status = "idle"
                self._chain_error = ""
            self.last_status_msg = "RESTING IN LOCKER ROOM"
            try:
                self._save_state(connected=False, node_id=self.active_node_id, engine=None)
            except OSError:
                if not silent:
                    raise
            if silent:
                return {"ok": True}
            self._log("Stopped active core.")
            self._emit_status()
            return {"ok": True, "status": self.get_status()}

    def diagnose(self, value):
        with self.lock:
            if not self.is_running() or self.active_engine != "sing-box" or not self._active_tun_mode:
                raise ValueError("Для проверки подключите sing-box в режиме TUN")
            route = self._geo_route
        lines = geo_rules.diagnose(route, value)
        with self.lock:
            if route is not self._geo_route or not self.is_running():
                raise ValueError("Подключение изменилось, повторите проверку")
        return lines

    def split_affects_active(self, before: dict, after: dict) -> bool:
        """Only restart for changes the running route builder actually uses."""
        if before == after or self.guard.active or self.store.get_settings().get("kill_switch"):
            return False

        def active(split):
            rules = effective_split_rules(split, self._active_profile, self._active_split_mode)
            return rules if rules.get("enabled", True) else None

        return active(before) != active(after)

    def reload_active(self, *, source: str = "reload") -> dict[str, Any]:
        with self.lock:
            if not self.is_running():
                return {"ok": True, "reloaded": False}
            return self.start(self.active_node_id, tun_mode=self._active_tun_mode, force_cold=True, source=source)

    def _save_state(self, *, connected: bool, node_id: str | None, engine: str | None) -> None:
        st = self.store.get_state()
        st["connected"] = connected
        if connected and node_id:
            self._selected_node_id = node_id
        st["selected_node_id"] = self._selected_node_id
        st["active_engine"] = engine
        st["last_probe"] = self.last_probe_map
        st["probe_history"] = self.probe_history
        st["probe_stats"] = self.probe_stats
        self.store.save_state(st)

    def _begin_search(self, mode, source, group=None, connect_if_idle=False):
        self._scan_seq += 1
        self._scan = dict(id=self._scan_seq, mode=mode, source=source, group=group,
                          stage="queued", total=0, count=0, connect_if_idle=connect_if_idle)
        self._set_balancer_action(f"Начат поиск · {mode} · source={source}", record=True)

    def _already_connecting(self, group, mode=None, enabled=None):
        # Check before taking the start lock. Otherwise a repeat queued during
        # core startup would launch a new scan immediately after connection.
        commit = self._committing
        if not commit or commit[0] != group:
            return None
        status = commit[1]
        bal = status["balancer"]
        if mode and (mode != bal["search"]["mode"] or (enabled is not None and enabled != bal["enabled"])):
            return None
        self._log(f"Balancer · #{bal['search']['id']} · Повторный запуск проигнорирован · подключение")
        return {"ok": True, "started": False, "duplicate": True, "status": status}

    def _duplicate_search(self, mode, group, connect_if_idle):
        scan = self._scan
        if not scan or scan["mode"] != mode or scan["group"] != group:
            return False
        return self.is_running() or scan["connect_if_idle"] or not connect_if_idle

    def _repeat_result(self):
        self._set_balancer_action("Повторный запуск проигнорирован", record=True)
        return {"ok": True, "started": False, "duplicate": True, "status": self.get_status()}

    def cancel_search(self, search_id):
        with self.lock:
            if type(search_id) is not int or not self._scan or self._scan["id"] != search_id:
                return {"ok": False, "error": "Этот поиск уже завершён", "status": self.get_status()}
            held_game = self._game_hold
            self._cancel_scan("По команде пользователя")
            self._game_hold = held_game
            self._emit_status()
            return {"ok": True, "status": self.get_status()}

    def _cancel_scan(self, reason="Изменены настройки") -> None:
        # Called under self.lock. In-flight probes may finish, but cannot switch.
        if self._scan:
            self._set_balancer_action("Поиск отменён · " + reason, record=True)
            self._scan = None
        self._generation += 1
        self._game_hold = ""
        self._balancer_force = False
        self._balancer_connect_if_idle = False
        self._consecutive_fails = 0
        self._proxy_err_ts.clear()
        self._deep_check_due = False
        self._balancer_state = "idle"

    def shutdown(self) -> None:
        with self.lock:
            self._stop_watchdog.set()
            self._balancer_wake.set()
            try:
                self.stop(silent=True)
            finally:
                self._release_guard()
            self._cleanup_active_configs()

    def _ensure_watchdog(self) -> None:
        with self.lock:
            if self._stop_watchdog.is_set() or (self._watchdog_thread and self._watchdog_thread.is_alive()):
                return
            self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
            self._watchdog_thread.start()

    def start_background_balancer(self) -> None:
        self._ensure_watchdog()

    def save_settings(self, patch: dict[str, Any]) -> None:
        with self.lock:
            if patch.get("kill_switch") is True and self.is_running() and not self.guard.active:
                raise ValueError("Отключите VPN перед включением Kill Switch, затем подключитесь снова")
            before = copy.deepcopy(self.store.get_settings())
            self.store.save_settings(patch)
            after = self.store.get_settings()
            changed = {key for key in patch if before.get(key) != after.get(key)}
            if changed.intersection(("kill_switch", "routing_profile", "ru_relay", "auto_switch")):
                self._cancel_scan()
            if patch.get("kill_switch") is False:
                self._release_guard()
            if changed.intersection(("routing_profile", "ru_relay")):
                self.last_relay_probe = {}
                if not self.is_running():
                    self._chain_error = ""
                    self._relay_status = self._exit_status = "idle"
            if "auto_switch" in changed:
                if after["auto_switch"].get("enabled"):
                    self._ensure_watchdog()
                self._balancer_wake.set()

    def trigger_balancer(self, *, connect_if_idle: bool = False, group: str | None = None,
                         source: str = "ui.check", expected: dict[str, Any] | None = None) -> dict[str, Any]:
        if repeat := self._already_connecting(group):
            return repeat
        with self.lock:
            if self.session_changed(expected):
                return SESSION_CHANGED
            mode = self.store.get_settings()["auto_switch"].get("mode", "fastest")
            if group is not None:
                if not isinstance(group, str) or not group or not any(
                        (n.get("group") or "Imported") == group for n in self.store.get_nodes()):
                    return {"ok": False, "error": "Группа не найдена"}
                mode, source = "fastest", "ui.group"
            elif mode == "manual":
                return {"ok": False, "error": "Выберите автоматический режим"}
            if self._duplicate_search(mode, group, connect_if_idle):
                return self._repeat_result()
            held_game = self._game_hold
            self._cancel_scan("Новый запрос · " + source)
            self._game_hold = held_game
            self._begin_search(mode, source, group, connect_if_idle)
            self._balancer_force = True
            self._balancer_connect_if_idle = connect_if_idle
            self._ensure_watchdog()
            self._balancer_wake.set()
            return {"ok": True, "started": True, "status": self.get_status()}

    def set_balancer_mode(self, mode: str, *, enabled: bool | None = None, trigger: bool = False,
                          expected: dict[str, Any] | None = None) -> dict[str, Any]:
        if mode not in ("fastest", "services", "rotate", "manual"):
            return {"ok": False, "error": "Неверный режим балансера"}
        if trigger and (repeat := self._already_connecting(None, mode, enabled)):
            return repeat
        patch: dict[str, Any] = {"mode": mode}
        with self.lock:
            if self.session_changed(expected):
                return SESSION_CHANGED
            auto = self.store.get_settings()["auto_switch"]
            if mode == "manual":
                patch["enabled"] = False
                trigger = False
            elif enabled is None:
                patch["enabled"] = not auto.get("user_paused", False)
            else:
                patch.update(enabled=bool(enabled), user_paused=not enabled)
            if (auto.get("mode") == mode and auto.get("enabled") == patch["enabled"]
                    and self._duplicate_search(mode, None, True)):
                return {**self._repeat_result(), "settings": auto}
            if self._scan and self._scan["mode"] != mode:
                self._cancel_scan("Смена режима · " + mode)
            self.save_settings({"auto_switch": patch})
            label = {"fastest": "Минимальный пинг", "services": "Сервисы", "rotate": "Ротация", "manual": "Ручной выбор"}[mode]
            self._set_balancer_action(label + (" · авто вкл" if patch["enabled"] else " · авто выкл"), record=True)
            if trigger:
                self.trigger_balancer(connect_if_idle=True, source="ui.connect")
            self._emit_status()
            return {"ok": True, "status": self.get_status(), "settings": self.store.get_settings()["auto_switch"]}

    def _run_probe(self, node_ids: list[str] | None, *, full_services: bool, perf_check: bool) -> dict[str, dict[str, Any]] | None:
        if not self.external_probe_fn:
            return {}
        try:
            res = self.external_probe_fn(node_ids, full_services, perf_check)
        except TypeError:
            res = self.external_probe_fn(node_ids, full_services)
        if not isinstance(res, dict) or res.get("ok") is False:
            return None
        results = res.get("results")
        if not isinstance(results, dict) or (node_ids and not results):
            return None
        return results

    def _is_degraded(self, p: dict[str, Any], auto: dict[str, Any]) -> tuple[bool, str]:
        ms = p.get("http204_ms")
        if not p.get("http204_ok", ms is not None) or isinstance(ms, bool) or not isinstance(ms, int) or ms < 0:
            return True, f"204 fail ({p.get('http204_reason') or 'timeout'})"
        max_ping = int(auto.get("max_avg_ping_ms", 450))
        if ms > max_ping:
            return True, f"ping {ms}>{max_ping}ms"
        if auto.get("mode") == "services":
            required = set(auto.get("require_services") or ["gpt", "gemini", "deepseek", "youtube", "steam"])
            missing = required - {svc["id"] for svc in p.get("services") or [] if svc.get("ok")}
            if missing:
                return True, f"services down: {', '.join(sorted(missing))}"
        if auto.get("perf_check", True):
            min_spd = float(auto.get("min_speed_mbps", 0.5))
            spd = p.get("speed_mbps")
            if isinstance(spd, (int, float)) and spd < min_spd:
                return True, f"slow {spd}<{min_spd} Mbps"
            max_jit = int(auto.get("max_jitter_ms", 250))
            jit = p.get("jitter_ms")
            if isinstance(jit, int) and jit > max_jit:
                return True, f"jitter {jit}>{max_jit}ms"
        return False, "OK"

    @staticmethod
    def _latency_key(sample, node_id):
        jitter = sample.get("jitter_ms")
        stability = sample.get("stability") or {}
        rate = stability.get("success_rate_24h")
        if rate is None and stability.get("samples", 0) >= 3:
            rate = 100 * stability.get("success_rate", 0)
        return (sample["http204_ms"], jitter if jitter is not None else float("inf"),
                -rate if rate is not None else 1, -(sample.get("perf_score") or 0), node_id)

    @staticmethod
    def _game(auto):
        if not auto.get("game_mode"):
            return ""
        try:
            return running_game(auto.get("game_processes") or []) or ""
        except OSError:
            return "не удалось проверить список игр"

    def _hold_game(self, game, sample):
        if self._game_hold != game:
            self._set_balancer_action(f"Игра · {game} · плановая смена отложена", record=True)
        self._game_hold = game
        self._balancer_state = "ok"
        self._balancer_last_run = int(time.time())
        self._consecutive_fails = 0
        self._balancer_last_action = f"Игра · {game} · {self._metric(sample)}"
        self._emit_status()

    @staticmethod
    def _wins(current, candidate):
        gain = current - candidate
        return gain >= 20 and gain * 100 > current * 15

    def _fastest_rounds(self, eligible, initial, nid, auto, generation):
        """Compare every finalist batch with the same live baseline, without holding the lock."""
        pool = [n for n in eligible if n["id"] != nid]
        measured = {nid: initial[nid]} if nid in initial else {}
        offset = 0
        while offset < len(pool):
            end = min(offset + 3, len(pool))
            cutoff = initial[pool[end - 1]["id"]]["http204_ms"]
            while (end < min(offset + 6, len(pool))
                   and initial[pool[end]["id"]]["http204_ms"] == cutoff):
                end += 1
            batch = pool[offset:end]
            ids = [n["id"] for n in batch]
            details = []
            for n in batch:
                p = initial[n["id"]]
                details.append(f"{n.get('name') or n['id']} {p['http204_ms']} мс (±{p.get('jitter_ms', '—')})")
            note = f" · совпадение {cutoff} мс, расширение 3 → {len(batch)}" if len(batch) > 3 else ""
            if end < len(pool) and initial[pool[end]["id"]]["http204_ms"] == cutoff:
                note += " · лимит 6"
            with self.lock:
                if generation != self._generation:
                    return None
                if self._scan:
                    self._scan.update(stage="final", count=len(batch))
                self._set_balancer_action("Билли · отбор" + note + " · " + ", ".join(details), record=True)
            if nid:
                ids.insert(0, nid)
            measured = self._run_probe(ids, full_services=False, perf_check=auto.get("perf_check", True))
            if measured is None:
                return None
            report = []
            for key in ids:
                node = next((n for n in batch if n["id"] == key), None)
                label = (node.get("name") or key) if node else "текущий"
                sample = measured.get(key, {})
                bad, reason = self._is_degraded(sample, auto)
                report.append(f"{label} {self._metric(sample)}" + (f" ({reason})" if bad else ""))
            with self.lock:
                if generation != self._generation:
                    return None
                self._set_balancer_action("Билли · финал · " + ", ".join(report), record=True)
            if self._pick_candidate(batch, measured, auto, None):
                return measured
            offset = end
        return measured

    def _pick_candidate(
        self,
        nodes: list[dict[str, Any]],
        probes: dict[str, dict[str, Any]],
        auto: dict[str, Any],
        current_id: str | None,
    ) -> dict[str, Any] | None:
        mode = auto.get("mode", "fastest")
        healthy = [(n, probes[n["id"]]) for n in nodes
                   if n["id"] in probes and not self._is_degraded(probes[n["id"]], auto)[0]]
        if not healthy:
            return None
        if mode in ("services", "rotate"):
            healthy.sort(key=lambda pair: (-(pair[1].get("perf_score") or 0), pair[1]["http204_ms"]))
            if mode == "services":
                return healthy[0][0]
            top = [pair[0] for pair in healthy[:3]]
            order = {n["id"]: idx for idx, n in enumerate(nodes)}
            top.sort(key=lambda n: order.get(n["id"], 0))
            if current_id and any(n["id"] == current_id for n in top):
                idx = next(i for i, n in enumerate(top) if n["id"] == current_id)
                return top[(idx + 1) % len(top)]
            return top[0]
        healthy.sort(key=lambda pair: self._latency_key(pair[1], pair[0]["id"]))
        return healthy[0][0]

    def _schedule_sub_refresh(self, now: float) -> None:
        # A slow subscription provider must not delay crash recovery or a manual search.
        hook = self.on_sub_refresh_hook
        if (not hook or now - self._last_sub_check_mono < 60 or self._stop_watchdog.is_set()
                or (self._sub_thread and self._sub_thread.is_alive())):
            return
        self._last_sub_check_mono = now

        def refresh():
            try:
                hook()
            except Exception as exc:
                self._log(f"Scheduled sub refresh error: {exc}")

        self._sub_thread = threading.Thread(target=refresh, name="subscription-refresh", daemon=True)
        self._sub_thread.start()

    def _recovery_tick(self) -> None:
        """Handle crash auto-restart, sleep/resume, network change, and scheduled sub refresh."""
        now_mono = time.monotonic()
        now_unbiased = query_unbiased_time_sec()
        mono_delta = now_mono - self._last_hb_mono
        unbiased_delta = now_unbiased - self._last_hb_unbiased
        # On Windows, monotonic (GetTickCount64) advances during sleep while QueryUnbiasedInterruptTime pauses.
        woke_from_sleep = (mono_delta - unbiased_delta) >= 20.0
        self._last_hb_mono = now_mono
        self._last_hb_unbiased = now_unbiased

        settings = self.store.get_settings()
        # Scheduled subscription refresh (runs in background even when disconnected)
        sub_hours = int(settings.get("sub_refresh_hours") or 0)
        if sub_hours > 0:
            self._schedule_sub_refresh(now_mono)

        if not settings.get("auto_recovery", True):
            return

        with self.lock:
            if not self._should_be_connected or not self.active_node_id or self._stop_watchdog.is_set():
                return
            running = self.is_running()
            nid = self.active_node_id
            session_id = self._session_id
            if running and now_mono - self._connected_since_mono >= 120.0:
                self._crash_restarts = 0
            if running:
                if not woke_from_sleep and now_mono - self._last_net_check_mono < 15.0:
                    return
                self._last_net_check_mono = now_mono

        # The Windows interface lookup may block. Do not hold up manual actions
        # and never apply the result to a connection created during that lookup.
        try:
            phys = detect_physical_interface(force=True)
        except TypeError:
            phys = detect_physical_interface()
        with self.lock:
            if (self._session_id != session_id or self.active_node_id != nid or
                    not self._should_be_connected or self._stop_watchdog.is_set() or
                    self.is_running() != running or not self.store.get_settings().get("auto_recovery", True)):
                return
            if not phys.get("ip"):
                self._net_was_offline = True
                return
            if not running:
                if self._crash_restarts >= 5:
                    self._should_be_connected = False
                    self.last_status_msg = "JABRONI CRASH ♂"
                    self._log("Auto-recovery gave up after 5 consecutive crashes.")
                    self._emit_status()
                    return
                if now_mono - self._last_crash_mono < 2 ** self._crash_restarts:
                    return
                self._crash_restarts += 1
                self._last_crash_mono = now_mono
                self._log(f"Core stopped unexpectedly; auto-restarting ({self._crash_restarts}/5) -> {nid}")
                res = self.start(nid, tun_mode=self._active_tun_mode, force_cold=True, source="recovery")
                if not res.get("ok"):
                    self._log(f"Auto-recovery restart failed: {res.get('error', '')}")
                return

            sig = (phys.get("alias", ""), phys.get("ip", ""), phys.get("gateway", ""))
            prev_sig = self._last_phys_sig
            if woke_from_sleep:
                self._log(f"System wake detected (sleep ~{int(mono_delta - unbiased_delta)}s); reloading active tunnel.")
            elif self._net_was_offline:
                self._net_was_offline = False
                self._log(f"Network restored ({sig[0]}); reloading active core.")
            elif prev_sig == ("", "", "") or sig == prev_sig:
                self._last_phys_sig = sig
                return
            else:
                self._log(f"Network interface changed ({prev_sig[0]} -> {sig[0]}); reloading active core.")
            self.reload_active(source="recovery")

    def _watchdog_loop(self) -> None:
        profile_error = False
        while not self._stop_watchdog.is_set():
            try:
                settings = self.store.get_settings()
            except (OSError, ValueError) as exc:
                if not profile_error:
                    self._log(f"Настройки временно недоступны, повтор через 5 с: {exc}")
                    profile_error = True
                self._stop_watchdog.wait(5)
                continue
            if profile_error:
                self._log("Настройки снова доступны, фоновые проверки возобновлены")
                profile_error = False
            auto = settings.get("auto_switch") or {}
            interval = self._check_interval(auto)
            sub_hours = int(settings.get("sub_refresh_hours") or 0)
            wait_sec = 5.0 if (self._should_be_connected or sub_hours > 0) else interval
            woke = self._balancer_wake.wait(min(wait_sec, interval))
            with self.lock:
                self._balancer_wake.clear()
                if self._stop_watchdog.is_set():
                    return
                specs = (self._geo_sources if self.is_running() else []) + self._geo_missing
                if specs and time.monotonic() >= self._geo_next and not (
                    self._geo_thread and self._geo_thread.is_alive()
                ):
                    self._geo_next = time.monotonic() + 60
                    self._geo_thread = threading.Thread(
                        target=geo_rules.maintain, args=(specs, self._stop_watchdog.is_set), daemon=True,
                    )
                    self._geo_thread.start()
                force = self._balancer_force
                deep_due = self._deep_check_due
                connect_if_idle = self._balancer_connect_if_idle
                self._balancer_force = self._balancer_connect_if_idle = False
                if woke and not force and not deep_due:  # Settings changed. Restart the timer only.
                    self._last_balance_mono = time.monotonic()
                    continue
                generation = self._generation
            if not force:
                try:
                    self._recovery_tick()
                except Exception as exc:
                    self._log(f"Recovery error: {exc}")
                now = time.monotonic()
                comparison = self._comparison_wake(auto, now)
                due = deep_due or (comparison is not None and comparison <= 0) or now - self._last_balance_mono >= interval
                if not auto.get("enabled") or not due:
                    continue
            self._last_balance_mono = time.monotonic()
            try:
                self._balance_once(generation, force, connect_if_idle)
            except Exception as exc:
                with self.lock:
                    if generation == self._generation:
                        self._balancer_state = "degraded"
                        self._balancer_last_action = "Ошибка цикла"
                        self._log(f"Balancer error: {exc}")
                        self._emit_status()

    @staticmethod
    def _check_interval(auto: dict[str, Any]) -> float:
        try:
            return min(threading.TIMEOUT_MAX, max(15, int(auto.get("interval_sec", 45))))
        except (TypeError, ValueError, OverflowError):
            return 45

    @staticmethod
    def _compare_interval(auto: dict[str, Any]) -> int:
        value = auto.get("compare_interval_sec")
        return value if isinstance(value, int) and 60 <= value <= 3600 else 300

    def _comparison_remaining(self, auto: dict[str, Any], now: float) -> float | None:
        if self.active_node_id and auto.get("mode") == "fastest":
            return self._last_compare_ts + self._compare_interval(auto) - now
        return None

    def _comparison_due(self, auto: dict[str, Any]) -> bool:
        remaining = self._comparison_remaining(auto, time.monotonic())
        return remaining is not None and remaining <= 0

    def _comparison_wake(self, auto: dict[str, Any], now: float) -> float | None:
        """A postponed search must not wake on every 5-second recovery tick."""
        remaining = self._comparison_remaining(auto, now)
        if remaining is not None and self._last_balance_mono >= self._last_compare_ts + self._compare_interval(auto):
            if self._game_hold:
                return None
            if self._balancer_state == "degraded":
                return self._last_balance_mono + self._check_interval(auto) - now
        return remaining

    def _probe_unavailable(self, generation: int, previous_compare: float, *, confirming=False) -> None:
        with self.lock:
            if generation != self._generation:
                return
            # A local service failure is neither a failed VPN server nor a
            # completed comparison. Retry overdue work on the next health check.
            self._last_compare_ts = previous_compare
            self._last_balance_mono = time.monotonic()
            self._balancer_state = "degraded"
            note = " · переключение не подтверждено" if confirming else ""
            self._set_balancer_action("Служба замеров недоступна" + note, record=True)
            self._emit_status()

    def _balance_once(self, generation: int, force: bool, connect_if_idle: bool) -> None:
        try:
            self._run_balance(generation, force, connect_if_idle)
        finally:
            with self.lock:
                if generation == self._generation and self._scan:
                    self._scan = None
                    self._emit_status()

    def _run_balance(self, generation: int, force: bool, connect_if_idle: bool) -> None:
        with self.lock:
            auto = self.store.get_settings().get("auto_switch") or {}
            group = self._scan["group"] if self._scan else None
            if group is not None:
                auto = {**auto, "mode": "fastest"}
            if generation != self._generation or auto.get("mode") == "manual" or (not force and not auto.get("enabled")):
                return
            nid = self.active_node_id if self.is_running() else None
            if not nid and not connect_if_idle:
                return
            settings_now = self.store.get_settings()
            is_relay_mode = (settings_now.get("routing_profile") or "ru_direct") == "ru_relay"
            relay_id_now = (settings_now.get("ru_relay") or {}).get("relay_node_id") if is_relay_mode else None
            mode = auto.get("mode", "fastest")
            perf = bool(auto.get("perf_check", True))
            if is_relay_mode:
                nodes = self.store.get_nodes()
                relay_obj = next((n for n in nodes if n["id"] == relay_id_now), None)
                required = self.active_engine if nid and not auto.get("allow_cross_engine", True) else None
                scan = list(_relay_exits(nodes, relay_obj, required))
            else:
                scan = [n for n in self.store.get_nodes()
                        if not nid or auto.get("allow_cross_engine", True) or n.get("engine") == self.active_engine]
                if self.guard.active:
                    scan = [n for n in scan if self._can_pin_offline(n)]
            if group is not None:
                scan = [n for n in scan if (n.get("group") or "Imported") == group]
            if not scan:
                self._balancer_state = "idle"
                self._set_balancer_action("Нет доступных серверов для проверки", record=True)
                self._emit_status()
                return
            if self._scan:
                self._scan.update(stage="search", total=len(scan))
            self._balancer_state = "checking"
            previous_compare = self._last_compare_ts
            compare = self._comparison_due(auto)
            deep = self._deep_check_due or self._consecutive_fails > 0 or (
                mode != "fastest" and time.monotonic() - self._last_deep_ts >= 300)
            if compare:
                self._last_compare_ts = time.monotonic()
            self._deep_check_due = False
            self._emit_status()

        # Never hold the supervisor lock during network I/O.
        current = None
        cause = "по запросу"
        game = self._game(auto) if nid else ""
        if self._game_hold and not game:
            with self.lock:
                if generation != self._generation:
                    return
                self._set_balancer_action("Игра завершена · автоподбор возобновлён", record=True)
                self._game_hold = ""
        if nid and (not force or game):
            if game:
                deep = False
            # Recheck a failed deep sample on the next tick to respect fail_threshold.
            current_map = self._run_probe([nid], full_services=deep, perf_check=deep and perf)
            if current_map is None:
                return self._probe_unavailable(generation, previous_compare)
            current = current_map.get(nid, {})
            policy = auto if deep else {**auto, "mode": "fastest"}
            bad, reason = self._is_degraded(current, policy)
            with self.lock:
                if generation != self._generation:
                    return
                if game and (current.get("http204_ok") or not current or current.get("phys_missing")
                             or current.get("http204_reason") == "probe error"):
                    self._last_compare_ts = previous_compare
                    self._hold_game(game, current)
                    return
                self._game_hold = ""
                if deep:
                    self._last_deep_ts = time.monotonic()
                ready = time.monotonic() - self._last_switch_ts >= int(auto.get("cooldown_sec", 150))
                self._consecutive_fails = self._consecutive_fails + 1 if bad else 0
                if bad:
                    due = self._consecutive_fails >= int(auto.get("fail_threshold", 2))
                else:
                    due = mode == "rotate" or compare
                cause = reason if bad else "ротация" if mode == "rotate" else "плановый поиск"
                if not ready or not due:
                    if compare and not due:
                        self._last_compare_ts = previous_compare
                    self._balancer_last_run = int(time.time())
                    self._balancer_state = "degraded" if bad else "ok"
                    text = self._metric(current)
                    if bad:
                        text = f"Сбой {self._consecutive_fails}/{auto.get('fail_threshold', 2)} · {reason}"
                    if due and not ready:
                        wait = int(auto.get("cooldown_sec", 150)) - int(time.monotonic() - self._last_switch_ts)
                        text += f" · пауза ещё {wait} с"
                        if compare:
                            self._last_compare_ts += wait - self._compare_interval(auto)
                    self._set_balancer_action(text, record=bad or due)
                    self._emit_status()
                    return

        # Shortlist on cheap HTTP 204 samples. Measure additional batches only
        # when earlier candidates all fail the actual service/performance policy.
        with self.lock:
            if generation != self._generation:
                return
            if not self._scan:
                self._begin_search(mode, "ui.check" if force else "watchdog")
            self._scan.update(stage="search", total=len(scan))
            self._last_compare_ts = time.monotonic()
        ids = [n["id"] for n in scan if current is None or n["id"] != nid]
        results = self._run_probe(ids, full_services=False, perf_check=False) if ids else {}
        if current is not None and results is not None:
            results = {**results, nid: current}
        if results is None:
            return self._probe_unavailable(generation, previous_compare)
        initial_204 = results
        # A game can start while the cheap pass is running. Stop before any
        # service checks or speed downloads, unless the active route is down.
        if nid and (nid not in results or results[nid].get("http204_ok")) and (game := self._game(auto)):
            with self.lock:
                if generation == self._generation:
                    self._last_compare_ts = previous_compare
                    self._hold_game(game, results.get(nid, {}))
            return
        light = {**auto, "mode": "fastest"}
        eligible = [n for n in scan if not self._is_degraded(results.get(n["id"], {}), light)[0]]
        pick_auto = auto
        if not eligible:
            alive = [
                n for n in scan
                if results.get(n["id"], {}).get("http204_ok") and isinstance(results[n["id"]].get("http204_ms"), int)
            ]
            alive.sort(key=lambda n: results[n["id"]]["http204_ms"])
            eligible = alive if mode == "fastest" else alive[:3]
            if eligible:
                max_alive = max(results[n["id"]]["http204_ms"] for n in eligible)
                pick_auto = {**auto, "max_avg_ping_ms": max(int(auto.get("max_avg_ping_ms", 450)), max_alive)}
        if mode == "fastest":
            with self.lock:
                if generation != self._generation:
                    return
                self._set_balancer_action(
                    f"Билли · {cause} · из {len(scan)} серверов прошли отбор {len(eligible)}", record=True)
            eligible.sort(key=lambda n: self._latency_key(initial_204[n["id"]], n["id"]))
            baseline = nid if any(n["id"] == nid for n in scan) else None
            results = self._fastest_rounds(eligible, initial_204, baseline, pick_auto, generation)
            if results is None:
                return self._probe_unavailable(generation, previous_compare)
        else:
            eligible.sort(key=lambda n: results[n["id"]]["http204_ms"])
        if mode != "fastest" and (mode == "services" or perf):
            measured = {}
            target_count = 3 if mode == "rotate" else 1
            min_scan = 6 if mode == "services" else 0
            for offset in range(0, len(eligible), 3):
                with self.lock:
                    if generation != self._generation:
                        return
                    batch = [n["id"] for n in eligible[offset:offset + 3]]
                    self._scan.update(stage="final", count=len(batch))
                batch_res = self._run_probe(batch, full_services=mode == "services", perf_check=perf)
                if batch_res is None:
                    return self._probe_unavailable(generation, previous_compare)
                measured.update(batch_res)
                good_ids = [key for key, p in measured.items() if not self._is_degraded(p, pick_auto)[0]]
                if (
                    len(measured) >= min_scan
                    and len(good_ids) >= target_count
                    and (mode != "services" or any(key != nid for key in good_ids))
                ):
                    break
            results = measured
        best = self._pick_candidate(scan, results, pick_auto, nid)
        # Hysteresis: in fastest mode, don't flap from a healthy active node for tiny ping gains.
        cur_p = (results.get(nid) or initial_204.get(nid)) if nid else None
        current_node = next((n for n in scan if n["id"] == nid), None)
        decision = f"{mode} · {cause} · серверов {len(scan)}"
        if current_node:
            decision += f" · текущий {self._node_label(current_node, scan)} ({self._metric(cur_p or {})})"
        if best and best["id"] != nid:
            best_p = results[best["id"]]
            decision += f" · кандидат {self._node_label(best, scan)} ({self._metric(best_p)})"
            if (mode == "fastest" and current_node and not (results.get(nid) or {}).get("http204_ok")
                    and (initial_204.get(nid) or {}).get("http204_ok")):
                decision += " · повторный замер текущего узла не удался"
                best = current_node
            elif mode == "fastest" and current_node and cur_p and not self._is_degraded(cur_p, pick_auto)[0]:
                cur_ms = cur_p["http204_ms"]
                gain = cur_ms - best_p["http204_ms"]
                decision += f" · выигрыш {gain} мс ({100 * gain / max(cur_ms, 1):.1f}%)"
                if not self._wins(cur_ms, best_p["http204_ms"]):
                    decision += " · нужно >15% и ≥20 мс"
                    best = current_node
                elif gain <= 25 or gain * 100 <= cur_ms * 20:
                    with self.lock:
                        if generation != self._generation:
                            return
                    pair = self._run_probe([nid, best["id"]], full_services=False, perf_check=False)
                    if pair is None:
                        return self._probe_unavailable(generation, previous_compare, confirming=True)
                    baseline, challenger = pair.get(nid, {}), pair.get(best["id"], {})
                    decision += f" · подтверждение {self._metric(baseline)} → {self._metric(challenger)}"
                    if (not baseline.get("http204_ok") or not isinstance(baseline.get("http204_ms"), int)
                            or self._is_degraded(challenger, pick_auto)[0]
                            or not self._wins(baseline["http204_ms"], challenger["http204_ms"])):
                        decision += " · не подтверждено"
                        best = current_node
        elif best:
            alt = self._pick_candidate([n for n in scan if n["id"] != nid], results, pick_auto, None)
            if alt:
                decision += f" · альтернатива {self._node_label(alt, scan)} ({self._metric(results[alt['id']])})"
            else:
                decision += " · нет подходящей альтернативы"
        # A game may have started while the probes were in flight.
        game = self._game(auto) if nid else ""
        with self.lock:
            if generation != self._generation:
                return
            if game and ((cur_p or {}).get("http204_ok") or (initial_204.get(nid) or {}).get("http204_ok")
                         or (group is not None and current_node is None and current is None)):
                self._last_compare_ts = previous_compare
                self._hold_game(game, cur_p or initial_204.get(nid) or {})
                return
            self._balancer_last_run = int(time.time())
            if not best:
                self._balancer_state = "degraded"
                self._set_balancer_action(decision + " · нет подходящих серверов", record=True)
            elif nid == best["id"] and self.is_running():
                self._consecutive_fails = 0
                self._balancer_state = "ok"
                self._set_balancer_action(decision + " · остаёмся", record=True)
            elif self.is_running() or connect_if_idle:
                self._balancer_state = "switching"
                metric = self._metric(results[best["id"]])
                best_label = self._node_label(best, scan)
                self._set_balancer_action(decision, record=True)
                search = self._scan
                search.update(stage="connecting", count=1)
                self._emit_status()
                source = search["source"] if search["source"] in ("ui.group", "startup", "recovery") else "balancer." + mode
                snapshot = self.get_status()
                snapshot["balancer"]["search"]["target"] = best_label
                self._committing = (group, snapshot)
                self._scan = None  # The committed start resets probes, not a user cancellation.
                try:
                    res = self.start(best["id"], source=source)
                finally:
                    self._committing = None
                self._balancer_state = "ok" if res.get("ok") else "degraded"
                action = "Горячее переключение" if res.get("hot") else "Подключение"
                self._set_balancer_action(
                    f"#{search['id']} · {action} → {best_label} ({metric}) · source={source}"
                    if res.get("ok") else f"#{search['id']} · Ошибка: {res.get('error', '')[:40]}",
                    record=True,
                )
            else:
                self._balancer_state = "idle"
            self._emit_status()

    def _can_pin_offline(self, node: dict[str, Any]) -> bool:
        ob = node.get("outbound_sb") if (node.get("engine") or "sing-box") == "sing-box" and node.get("outbound_sb") else node.get("outbound_xr")
        if not isinstance(ob, dict):
            return False
        raw = str(ob.get("server") or (ob.get("settings") or {}).get("address") or "").strip("[]")
        if not raw:
            return False
        if raw in self._pinned:
            return True
        try:
            ipaddress.ip_address(raw)
            return True
        except ValueError:
            return False

    @staticmethod
    def _metric(p: dict[str, Any]) -> str:
        spd = p.get("speed_mbps")
        latency = f"{p['http204_ms']} мс" if isinstance(p.get("http204_ms"), int) else "нет ответа"
        return latency + (f" · {spd} Mbps" if isinstance(spd, (int, float)) else "")

    @staticmethod
    def _node_label(node: dict[str, Any], nodes: list[dict[str, Any]]) -> str:
        name = str(node.get("name") or "Без имени")
        server = str(node.get("server") or "").strip()
        if server and sum(1 for n in nodes if str(n.get("name") or n.get("id") or "Без имени") == name) > 1:
            return f"{name} ({server})"
        return name

    def _set_balancer_action(self, text: str, *, record: bool = False) -> None:
        text = _safe_log_text(text)
        if self._scan and record:
            text = f"#{self._scan['id']} · {text}"
        self._balancer_last_action = text
        if record and text:
            self._balancer_history.append({"ts": int(time.time()), "text": text})
            self._log("Balancer · " + text)
