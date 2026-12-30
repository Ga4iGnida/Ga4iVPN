from __future__ import annotations

import ipaddress
import threading
import time
from typing import Any

from .builders import relay_engine


def _relay_exits(nodes, relay, required_engine=None):
    marked = any(n.get("role") == "exit" for n in nodes)
    for node in nodes:
        if node.get("role") == "relay" or (marked and node.get("role") != "exit"):
            continue
        engine = relay_engine(relay, node)
        if engine and (not required_engine or engine == required_engine):
            yield node


class Balancer:
    """Rank candidates and apply decisions against the current session."""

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

    def _report_connect_failure(self, message):
        if self.on_connection_failure and not self.is_running() and not self._stop_watchdog.is_set():
            try:
                self.on_connection_failure(message)
            except OSError as exc:
                self._log(f"Windows notification failed: {exc}")

    def _balance_once(self, generation: int, force: bool, connect_if_idle: bool) -> None:
        try:
            self._run_balance(generation, force, connect_if_idle)
        finally:
            with self.lock:
                if generation == self._generation and self._scan:
                    self._scan = None
                    self._emit_status()

    def _fast_connect_candidates(
        self,
        scan: list[dict[str, Any]],
        auto: dict[str, Any],
        profile: str,
        relay_id: str | None,
    ) -> list[dict[str, Any]]:
        if not scan:
            return []
        by_id = {n["id"]: n for n in scan}
        ordered: list[dict[str, Any]] = []
        if self._selected_node_id in by_id:
            ordered.append(by_id[self._selected_node_id])
        mode = auto.get("mode", "fastest")
        light = {**auto, "mode": "fastest"}
        probed = []
        for n in scan:
            if n["id"] == self._selected_node_id:
                continue
            sample = self.probe_for_route(n["id"], profile, relay_id)
            if not sample or not sample.get("http204_ok") or not isinstance(sample.get("http204_ms"), int):
                continue
            if self._is_degraded(sample, light)[0]:
                continue
            probed.append((n, sample))
        if mode in ("services", "rotate"):
            probed.sort(key=lambda pair: (-(pair[1].get("perf_score") or 0), pair[1]["http204_ms"]))
        else:
            probed.sort(key=lambda pair: self._latency_key(pair[1], pair[0]["id"]))
        for n, _ in probed:
            ordered.append(n)
            if len(ordered) >= 3:
                break
        return ordered[:3]

    def _schedule_post_fast_check(self, auto: dict[str, Any]) -> None:
        now = time.monotonic()
        interval = self._check_interval(auto)
        cooldown = int(auto.get("cooldown_sec", 150))
        self._last_balance_mono = now - interval + 5.0
        self._last_compare_ts = now - self._compare_interval(auto) + 5.0
        self._last_deep_ts = now - 300.0
        self._last_switch_ts = now - cooldown

    def _commit_candidates(
        self,
        search: dict[str, Any],
        candidates: list[dict[str, Any]],
        scan: list[dict[str, Any]],
        generation: int,
        group: str | None,
        source: str,
        decision: str,
        auto: dict[str, Any],
        metric_map: dict[str, dict[str, Any]],
        *,
        fast_connect: bool = False,
    ) -> bool:
        attempts = len(candidates)
        if not attempts:
            return False
        cancel_ev = self._new_cancel_token()
        last_error = ""
        try:
            for attempt, node in enumerate(candidates, 1):
                with self.lock:
                    if generation != self._generation or cancel_ev.is_set():
                        self._balancer_state = "idle"
                        self._set_balancer_action(f"#{search['id']} · Подключение отменено · по команде пользователя", record=True)
                        return False
                    label = self._node_label(node, scan)
                    self._balancer_state = "switching"
                    if attempt == 1 and decision:
                        self._set_balancer_action(decision, record=True)
                    search.update(stage="connecting", count=attempt, total=attempts)
                    snapshot = self.get_status()
                    snapshot["balancer"]["search"] = {
                        **snapshot["balancer"]["search"],
                        "stage": "connecting",
                        "target": label,
                        "attempt": attempt,
                        "attempts": attempts,
                        "fast": fast_connect,
                    }
                    self._committing = (group, snapshot)
                    self._scan = None  # The committed start resets probes, not a user cancellation.
                    self._emit_status()
                res = self.start(node["id"], source=source)
                with self.lock:
                    if res.get("ok"):
                        metric = self._metric(metric_map.get(node["id"], {})) if metric_map else ""
                        suffix = f" ({metric})" if metric and metric != "нет ответа" else ""
                        tag = " · быстрый старт" if fast_connect else ""
                        action = "Горячее переключение" if res.get("hot") else "Подключение"
                        self._balancer_state = "ok"
                        self._set_balancer_action(
                            f"#{search['id']} · {action} → {label}{suffix}{tag} · source={source}",
                            record=True,
                        )
                        if fast_connect:
                            self._schedule_post_fast_check(auto)
                        return True
                    if res.get("cancelled") or cancel_ev.is_set():
                        self._balancer_state = "idle"
                        self._set_balancer_action(f"#{search['id']} · Подключение отменено · по команде пользователя", record=True)
                        return False
                    last_error = str(res.get("error", ""))
                    self._log(f"Balancer · #{search['id']} · Попытка {attempt}/{attempts} ({label}) не удалась: {last_error[:200]}")
            with self.lock:
                self._balancer_state = "degraded"
                self._set_balancer_action(f"#{search['id']} · Ошибка: {last_error[:240]}", record=True)
                reason = "Kill Switch не смог защитить TUN." if last_error.startswith("Kill Switch") else "Ошибка запуска ядра."
                self._report_connect_failure(reason + " Откройте журнал балансера.")
            return False
        finally:
            self._committing = None
            if self._active_cancel is cancel_ev:
                self._active_cancel = None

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
            fast_candidates = (
                self._fast_connect_candidates(
                    scan, auto, settings_now.get("routing_profile") or "ru_direct", relay_id_now,
                )
                if not nid and connect_if_idle else []
            )
            fast_search = self._scan if fast_candidates else None
            fast_source = (
                fast_search["source"]
                if fast_search and fast_search["source"] in ("ui.group", "startup", "recovery")
                else "balancer." + mode
            )
            if fast_candidates and not fast_search:
                self._begin_search(mode, "ui.connect" if force else "watchdog", group, True)
                fast_search = self._scan
            if not fast_candidates and self._scan:
                self._scan.update(stage="search", total=len(scan))
            self._balancer_state = "switching" if fast_candidates else "checking"
            previous_compare = self._last_compare_ts
            compare = self._comparison_due(auto)
            deep = self._deep_check_due or self._consecutive_fails > 0 or (
                mode != "fastest" and time.monotonic() - self._last_deep_ts >= 300)
            if compare and not fast_candidates:
                self._last_compare_ts = time.monotonic()
            if not fast_candidates:
                self._deep_check_due = False
            self._emit_status()

        if fast_candidates and fast_search is not None:
            decision = f"{mode} · быстрый старт · кандидатов {len(fast_candidates)}"
            self._commit_candidates(
                fast_search, fast_candidates, scan, generation, group, fast_source,
                decision, auto, self.last_probe_map, fast_connect=True,
            )
            with self.lock:
                self._emit_status()
            return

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
                if connect_if_idle:
                    self._report_connect_failure("Нет подходящих серверов. Проверьте подписку и журнал балансера.")
            elif nid == best["id"] and self.is_running():
                self._consecutive_fails = 0
                self._balancer_state = "ok"
                self._set_balancer_action(decision + " · остаёмся", record=True)
            elif self.is_running() or connect_if_idle:
                search = self._scan
                source = search["source"] if search["source"] in ("ui.group", "startup", "recovery") else "balancer." + mode
                candidates = [best]
                ranked_rest = [
                    n for n in scan
                    if n["id"] not in (best["id"], nid)
                    and n["id"] in results
                    and not self._is_degraded(results[n["id"]], pick_auto)[0]
                ]
                if mode in ("services", "rotate"):
                    ranked_rest.sort(key=lambda n: (-(results[n["id"]].get("perf_score") or 0), results[n["id"]]["http204_ms"]))
                else:
                    ranked_rest.sort(key=lambda n: self._latency_key(results[n["id"]], n["id"]))
                candidates.extend(ranked_rest[:2])
                commit_args = (search, candidates, scan, generation, group, source, decision, auto, results)
            else:
                commit_args = None
                self._balancer_state = "idle"
            self._emit_status()
        if commit_args:
            self._commit_candidates(*commit_args)
            with self.lock:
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
