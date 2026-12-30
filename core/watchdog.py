from __future__ import annotations

import threading
import time

from . import geo_rules
from .platform import query_unbiased_time_sec


class Watchdog:
    """Schedule probes, subscription refresh and connection recovery."""

    def _ensure_watchdog(self) -> None:
        with self.lock:
            if self._stop_watchdog.is_set() or (self._watchdog_thread and self._watchdog_thread.is_alive()):
                return
            self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
            self._watchdog_thread.start()

    def start_background_balancer(self) -> None:
        self._ensure_watchdog()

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
        phys = self._physical_interface()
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
