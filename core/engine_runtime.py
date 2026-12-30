from __future__ import annotations

import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import wfp
from .platform import (
    CREATE_NEW_PROCESS_GROUP,
    CREATION_NO_WINDOW,
    assign_pid_to_job,
    stop_process_cleanly,
)
from .store import rotate_log

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_PROXY_ERR_RE = re.compile(
    r"(?:\bERROR\b.*(?:i/o timeout|connection reset|refused|unexpected EOF|handshake failed|context deadline|use of closed network connection)"
    r"|failed to process outbound traffic.*(?:i/o timeout|connection reset|refused|EOF|use of closed network connection))",
    re.I,
)


class EngineRuntime:
    """Launch, monitor and clean up the selected core for one Supervisor."""

    @staticmethod
    def _tun_alias(base_tun: str, engine: str) -> str:
        sfx = "-sb" if engine == "sing-box" else "-xr"
        return base_tun if base_tun.endswith(sfx) else f"{base_tun}{sfx}"

    def _pin_tunnel(self, config, engine, relay_id):
        ip, port, alias = wfp.pin_server(config, engine, relay_id, self._pinned)
        if not wfp.interface_luid(alias):
            return ip, port, alias
        # Never grant a WFP exception to an adapter that existed before this launch.
        # Do not rename or remove it, even if an earlier session used that name.
        for _ in range(4):
            candidate = self._tun_alias("ga4i-" + secrets.token_hex(5), engine)
            if wfp.interface_luid(candidate):
                continue
            inbound = config["inbounds"][0]
            if engine == "sing-box":
                inbound["interface_name"] = candidate
            else:
                inbound["settings"]["name"] = candidate
            self._log(f"Kill Switch: TUN name busy ({engine}), using {candidate} for this session.")
            return ip, port, candidate
        raise ValueError("Kill Switch: не найдено свободное имя TUN")

    def _wait_tun_released(self, alias: str, timeout: float = 5.0) -> None:
        if os.name != "nt" or not alias:
            return
        deadline = time.monotonic() + timeout
        while wfp.interface_luid(alias) and time.monotonic() < deadline:
            if self._sleep_or_cancel(0.15):
                return

    def _spawn_with_tun_retry(self, engine: str, cmd: list[str], env: dict[str, str], *, tun_mode: bool, alias: str) -> dict[str, Any]:
        res = self._spawn_core(engine, cmd, env, tun_mode=tun_mode)
        if not res["ok"] and not res.get("cancelled") and tun_mode and "already exists" in res.get("raw_err", "").lower():
            self._log(f"TUN {alias or engine} still releasing; waiting and retrying once.")
            self._wait_tun_released(alias, timeout=5.0)
            if self._sleep_or_cancel(0.5):
                return {"ok": False, "cancelled": True, "error": "Подключение отменено"}
            if self.guard.active and wfp.interface_luid(alias):
                return {"ok": False, "error": "Имя TUN занято при повторном запуске"}
            res = self._spawn_core(engine, cmd, env, tun_mode=tun_mode)
        return res

    def _connect_cancelled(self) -> bool:
        ev = getattr(self, "_active_cancel", None)
        return ev is not None and ev.is_set()

    def _sleep_or_cancel(self, seconds: float) -> bool:
        ev = getattr(self, "_active_cancel", None)
        if ev is not None:
            return ev.wait(seconds)
        time.sleep(seconds)
        return False

    def _launch(self, engine, cmd, env, tun_mode, endpoint, tun_alias=""):
        if self._connect_cancelled():
            return {"ok": False, "cancelled": True, "error": "Подключение отменено"}
        if not endpoint:
            if self.guard.active:
                return {"ok": False, "error": "Kill Switch: отсутствует защищённый маршрут"}
            res = self._spawn_with_tun_retry(engine, cmd, env, tun_mode=tun_mode, alias=tun_alias)
            if res.get("ok") and self._connect_cancelled():
                self.stop(silent=True)
                return {"ok": False, "cancelled": True, "error": "Подключение отменено"}
            return res
        ip, port, alias = endpoint
        first = not self.guard.active
        cancelled = False
        try:
            # Block before the core starts. No interface exception while changing TUN.
            self.guard.apply(Path(cmd[0]), ip, port)
            if self._connect_cancelled():
                cancelled = True
                raise RuntimeError("Подключение отменено")
            if wfp.interface_luid(alias):
                raise RuntimeError("имя TUN занято перед запуском")
            res = self._spawn_with_tun_retry(engine, cmd, env, tun_mode=tun_mode, alias=alias)
            if not res["ok"]:
                if res.get("cancelled"):
                    cancelled = True
                raise RuntimeError(res["error"])
            for _ in range(50):
                if self._connect_cancelled():
                    cancelled = True
                    raise RuntimeError("Подключение отменено")
                luid = wfp.interface_luid(alias)
                if luid or not self.is_running():
                    break
                if self._sleep_or_cancel(0.1):
                    cancelled = True
                    raise RuntimeError("Подключение отменено")
            if not luid or not self.is_running():
                raise RuntimeError("TUN не запустился")
            self.guard.apply(Path(cmd[0]), ip, port, luid)
            if self._connect_cancelled():
                cancelled = True
                raise RuntimeError("Подключение отменено")
            if first and (not self._check_protected_link() or not self.is_running()):
                if self._connect_cancelled():
                    cancelled = True
                    raise RuntimeError("Подключение отменено")
                self._log(f"Kill Switch · {engine} · проверка туннеля не пройдена · ядро "
                          + ("работает" if self.is_running() else "завершилось"))
                raise RuntimeError("нет ответа через VPN, временная блокировка снята")
            self._guard_endpoint = endpoint
            return res
        except Exception as exc:
            try:
                self.stop(silent=True)
            finally:
                if first:
                    self._release_guard()
            if cancelled:
                return {"ok": False, "cancelled": True, "error": "Подключение отменено"}
            return {"ok": False, "error": f"Kill Switch: {exc}"}

    def _check_protected_link(self):
        from .netprobe import HTTP_204_URLS
        from .rpc import get_session
        if not HTTP_204_URLS or self._connect_cancelled():
            return False
        port = self.store.get_settings()["local_mixed_port"]
        done = threading.Event()
        won = [False]
        pending = [len(HTTP_204_URLS)]
        state_lock = threading.Lock()

        def probe_one(number: int, url: str) -> None:
            try:
                with get_session().get(url, proxies={"https": f"http://127.0.0.1:{port}"},
                                       allow_redirects=False, timeout=3) as r:
                    if r.status_code == 204:
                        with state_lock:
                            won[0] = True
                        done.set()
                        return
                    if not done.is_set() and not self._connect_cancelled():
                        self._log(f"Kill Switch · HTTP 204 #{number} · HTTP {r.status_code}")
            except Exception as exc:
                if not done.is_set() and not self._connect_cancelled():
                    self._log(f"Kill Switch · HTTP 204 #{number} · {type(exc).__name__}")
            finally:
                with state_lock:
                    pending[0] -= 1
                    if pending[0] == 0:
                        done.set()

        for number, url in enumerate(HTTP_204_URLS, 1):
            threading.Thread(target=probe_one, args=(number, url), daemon=True).start()
        while not done.wait(0.05):
            if self._connect_cancelled():
                done.set()
                return False
        return won[0]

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
            self.core_log_file.parent.mkdir(parents=True, exist_ok=True)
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
            self.core_log_file.parent.mkdir(parents=True, exist_ok=True)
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
            self.pid_file.write_text(str(proc.pid), encoding="utf-8")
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
                self.pid_file.unlink(missing_ok=True)
            except OSError:
                pass
            self._log(f"Failed to start {engine}: {exc}")
            return {"ok": False, "error": str(exc), "raw_err": str(exc)}

        # Wait long enough to catch early startup failures (e.g., rule-set download timeout).
        deadline = time.monotonic() + (12.0 if engine == "sing-box" and tun_mode else 2.5)
        while time.monotonic() < deadline:
            if self._connect_cancelled():
                stop_process_cleanly(self.proc, timeout=2.0)
                self.proc = None
                if self._core_log_thread:
                    self._core_log_thread.join(timeout=0.5)
                try:
                    self.pid_file.unlink(missing_ok=True)
                except OSError:
                    pass
                return {"ok": False, "cancelled": True, "error": "Подключение отменено"}
            if self.proc.poll() is not None:
                break
            if engine == "sing-box" and self._clash_ready():
                return {"ok": True}
            if self._sleep_or_cancel(0.25):
                continue

        if self.proc.poll() is None:
            return {"ok": True}

        code = self.proc.returncode
        self.proc = None
        if self._core_log_thread:
            self._core_log_thread.join(timeout=0.5)
        try:
            self.pid_file.unlink(missing_ok=True)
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
                (self.runtime_dir / fname).unlink(missing_ok=True)
            except OSError:
                pass
