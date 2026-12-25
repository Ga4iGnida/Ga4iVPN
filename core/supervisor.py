from __future__ import annotations

import ctypes
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import requests

from .builders import build_singbox_config, build_xray_config, write_runtime_json
from .netprobe import CREATION_NO_WINDOW, detect_physical_interface, probe_nodes
from .store import DATA_DIR, LOGS_DIR, Store

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
CORE_PID_FILE = DATA_DIR / "core.pid"


def is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class Supervisor:
    """Single-TUN dual-core supervisor managing sing-box.exe and xray.exe."""

    def __init__(self, store: Store, on_event: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.store = store
        self.on_event = on_event
        self.proc: subprocess.Popen | None = None
        self.active_engine: str | None = None
        self.active_node_id: str | None = None
        self.sb_tag_map: dict[str, str] = {}
        self.lock = threading.RLock()
        self.log_file = LOGS_DIR / "ga4ivpn.log"
        self.core_log_file = LOGS_DIR / "core.log"
        self._cleanup_orphan_core()

        # Background balancer / watchdog state
        self._stop_watchdog = threading.Event()
        self._balancer_wake = threading.Event()
        self._balancer_force = False
        self._balancer_connect_if_idle = False
        self._balancer_state = "idle"
        self._balancer_last_run = 0
        self._balancer_last_action = ""
        self._watchdog_thread: threading.Thread | None = None
        self._consecutive_fails = 0
        self._last_switch_ts = 0.0
        self.last_status_msg = "RESTING IN LOCKER ROOM"
        self.last_probe_map: dict[str, dict[str, Any]] = {}
        self.on_connected_hook: Callable[[str], None] | None = None
        self.external_probe_fn: Callable[..., dict[str, Any]] | None = None

        # Load cached probes
        state = self.store.get_state()
        if isinstance(state.get("last_probe"), dict):
            self.last_probe_map = state["last_probe"]

    def _cleanup_orphan_core(self) -> None:
        if not CORE_PID_FILE.exists():
            return
        try:
            old_pid = int(CORE_PID_FILE.read_text(encoding="utf-8").strip())
            if old_pid > 0:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(old_pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATION_NO_WINDOW,
                )
        except Exception:
            pass
        try:
            CORE_PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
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
        if not self.log_file.exists():
            return []
        try:
            return self.log_file.read_text(encoding="utf-8", errors="ignore").splitlines()[-lines:]
        except Exception:
            return []

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def get_status(self) -> dict[str, Any]:
        nodes = self.store.get_nodes()
        node = next((n for n in nodes if n["id"] == self.active_node_id), None)
        if not node:
            sel = self.store.get_state().get("selected_node_id")
            node = next((n for n in nodes if n["id"] == sel), None)
        if not node and nodes:
            node = nodes[0]
        active_probe = self.last_probe_map.get(node["id"], {}) if node else {}
        auto = self.store.get_settings().get("auto_switch") or {}
        return {
            "connected": self.is_running(),
            "engine": self.active_engine if self.is_running() else (node["engine"] if node else None),
            "node_id": node["id"] if node else None,
            "node_name": node["name"] if node else "Нет нод",
            "node_group": node["group"] if node else "",
            "node_protocol": node["protocol"] if node else "",
            "status_msg": self.last_status_msg,
            "is_admin": is_admin(),
            "active_probe": active_probe,
            "balancer": {
                "enabled": bool(auto.get("enabled", False)),
                "mode": auto.get("mode", "fastest"),
                "perf_check": bool(auto.get("perf_check", True)),
                "state": self._balancer_state,
                "last_run": self._balancer_last_run,
                "last_action": self._balancer_last_action,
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

    def _clash_switch(self, tag: str) -> bool:
        settings = self.store.get_settings()
        listen = settings.get("clash_api_listen", "127.0.0.1:9091")
        secret = settings.get("clash_api_secret", "")
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        try:
            r = requests.put(
                f"http://{listen}/proxies/Imported",
                json={"name": tag},
                headers=headers,
                timeout=3,
            )
            return r.status_code in (200, 204)
        except Exception as exc:
            self._log(f"Clash API switch error: {exc}")
            return False

    def start(self, node_id: str | None = None, *, tun_mode: bool = True) -> dict[str, Any]:
        with self.lock:
            nodes = self.store.get_nodes()
            if not nodes:
                return {"ok": False, "error": "Нет ни одной ноды. Сначала импортируй ссылку."}

            if not node_id:
                node_id = self.store.get_state().get("selected_node_id") or nodes[0]["id"]
            node = next((n for n in nodes if n["id"] == node_id), nodes[0])

            # Pick engine honestly
            engine = node.get("engine") or "sing-box"
            if engine == "xray" and not node.get("outbound_xr"):
                engine = "sing-box"
            if engine == "sing-box" and not node.get("supports_singbox", True):
                engine = "xray"

            # Fast path: already running sing-box and switching to another sing-box node!
            if self.is_running() and self.active_engine == "sing-box" and engine == "sing-box" and node["id"] in self.sb_tag_map:
                tag = self.sb_tag_map[node["id"]]
                if self._clash_switch(tag):
                    self.active_node_id = node["id"]
                    self._consecutive_fails = 0
                    self.last_status_msg = f"DUNGEON MASTER · {node['name']}"
                    self._save_state(connected=True, node_id=node["id"], engine="sing-box")
                    self._log(f"Switched (hot) sing-box -> {node['name']}")
                    if self.on_connected_hook:
                        self.on_connected_hook(node["id"])
                    self._emit_status()
                    return {"ok": True, "hot": True, "status": self.get_status()}

            # Need cold start / engine switch — ensure previous wintun adapter is fully released
            prev_engine = self.active_engine
            was_running = self.is_running()
            self.stop(silent=True)
            if was_running:
                time.sleep(0.9 if prev_engine != engine else 0.4)

            if tun_mode and not is_admin():
                self.last_status_msg = "НУЖНЫ ПРАВА АДМИНА ДЛЯ TUN ♂"
                self._log("Cannot raise TUN without Administrator rights.")
                self._emit_status()
                return {
                    "ok": False,
                    "error": "Для поднятия TUN-интерфейса запусти Ga4iVPN от имени Администратора (правый клик на start.bat → От имени администратора).",
                }

            settings = self.store.get_settings()
            split = self.store.get_split_tun()
            phys = detect_physical_interface()
            env = os.environ.copy()

            if engine == "sing-box":
                cfg, tag_map = build_singbox_config(
                    nodes,
                    node["id"],
                    split,
                    settings,
                    tun_mode=tun_mode,
                    use_remote_rulesets=True,
                )
                cfg_path = write_runtime_json("active_singbox.json", cfg)
                ok, err = self.validate_config("sing-box", cfg_path)
                if not ok:
                    self._log(f"sing-box config check failed: {err}")
                    return {"ok": False, "error": f"Ошибка конфига sing-box: {err}"}
                self.sb_tag_map = tag_map
                cmd = [settings["sing_box_path"], "run", "-c", str(cfg_path)]
            else:
                cfg = build_xray_config(
                    node,
                    split,
                    settings,
                    tun_mode=tun_mode,
                    bind_ip=phys.get("ip") or None,
                    bind_interface=phys.get("alias") or None,
                )
                cfg_path = write_runtime_json("active_xray.json", cfg)
                ok, err = self.validate_config("xray", cfg_path)
                if not ok:
                    self._log(f"xray config check failed: {err}")
                    return {"ok": False, "error": f"Ошибка конфига xray: {err}"}
                self.sb_tag_map = {}
                env["XRAY_LOCATION_ASSET"] = str(Path(settings["geoip_dat_path"]).parent)
                cmd = [settings["xray_path"], "run", "-c", str(cfg_path)]

            self.core_log_file.write_text("", encoding="utf-8")
            log_fh = self.core_log_file.open("a", encoding="utf-8")
            try:
                self.proc = subprocess.Popen(
                    cmd,
                    stdout=log_fh,
                    stderr=log_fh,
                    env=env,
                    creationflags=CREATION_NO_WINDOW,
                )
                try:
                    CORE_PID_FILE.write_text(str(self.proc.pid), encoding="utf-8")
                except Exception:
                    pass
            except Exception as exc:
                self._log(f"Failed to start {engine}: {exc}")
                return {"ok": False, "error": str(exc)}

            time.sleep(0.9)
            if self.proc.poll() is not None:
                code = self.proc.returncode
                self.proc = None
                try:
                    CORE_PID_FILE.unlink(missing_ok=True)
                except Exception:
                    pass
                self.last_status_msg = "JABRONI CRASH ♂"
                self._emit_status()
                raw_err = ""
                try:
                    raw_err = self.core_log_file.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    pass
                clean_lines = [ANSI_RE.sub("", ln).strip() for ln in raw_err.splitlines() if ln.strip()]
                tail = " | ".join(clean_lines[-5:])[-300:] or "см. data/logs/core.log"
                self._log(f"{engine} exited immediately (code {code}): {tail}")
                return {"ok": False, "error": f"{engine} завершился (код {code}): {tail}"}

            self.active_engine = engine
            self.active_node_id = node["id"]
            self._consecutive_fails = 0
            self.last_status_msg = f"DUNGEON MASTER · {node['name']}"
            self._save_state(connected=True, node_id=node["id"], engine=engine)
            self._log(f"Started {engine} -> {node['name']} (mode={'TUN' if tun_mode else 'SOCKS'})")
            if self.on_connected_hook:
                self.on_connected_hook(node["id"])
            self._ensure_watchdog()
            self._emit_status()
            return {"ok": True, "hot": False, "status": self.get_status()}

    def stop(self, *, silent: bool = False) -> dict[str, Any]:
        with self.lock:
            self._stop_watchdog.set()
            if self.proc:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=4)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
                self.proc = None
            try:
                CORE_PID_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            self.active_engine = None
            self.sb_tag_map = {}
            self.last_status_msg = "RESTING IN LOCKER ROOM"
            self._save_state(connected=False, node_id=self.active_node_id, engine=None)
            if not silent:
                self._log("Stopped active core.")
                self._emit_status()
            return {"ok": True, "status": self.get_status()}

    def reload_active(self) -> dict[str, Any]:
        if not self.is_running():
            return {"ok": True, "reloaded": False}
        nid = self.active_node_id
        self.stop(silent=True)
        return self.start(nid)

    def probe_single(self, node_id: str, full_services: bool = True) -> dict[str, Any]:
        nodes = self.store.get_nodes()
        node = next((n for n in nodes if n["id"] == node_id), None)
        if not node:
            return {"ok": False, "error": "Нода не найдена"}
        res = probe_nodes([node], self.store.get_settings(), full_services=full_services)
        self.last_probe_map.update(res)
        self._save_state(connected=self.is_running(), node_id=self.active_node_id, engine=self.active_engine)
        self._emit_status()
        return {"ok": True, "probe": res.get(node_id, {})}

    def probe_all(self, full_services: bool = False) -> dict[str, Any]:
        nodes = self.store.get_nodes()
        if not nodes:
            return {"ok": True, "probes": {}}
        self._log(f"Probing {len(nodes)} nodes (full_services={full_services}, direct real-IP)...")
        res = probe_nodes(nodes, self.store.get_settings(), full_services=full_services)
        self.last_probe_map.update(res)
        self._save_state(connected=self.is_running(), node_id=self.active_node_id, engine=self.active_engine)
        self._log("Probe finished.")
        self._emit_status()
        return {"ok": True, "probes": self.last_probe_map}

    def _save_state(self, *, connected: bool, node_id: str | None, engine: str | None) -> None:
        st = self.store.get_state()
        st["connected"] = connected
        st["selected_node_id"] = node_id
        st["active_engine"] = engine
        st["last_probe"] = self.last_probe_map
        self.store.save_state(st)

    def _ensure_watchdog(self) -> None:
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._stop_watchdog.clear()
        self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
        self._watchdog_thread.start()

    def start_background_balancer(self) -> None:
        self._ensure_watchdog()

    def trigger_balancer(self, *, connect_if_idle: bool = False) -> dict[str, Any]:
        self._balancer_force = True
        if connect_if_idle:
            self._balancer_connect_if_idle = True
        self._ensure_watchdog()
        self._balancer_wake.set()
        return {"ok": True, "started": True, "status": self.get_status()}

    def set_balancer_mode(self, mode: str, *, enabled: bool | None = None, trigger: bool = False) -> dict[str, Any]:
        if mode not in ("fastest", "services", "rotate"):
            return {"ok": False, "error": "Неверный режим балансера"}
        patch: dict[str, Any] = {"mode": mode}
        if enabled is not None:
            patch["enabled"] = bool(enabled)
        self.store.save_settings({"auto_switch": patch})
        self._balancer_last_action = f"Режим: {mode}"
        self._ensure_watchdog()
        if trigger:
            self._balancer_force = True
            self._balancer_wake.set()
        self._emit_status()
        return {"ok": True, "status": self.get_status(), "settings": self.store.get_settings().get("auto_switch", {})}

    def _run_probe(self, node_ids: list[str] | None, *, full_services: bool, perf_check: bool) -> dict[str, dict[str, Any]]:
        if self.external_probe_fn:
            try:
                res = self.external_probe_fn(node_ids, full_services, perf_check)
            except TypeError:
                res = self.external_probe_fn(node_ids, full_services)
            return res.get("results") or {}
        nodes = self.store.get_nodes()
        if node_ids:
            want = set(node_ids)
            nodes = [n for n in nodes if n["id"] in want]
        res = probe_nodes(nodes, self.store.get_settings(), full_services=full_services, perf_check=perf_check)
        self.last_probe_map.update(res)
        return res

    def _is_degraded(self, p: dict[str, Any], auto: dict[str, Any]) -> tuple[bool, str]:
        ms = p.get("http204_ms")
        if not p.get("http204_ok", ms is not None) or ms is None:
            return True, f"204 fail ({p.get('http204_reason') or 'timeout'})"
        max_ping = int(auto.get("max_avg_ping_ms", 450))
        if ms > max_ping:
            return True, f"ping {ms}>{max_ping}ms"
        req_svcs = set(auto.get("require_services") or [])
        if req_svcs and p.get("services"):
            bad = [s["name"] for s in p["services"] if s["id"] in req_svcs and not s["ok"]]
            if bad:
                return True, f"services down: {', '.join(bad)}"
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

    def _pick_candidate(
        self,
        nodes: list[dict[str, Any]],
        probes: dict[str, dict[str, Any]],
        auto: dict[str, Any],
        current_id: str | None,
    ) -> dict[str, Any] | None:
        mode = auto.get("mode", "fastest")
        req_svcs = set(auto.get("require_services") or ["gpt", "gemini", "deepseek", "youtube", "steam"])
        max_ping = int(auto.get("max_avg_ping_ms", 450))
        min_spd = float(auto.get("min_speed_mbps", 0.5))
        healthy = []
        for n in nodes:
            p = probes.get(n["id"]) or {}
            ms = p.get("http204_ms")
            if not p.get("http204_ok", ms is not None) or not isinstance(ms, int):
                continue
            spd = p.get("speed_mbps")
            if auto.get("perf_check", True) and isinstance(spd, (int, float)) and spd < min_spd:
                continue
            healthy.append((n, p))
        if not healthy:
            return None
        if mode == "services":
            matched = [
                (n, p) for n, p in healthy
                if req_svcs.issubset({s["id"] for s in (p.get("services") or []) if s.get("ok")})
            ]
            pool = matched or healthy
            pool.sort(key=lambda pair: (-(pair[1].get("perf_score") or 0), pair[1]["http204_ms"]))
            return pool[0][0]
        if mode == "rotate":
            pool = [pair for pair in healthy if pair[1]["http204_ms"] <= max_ping] or healthy
            pool.sort(key=lambda pair: (-(pair[1].get("perf_score") or 0), pair[1]["http204_ms"]))
            top = [pair[0] for pair in pool[:3]]
            order = {n["id"]: idx for idx, n in enumerate(nodes)}
            top.sort(key=lambda n: order.get(n["id"], 0))
            if current_id and any(n["id"] == current_id for n in top):
                idx = next(i for i, n in enumerate(top) if n["id"] == current_id)
                return top[(idx + 1) % len(top)]
            return top[0]
        # Default: fastest (health + lowest RTT, tie-break by perf_score)
        healthy.sort(key=lambda pair: (pair[1]["http204_ms"], -(pair[1].get("perf_score") or 0)))
        return healthy[0][0]

    def _watchdog_loop(self) -> None:
        while not self._stop_watchdog.is_set():
            settings = self.store.get_settings()
            auto = settings.get("auto_switch") or {}
            interval = max(15, int(auto.get("interval_sec", 45)))
            woke = self._balancer_wake.wait(interval)
            self._balancer_wake.clear()
            if self._stop_watchdog.is_set():
                break

            force = self._balancer_force
            connect_if_idle = self._balancer_connect_if_idle
            self._balancer_force = False
            self._balancer_connect_if_idle = False

            if not force and (not auto.get("enabled", False) or not self.is_running()):
                continue

            nodes = self.store.get_nodes()
            if not nodes:
                self._balancer_state = "idle"
                self._balancer_last_action = "Нет серверов"
                continue

            mode = auto.get("mode", "fastest")
            perf_on = bool(auto.get("perf_check", True))
            full_svcs = mode == "services"
            nid = self.active_node_id if self.is_running() else None
            self._balancer_state = "checking"
            self._emit_status()

            try:
                if not force and nid:
                    cur = next((n for n in nodes if n["id"] == nid), None)
                    if not cur:
                        self._balancer_state = "idle"
                        continue
                    p = self._run_probe([nid], full_services=True, perf_check=perf_on).get(nid, {})
                    bad, reason = self._is_degraded(p, auto)
                    self._balancer_last_run = int(time.time())
                    if not bad:
                        self._consecutive_fails = 0
                        self._balancer_state = "ok"
                        spd = p.get("speed_mbps")
                        self._balancer_last_action = f"{p.get('http204_ms')} мс" + (f" · {spd} Mbps" if isinstance(spd, (int, float)) else "")
                        self._emit_status()
                        continue
                    self._consecutive_fails += 1
                    self._balancer_state = "degraded"
                    self._balancer_last_action = f"Сбой ({reason})"
                    self._log(f"Balancer fail {self._consecutive_fails}/{auto.get('fail_threshold', 2)} on {cur['name']}: {reason}")
                    if self._consecutive_fails < int(auto.get("fail_threshold", 2)):
                        self._emit_status()
                        continue
                    if time.time() - self._last_switch_ts < int(auto.get("cooldown_sec", 150)):
                        self._log("Balancer cooldown active, skipping switch.")
                        self._emit_status()
                        continue

                if not self.is_running() and not connect_if_idle:
                    self._balancer_state = "idle"
                    continue

                allow_cross = bool(auto.get("allow_cross_engine", True))
                scan = [
                    n for n in nodes
                    if (not self.is_running() or allow_cross or n.get("engine") == self.active_engine)
                ]
                if not scan:
                    self._balancer_state = "idle"
                    continue

                self._log(f"Background balancer ({mode}, perf={perf_on}) scanning {len(scan)} outbound(s)...")
                cand_res = self._run_probe([n["id"] for n in scan], full_services=full_svcs, perf_check=perf_on)
                self._balancer_last_run = int(time.time())
                best = self._pick_candidate(scan, cand_res, auto, nid)
                if not best:
                    self._balancer_state = "degraded"
                    self._balancer_last_action = "Нет живых нод"
                    self._log("Balancer found no healthy candidates.")
                    self._emit_status()
                    continue

                bp = cand_res.get(best["id"], {})
                spd = bp.get("speed_mbps")
                metric = f"{bp.get('http204_ms')} мс" + (f" · {spd} Mbps" if isinstance(spd, (int, float)) else "")
                if self.is_running() and best["id"] == nid:
                    self._balancer_state = "ok"
                    self._balancer_last_action = f"Лучший: {metric}"
                    self._emit_status()
                    continue

                self._balancer_state = "switching"
                self._last_switch_ts = time.time()
                self._consecutive_fails = 0
                self._balancer_last_action = f"→ {best['name']} ({metric})"
                self._log(f"Balancer switching ({mode}) -> {best['name']} ({metric})")
                res = self.start(best["id"])
                self._balancer_state = "ok" if res.get("ok") else "degraded"
                if not res.get("ok"):
                    self._balancer_last_action = f"Ошибка: {res.get('error', '')[:40]}"
                self._emit_status()
            except Exception as exc:
                self._balancer_state = "degraded"
                self._balancer_last_action = "Ошибка цикла"
                self._log(f"Balancer error: {exc}")
                self._emit_status()
