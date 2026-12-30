from __future__ import annotations

import copy
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from . import geo_rules, wfp
from .balancing import Balancer
from .builders import (
    build_singbox_config,
    build_xray_config,
    effective_split_rules,
    relay_engine,
    write_runtime_json,
)
from .diagnostics import log_tail
from .engine_runtime import EngineRuntime
from .netprobe import detect_physical_interface
from .platform import (
    CREATION_NO_WINDOW,
    has_public_ipv6,
    is_admin,
    query_unbiased_time_sec,
    running_game,
    stop_orphan,
    stop_process_cleanly,
)
from .session_status import SessionStatus
from .session_switch import PreviousSession
from .store import DATA_DIR, DEV_MODE, LOGS_DIR, RUNTIME_DIR, Store, rotate_log
from .watchdog import Watchdog

CORE_PID_FILE = DATA_DIR / "core.pid"
SESSION_CHANGED = {"ok": False, "conflict": True, "error": "Подключение уже изменилось. Повторите действие."}


_SENSITIVE_LOG = re.compile(
    r"[a-z][a-z0-9+.-]*://\S+|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
    r"|(?:password|token|private_key|privatekey|secret)\s*[:=]\s*\S+", re.I)


def _safe_log_text(text: str) -> str:
    return _SENSITIVE_LOG.sub("[скрыто]", text.replace("\r", " ").replace("\n", " "))


class Supervisor(EngineRuntime, SessionStatus, Balancer, Watchdog):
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
        self.pid_file = CORE_PID_FILE
        self.runtime_dir = RUNTIME_DIR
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
        self._manual_connecting: dict[str, Any] | None = None
        self._active_cancel: threading.Event | None = None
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
        self.on_connection_failure: Callable[[str], None] | None = None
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
        if not self.pid_file.exists():
            return
        try:
            old_pid = int(self.pid_file.read_text(encoding="utf-8").strip())
            stop_orphan(old_pid)
        except Exception:
            pass
        try:
            self.pid_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        msg = _safe_log_text(msg)
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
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

    def validate_config(self, engine: str, cfg_path: Path) -> tuple[bool, str]:
        import tempfile
        settings = self.store.get_settings()
        env = os.environ.copy()
        if engine == "xray":
            env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
            cmd = [settings["xray_path"], "run", "-test", "-c", str(cfg_path)]
        else:
            cmd = [settings["sing_box_path"], "check", "-c", str(cfg_path)]
        try:
            with tempfile.TemporaryFile() as out:
                proc = subprocess.Popen(
                    cmd, stdout=out, stderr=subprocess.STDOUT, env=env, creationflags=CREATION_NO_WINDOW,
                )
                deadline = time.monotonic() + 15.0
                while proc.poll() is None:
                    if self._connect_cancelled():
                        stop_process_cleanly(proc, timeout=1.5)
                        return False, "Подключение отменено"
                    if time.monotonic() >= deadline:
                        stop_process_cleanly(proc, timeout=1.5)
                        return False, "Проверка конфига превысила 15 с"
                    self._sleep_or_cancel(0.05)
                out.seek(0)
                text = out.read().decode("utf-8", errors="ignore").strip()
            if proc.returncode == 0:
                return True, "OK"
            return False, text[-600:]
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

    @staticmethod
    def _physical_interface():
        try:
            return detect_physical_interface(force=True)
        except TypeError:
            return detect_physical_interface()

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

            return self._cold_start(
                node, nodes, engine, settings, tun_mode, protected, routing_profile, split_mode,
                relay_id, relay_node, selector_tag, source,
            )

    def _cold_start(self, node, nodes, engine, settings, tun_mode, protected, routing_profile,
                    split_mode, relay_id, relay_node, selector_tag, source):
        owns_cancel = self._committing is None
        cancel_ev = self._new_cancel_token() if owns_cancel else self._active_cancel
        if owns_cancel:
            snap = self.get_status()
            snap["connecting"] = {
                "target": self._node_label(node, nodes),
                "attempt": 1,
                "attempts": 1,
                "source": source,
            }
            self._manual_connecting = snap
        try:
            return self._cold_start_inner(
                node, nodes, engine, settings, tun_mode, protected, routing_profile,
                split_mode, relay_id, relay_node, selector_tag, source,
            )
        finally:
            if owns_cancel:
                self._manual_connecting = None
                if self._active_cancel is cancel_ev:
                    self._active_cancel = None

    def _cold_start_inner(self, node, nodes, engine, settings, tun_mode, protected, routing_profile,
                          split_mode, relay_id, relay_node, selector_tag, source):
        split = {"enabled": False} if protected else self.store.get_split_tun()
        phys = self._physical_interface()
        if DEV_MODE:
            phys = {}  # Follow Windows routing, including an existing VPN.
        env = os.environ.copy()

        try:
            previous = PreviousSession(self)
        except OSError as exc:
            self._log(f"Cannot snapshot active config: {exc}")
            return {"ok": False, "error": "Не удалось сохранить конфигурацию для отката. Подключение сохранено."}

        def _pin_error(eng: str, exc: BaseException) -> dict[str, Any]:
            self._log(f"Kill Switch pin failed ({eng}): {exc}")
            if isinstance(exc, socket.gaierror):
                msg = "Kill Switch: не удалось разрешить адрес сервера (DNS заблокирован защитой) — отключите VPN для смены"
            elif isinstance(exc, ValueError) and str(exc).startswith("Kill Switch:"):
                msg = str(exc)
            else:
                msg = f"Kill Switch: {exc}"
            return previous.abort(msg)

        # Build and validate BEFORE stopping an existing working VPN connection.
        endpoint = None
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
                    endpoint = self._pin_tunnel(cfg, engine, relay_id)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                if sources and isinstance(exc, geo_rules.Missing):
                    self._geo_missing = sources
                    self._ensure_watchdog()
                    return previous.abort(str(exc))
                if protected:
                    return _pin_error("sing-box", exc)
                self._chain_error = str(exc) if routing_profile == "ru_relay" else ""
                self._emit_status()
                return previous.abort(str(exc))
            cfg_path = write_runtime_json("active_singbox.json", cfg)
            ok, err = self.validate_config("sing-box", cfg_path)
            if not ok:
                if self._connect_cancelled():
                    return {**previous.abort("Подключение отменено"), "cancelled": True}
                self._log(f"sing-box config check failed: {err}")
                return previous.abort(f"Ошибка конфига sing-box: {err}")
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
                    endpoint = self._pin_tunnel(cfg, engine, relay_id)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                if protected:
                    return _pin_error("xray", exc)
                self._chain_error = str(exc) if routing_profile == "ru_relay" else ""
                self._emit_status()
                return previous.abort(str(exc))
            cfg_path = write_runtime_json("active_xray.json", cfg)
            ok, err = self.validate_config("xray", cfg_path)
            if not ok:
                if self._connect_cancelled():
                    return {**previous.abort("Подключение отменено"), "cancelled": True}
                self._log(f"xray config check failed: {err}")
                return previous.abort(f"Ошибка конфига xray: {err}")
            tag_map = {}
            env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
            cmd = [settings["xray_path"], "run", "-c", str(cfg_path)]

        if self._connect_cancelled():
            return {**previous.abort("Подключение отменено"), "cancelled": True}

        # Need cold start / engine switch — wait for the previous wintun adapter to disappear.
        self.stop(silent=True)
        base_tun = str(settings.get("tun_interface", "ga4ivpn-tun"))
        next_alias = endpoint[2] if endpoint else (self._tun_alias(base_tun, engine) if tun_mode else "")
        if previous.was_running and tun_mode:
            if previous.engine in ("sing-box", "xray") and previous.tun:
                prev_alias = previous.alias(base_tun, self)
                self._wait_tun_released(prev_alias)
                if next_alias != prev_alias:
                    self._wait_tun_released(next_alias)
            else:
                self._wait_tun_released(next_alias)
        elif previous.was_running:
            self._sleep_or_cancel(0.4)
        self.sb_tag_map = tag_map

        res = self._launch(engine, cmd, env, tun_mode, endpoint, next_alias)
        if not res["ok"]:
            if res.get("cancelled"):
                if previous.was_running:
                    self._should_be_connected = False
                self._cleanup_active_configs()
                self._log(f"Connect cancelled · source={source}")
                self._emit_status()
                return {"ok": False, "cancelled": True, "error": res["error"]}
            rolled_back = previous.rollback(self, routing_profile, relay_id, split_mode, tun_mode, base_tun, phys)
            if not rolled_back:
                if previous.was_running:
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
        if relay_id != previous.relay_id:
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
                self.pid_file.unlink(missing_ok=True)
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

    def _new_cancel_token(self) -> threading.Event:
        ev = threading.Event()
        self._active_cancel = ev
        return ev

    def cancel_search(self, search_id=None):
        commit = self._committing
        if commit:
            bal_search = commit[1]["balancer"]["search"]
            if search_id is None or (type(search_id) is int and search_id == bal_search["id"]):
                ev = self._active_cancel
                if ev:
                    ev.set()
                return {"ok": True, "cancelling": True, "status": commit[1]}
            return {"ok": False, "error": "Этот поиск уже завершён", "status": commit[1]}
        manual = self._manual_connecting
        if manual and search_id is None:
            ev = self._active_cancel
            if ev:
                ev.set()
            return {"ok": True, "cancelling": True, "status": manual}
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

    @staticmethod
    def _game(auto):
        if not auto.get("game_mode"):
            return ""
        try:
            return running_game(auto.get("game_processes") or []) or ""
        except OSError:
            return "не удалось проверить список игр"

    def _set_balancer_action(self, text: str, *, record: bool = False) -> None:
        text = _safe_log_text(text)
        if self._scan and record:
            text = f"#{self._scan['id']} · {text}"
        self._balancer_last_action = text
        if record and text:
            self._balancer_history.append({"ts": int(time.time()), "text": text})
            self._log("Balancer · " + text)
