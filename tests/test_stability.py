import os
import runpy
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, call, patch

import requests

from core import netprobe
from core.supervisor import Supervisor


def probe(ms=50, **more):
    return {"http204_ms": ms, "http204_ok": True, **more}


class BalancerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch("core.supervisor.CORE_PID_FILE", Path(temp.name) / "core.pid"))
        self.enterContext(patch("core.supervisor.LOGS_DIR", Path(temp.name)))
        self.nodes = [dict(id=i, name=i, engine="sing-box", group="", protocol="") for i in "abcd"]
        self.auto = dict(enabled=True, mode="fastest", cooldown_sec=60)
        store = Mock()
        store.get_nodes.return_value = self.nodes
        store.get_state.return_value = {}
        store.get_settings.return_value = {"auto_switch": self.auto, "sing_box_path": "fake"}
        store.save_settings.side_effect = lambda patch: self.auto.update(patch["auto_switch"])
        self.sup = Supervisor(store)
        self.sup._clash_ready = Mock(return_value=True)
        self.addCleanup(self.close)

    def close(self):
        self.sup.shutdown()
        thread = self.sup._watchdog_thread
        if thread:
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def pick(self, results, current=None, **options):
        return self.sup._pick_candidate(self.nodes, results, options, current)

    def test_watchdog_survives_temporary_profile_read_failure(self):
        sup = self.sup
        sup.store.get_settings.side_effect = [PermissionError(), ValueError(), {"auto_switch": self.auto}]
        sup._log = Mock()
        with patch.object(sup._stop_watchdog, "wait") as retry, \
             patch.object(sup._balancer_wake, "wait", side_effect=lambda _: sup._stop_watchdog.set()):
            sup._watchdog_loop()
        self.assertEqual(retry.call_args_list, [call(5), call(5)])
        self.assertEqual(sup._log.call_count, 2)
        self.assertIn("возобновлены", sup._log.call_args.args[0])

    def test_services_require_success_even_with_missing_data(self):
        for checks in ([], [{"id": "gpt", "ok": False}], [{"id": "gemini", "ok": True}]):
            self.assertIsNone(self.pick({"a": probe(services=checks)}, mode="services", require_services=["gpt"]))
        good = probe(services=[{"id": "gpt", "ok": True}])
        self.assertIsNone(self.pick({"a": good}, mode="services", require_services=[]))
        self.assertEqual(self.pick({"a": good}, mode="services", require_services=["gpt"])["id"], "a")

    def test_rotation_strict_top_three_in_list_order(self):
        self.assertIsNone(self.pick({"a": probe(451)}, mode="rotate"))
        results = {k: probe(perf_score=v) for k, v in zip("abcd", (90, 1, 80, 95))}
        for cur, expected in zip("acd", "cda"):
            self.assertEqual(self.pick(results, cur, mode="rotate")["id"], expected)

    def test_fastest_filters_bad_metrics(self):
        results = dict(a=probe(5, jitter_ms=300), b=probe(8, speed_mbps=.1),
                       c=probe(80), d=probe(60))
        self.assertEqual(self.pick(results)["id"], "d")
        self.assertEqual(self.pick(results, perf_check=False)["id"], "a")

    def online(self):
        self.sup.proc = Mock()
        self.sup.proc.poll.return_value = None
        self.sup.active_node_id = "a"
        self.sup.active_engine = "sing-box"

    @patch("core.supervisor.time.monotonic", return_value=1000)
    def test_game_keeps_light_check_deadline_but_hides_comparison(self, clock):
        self.online()
        self.auto.update(interval_sec=45, compare_interval_sec=300)
        self.sup._last_balance_mono = 990
        self.sup._last_compare_ts = 710
        schedule = self.sup._balancer_schedule
        self.assertEqual(schedule(self.auto, True), dict(check_in_sec=10, compare_in_sec=10))
        self.sup._game_hold = "PathOfExile.exe"
        self.assertEqual(schedule(self.auto, True), dict(check_in_sec=10, compare_in_sec=None))
        self.assertFalse(self.sup._comparison_due(self.auto))
        clock.return_value += 10
        self.assertTrue(self.sup._comparison_due(self.auto))
        self.assertEqual(schedule(self.auto, True), dict(check_in_sec=0, compare_in_sec=None))

    @patch("core.supervisor.time.monotonic", return_value=1000)
    def test_balancer_deadlines_follow_mode_and_activity(self, clock):
        self.online()
        self.sup._last_balance_mono = 990
        self.sup._last_compare_ts = 999
        schedule = self.sup._balancer_schedule
        hidden = dict(check_in_sec=None, compare_in_sec=None)
        self.assertEqual(schedule(self.auto, True), dict(check_in_sec=35, compare_in_sec=299))
        self.assertEqual(schedule(dict(self.auto, mode="rotate"), True), dict(check_in_sec=35, compare_in_sec=None))
        self.assertEqual(schedule(self.auto, False), hidden)
        self.assertEqual(schedule(dict(self.auto, enabled=False), True), hidden)
        self.assertEqual(schedule(dict(self.auto, mode="manual"), True), hidden)
        self.sup._deep_check_due = True
        self.assertEqual(schedule(self.auto, True)["check_in_sec"], 0)
        for state in ("checking", "switching"):
            self.sup._balancer_state = state
            self.assertEqual(schedule(self.auto, True), hidden)

    def tick(self):
        self.sup._balance_once(self.sup._generation, False, False)

    def test_tied_hysteria_reaches_final_and_confirms(self):
        self.online()
        self.nodes.append(dict(id="h", name="Hysteria2", engine="sing-box"))
        self.sup.start = Mock(return_value={"ok": True, "hot": True})
        self.sup._run_probe = Mock(side_effect=[
            dict(a=probe(126), b=probe(104), c=probe(106, jitter_ms=3),
                 d=probe(106, jitter_ms=5), h=probe(106, jitter_ms=1)),
            dict(a=probe(126), b=probe(118), c=probe(108), d=probe(110), h=probe(106)),
            dict(a=probe(126), h=probe(106)),
        ])
        self.sup._balance_once(self.sup._generation, True, False)
        self.assertEqual(self.sup._run_probe.call_args_list[1:], [
            call(list("abhcd"), full_services=False, perf_check=True),
            call(list("ah"), full_services=False, perf_check=False)])
        self.sup.start.assert_called_once_with("h", source="balancer.fastest")
        history = " ".join(e["text"] for e in self.sup._balancer_history)
        for word in ("3 → 4", "Hysteria2", "финал", "подтверждение", "Горячее"):
            self.assertIn(word, history)

    def test_recovered_baseline_prevents_switch(self):
        self.online()
        self.sup.start = Mock()
        self.sup._run_probe = Mock(side_effect=[dict(a=probe(126), b=probe(106)),
                                                dict(a=probe(100), b=probe(106))])
        self.sup._balance_once(self.sup._generation, True, False)
        self.sup.start.assert_not_called()
        self.assertIn("100 мс", self.sup._balancer_last_action)

    def test_missing_paired_baseline_does_not_trigger_switch(self):
        self.online()
        self.sup.start = Mock()
        self.sup._run_probe = Mock(side_effect=[dict(a=probe(320), b=probe(106)), dict(b=probe(106))])
        self.sup._balance_once(self.sup._generation, True, False)
        self.sup.start.assert_not_called()
        self.assertIn("не удался", self.sup._balancer_last_action)

    def test_borderline_confirmation_can_veto(self):
        self.online()
        for answer in (None, {}, {"a": probe(100)}, dict(a=probe(100), b=probe(106)),
                       dict(a=probe(126), b=probe(107)), dict(a=probe(200), b=probe(170))):
            self.sup.start = Mock()
            self.sup._run_probe = Mock(side_effect=[dict(a=probe(126), b=probe(106)),
                                                    dict(a=probe(126), b=probe(106)), answer])
            self.sup._balance_once(self.sup._generation, True, False)
            self.sup.start.assert_not_called()
            self.assertIn("не подтверждено", self.sup._balancer_last_action)

    def test_tie_break_jitter_then_stability_then_stable_id(self):
        results = dict(a=probe(106, jitter_ms=2, stability=dict(success_rate_24h=100)),
                       b=probe(106, jitter_ms=1, stability=dict(success_rate_24h=80)),
                       c=probe(106, jitter_ms=1, stability=dict(success_rate_24h=98)),
                       d=probe(106, jitter_ms=1, stability=dict(success_rate_24h=98)))
        self.nodes.reverse()
        self.assertEqual(self.pick(results)["id"], "c")

    def test_ties_bounded_and_fallback_uses_remaining_nodes(self):
        self.nodes.extend(dict(id=i, name=i, engine="sing-box") for i in "efgh")
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._run_probe = Mock(side_effect=[
            {k: probe(100) for k in "abcdefgh"},
            {k: probe(100, speed_mbps=.1) for k in "abcdef"},
            {"g": probe(100), "h": probe(105)}])
        self.sup._balance_once(self.sup._generation, True, True)
        self.assertEqual([x.args[0] for x in self.sup._run_probe.call_args_list],
                         [list("abcdefgh"), list("abcdef"), list("gh")])
        self.sup.start.assert_called_once_with("g", source="balancer.fastest")

    @patch("core.supervisor.running_game", return_value="PathOfExile.exe")
    def test_game_holds_all_modes_even_on_high_ping(self, game):
        self.online()
        self.sup.start = Mock()
        for mode in ("fastest", "services", "rotate"):
            self.auto.update(mode=mode, game_mode=True, game_processes=["PathOfExile.exe"])
            self.sup._last_compare_ts = self.sup._last_deep_ts = float("-inf")
            self.sup._run_probe = Mock(return_value={"a": probe(600)})
            self.tick()
            self.tick()
            self.assertEqual(self.sup._run_probe.call_args_list,
                             [call(["a"], full_services=False, perf_check=False)] * 2)
            self.assertEqual(self.sup.get_status()["balancer"]["game_hold"], "PathOfExile.exe")
            self.sup.start.assert_not_called()
        game.return_value = None
        self.auto.update(mode="fastest")
        self.sup._run_probe = Mock(return_value={"a": probe(110)})
        self.tick()
        self.assertFalse(self.sup._game_hold)

    @patch("core.supervisor.running_game", side_effect=["", "Game.exe"])
    def test_game_started_during_selection(self, game):
        self.online()
        self.auto.update(game_mode=True, game_processes=["Game.exe"])
        self.sup.start = Mock()
        self.sup._run_probe = Mock(return_value={"a": probe(300), "b": probe(90)})
        self.sup._balance_once(self.sup._generation, True, False)
        self.sup.start.assert_not_called()
        self.assertEqual(self.sup._game_hold, "Game.exe")
        self.sup._run_probe.assert_called_once_with(list("abcd"), full_services=False, perf_check=False)

    @patch("core.supervisor.running_game", return_value="Game.exe")
    def test_game_allows_recovery_after_confirmed_loss(self, game):
        self.online()
        self.auto.update(game_mode=True, game_processes=["Game.exe"], fail_threshold=2, cooldown_sec=0)
        self.sup.start = Mock(return_value={"ok": True})
        failed = {"http204_ok": False, "http204_ms": None}
        self.sup._run_probe = Mock(side_effect=[{"a": failed}, {"a": failed},
                                                {"b": probe(100)}, {"a": failed, "b": probe(100)}])
        self.tick()
        self.sup.start.assert_not_called()
        self.tick()
        self.sup.start.assert_called_once_with("b", source="balancer.fastest")

    def test_game_options(self):
        from core.store import _validate_settings_patch, default_settings
        settings = default_settings()
        self.assertFalse(settings["auto_switch"]["game_mode"])
        self.assertIn("PathOfExile2.exe", settings["auto_switch"]["game_processes"])
        for bad in ([], ["*.exe"], ["game"], ["C:/game.exe"], ["../a.exe"], [123]):
            with self.assertRaises(ValueError):
                _validate_settings_patch(default_settings(), {"auto_switch": dict(game_mode=True, game_processes=bad)})
        saved = _validate_settings_patch(settings, {"auto_switch": dict(game_mode=True, game_processes=[
            "Game.exe", "game.EXE", "Игра 2.exe"])})
        self.assertEqual(saved["auto_switch"]["game_processes"], ["Game.exe", "Игра 2.exe"])

    @patch("core.supervisor.running_game", return_value="PoE.exe")
    @patch("core.supervisor.time.monotonic", return_value=300)
    def test_game_does_not_consume_comparison_or_cause_five_second_probe_loop(self, clock, game):
        self.online()
        self.auto.update(game_mode=True, interval_sec=45, compare_interval_sec=300)
        sup = self.sup
        sup._last_balance_mono = 300
        sup._last_compare_ts = 0
        sup.start = Mock(return_value={"ok":True})
        sup._run_probe = Mock(side_effect=[
            {"a":probe(300)}, {"a":probe(300)}, {"b":probe(90)}, {"a":probe(300),"b":probe(90)}])
        self.tick()
        self.assertEqual(sup._last_compare_ts, 0)
        self.assertTrue(sup.get_status()["balancer"]["compare_after_game"])
        for now in range(305, 345, 5):
            clock.return_value = now
            self.assertIsNone(sup._comparison_wake(self.auto, now))
            self.assertEqual(sup._balancer_schedule(self.auto, True)["check_in_sec"], 345 - now)
        self.assertEqual(sup._run_probe.call_count, 1)
        game.return_value = ""
        clock.return_value = 345
        self.tick()
        sup.start.assert_called_once_with("b", source="balancer.fastest")
        self.assertFalse(sup.get_status()["balancer"]["compare_after_game"])
        self.assertEqual(sup._last_compare_ts, 345)

    @patch("core.supervisor.running_game", side_effect=["", "", "Game.exe"])
    def test_late_game_restores_the_original_deadline(self, game):
        self.online()
        self.auto.update(game_mode=True)
        self.sup._last_compare_ts = 0
        self.sup._run_probe = Mock(return_value={"a":probe(300), "b":probe(80)})
        self.sup.start = Mock()
        with patch("core.supervisor.time.monotonic", return_value=500):
            self.tick()
            self.assertTrue(self.sup._comparison_due(self.auto))
            self.assertEqual(self.sup._game_hold, "Game.exe")
        self.sup.start.assert_not_called()
        self.assertTrue(self.sup._run_probe.call_args.kwargs["perf_check"])

    def test_saving_unchanged_parameters_keeps_active_scan(self):
        self.online()
        self.sup._begin_search("fastest", "ui.check")
        generation = self.sup._generation
        self.sup.save_settings({"auto_switch": {"cooldown_sec":60}})
        self.assertEqual(self.sup._generation, generation)
        self.assertEqual(self.sup._scan["source"], "ui.check")

    @unittest.skipUnless(os.name == "nt", "Windows process snapshot")
    def test_windows_process_name_detection(self):
        from core.platform import running_game
        import sys
        name = Path(sys.executable).name
        self.assertEqual(running_game([name.upper()]).lower(), name.lower())
        self.assertIsNone(running_game(["ga4i-no-such-game-2.13.3.exe"]))

    @patch("core.supervisor.time.monotonic", return_value=300)
    def test_billy_retries_an_interrupted_comparison_on_the_next_health_check(self, clock):
        self.online()
        self.auto.update(interval_sec=45, compare_interval_sec=300)
        sup = self.sup
        samples = [{"a":probe(300)}, {"b":probe(80)}, {"a":probe(300), "b":probe(80)}]
        for stage in range(len(samples)):
            with self.subTest(stage=stage):
                clock.return_value = 300
                sup._last_balance_mono = 300
                sup._last_compare_ts = 0
                sup.start = Mock(return_value={"ok":True})
                sup._run_probe = Mock(side_effect=samples[:stage] + [None] + samples)
                self.tick()
                sup.start.assert_not_called()
                self.assertEqual(sup._consecutive_fails, 0)
                self.assertEqual(sup._last_compare_ts, 0)
                self.assertIn("Служба замеров", sup._balancer_last_action)
                self.assertIsNone(sup._scan)
                for now in range(305, 345, 5):
                    clock.return_value = now
                    self.assertEqual(sup._balancer_schedule(self.auto, True),
                                     dict(check_in_sec=345-now, compare_in_sec=345-now))
                clock.return_value = 345
                self.tick()
                sup.start.assert_called_once_with("b", source="balancer.fastest")
                self.assertEqual(sup._last_compare_ts, 345)

    @patch("core.supervisor.time.monotonic", return_value=300)
    def test_warning_on_the_deadline_does_not_skip_the_next_comparison(self, clock):
        self.online()
        self.auto.update(interval_sec=45, compare_interval_sec=300, fail_threshold=2)
        sup = self.sup
        sup._last_balance_mono = 300
        sup._last_compare_ts = 0
        sup.start = Mock(return_value={"ok":True})
        sup._run_probe = Mock(side_effect=[{"a":probe(510)}, {"a":probe(300)}, {"b":probe(80)},
                                           {"a":probe(300), "b":probe(80)}])
        self.tick()
        sup.start.assert_not_called()
        self.assertEqual(sup._consecutive_fails, 1)
        self.assertEqual(sup._comparison_wake(self.auto, 305), 40)
        clock.return_value = 345
        self.tick()
        sup.start.assert_called_once_with("b", source="balancer.fastest")

    @patch("core.supervisor.time.monotonic", return_value=300)
    def test_empty_probe_response_is_not_a_server_outage_and_failed_confirmation_can_retry(self, clock):
        self.online()
        self.auto.update(interval_sec=45, compare_interval_sec=300)
        sup = self.sup
        sup._last_balance_mono = 300
        sup._last_compare_ts = 0
        sup.start = Mock()
        sup.external_probe_fn = Mock(return_value={"ok":True, "results":{}})
        self.tick()
        self.assertEqual(sup._consecutive_fails, 0)
        self.assertEqual(sup._comparison_wake(self.auto, 305), 40)
        clock.return_value = 345
        sup._run_probe = Mock(side_effect=[{"a":probe(126)}, {"b":probe(106)},
                                           {"a":probe(126), "b":probe(106)}, None])
        self.tick()
        sup.start.assert_not_called()
        self.assertIn("не подтверждено", sup._balancer_last_action)
        self.assertEqual(sup._comparison_wake(self.auto, 350), 40)
        sup._session_id = "new"
        sup._generation += 1
        sup._last_compare_ts = 349
        sup._probe_unavailable(sup._generation - 1, 0)
        self.assertEqual(sup._last_compare_ts, 349)

    def test_compare_healthy_nodes_only_on_deadline(self):
        self.online()
        self.auto.update(compare_interval_sec=300)
        self.sup._last_compare_ts = self.sup._last_deep_ts = 0
        self.sup.start = Mock(return_value={"ok": True, "hot": True})
        self.sup._run_probe = Mock(side_effect=[
            {"a": probe(380)}, {"a": probe(380)},
            {"b": probe(90), "c": probe(109), "d": probe(180)},
            {"a": probe(380), "b": probe(90), "c": probe(109), "d": probe(180)},
        ])
        with patch("core.supervisor.time.monotonic", return_value=299) as clock:
            self.tick()
            self.sup.start.assert_not_called()
            clock.return_value = 300
            self.tick()
        light = call(["a"], full_services=False, perf_check=False)
        self.assertEqual(self.sup._run_probe.call_args_list, [
            light, light, call(list("bcd"), full_services=False, perf_check=False),
            call(list("abcd"), full_services=False, perf_check=True)])
        self.sup.start.assert_called_once_with("b", source="balancer.fastest")
        recent = " ".join(entry["text"] for entry in self.sup._balancer_history)
        for word in ("380", "90", "290", "76.3%", "Горячее"):
            self.assertIn(word, recent)

    def test_mark_pauses_and_fighters_respect_explicit_disable(self):
        self.sup._ensure_watchdog = Mock()
        from core.store import _validate_settings_patch, default_settings
        settings = default_settings()
        self.sup.store.get_settings.side_effect = lambda: settings
        def persist(delta):
            settings.update(_validate_settings_patch(settings, delta))
        self.sup.store.save_settings.side_effect = persist
        for mode in ("fastest", "services", "rotate"):
            self.assertFalse(self.sup.set_balancer_mode("manual")["settings"]["enabled"])
            self.assertTrue(self.sup.set_balancer_mode(mode)["settings"]["enabled"])
        self.sup.save_settings({"auto_switch": {"enabled": False}})
        for mode in ("manual", "fastest", "services", "rotate"):
            self.assertFalse(self.sup.set_balancer_mode(mode)["settings"]["enabled"])
        self.sup.save_settings({"auto_switch": {"enabled": True}})
        self.assertTrue(self.sup.set_balancer_mode("fastest")["settings"]["enabled"])
        self.assertFalse(self.sup._balancer_force)
        self.assertFalse(self.sup._balancer_connect_if_idle)

    def test_quick_probe_does_not_rank_by_cached_speed(self):
        with patch("core.rpc.get_or_create_token", return_value="test"), \
             patch("core.store.Store", return_value=self.sup.store), \
             patch("core.supervisor.Supervisor", return_value=self.sup):
            daemon = runpy.run_path(str(Path(__file__).resolve().parents[1] / "daemon.py"))
        self.sup.last_probe_map["a"] = probe(120, perf_ok=True, speed_mbps=.1,
                                            services=[{"ok": True, "ms": 462}], service_avg_ms=462)
        response = dict(ok=True, results={"a": probe(100)})
        with patch.dict(daemon["run_probe_via_service"].__globals__, {
                "api_request": Mock(return_value=response), "is_service_up": Mock(return_value=True)}):
            current = self.sup._run_probe(["a"], full_services=False, perf_check=False)["a"]
        self.assertNotIn("speed_mbps", current)
        self.assertFalse(self.sup._is_degraded(current, self.auto)[0])
        self.assertEqual(self.sup.last_probe_map["a"]["speed_mbps"], .1)
        self.assertEqual(self.sup.last_probe_map["a"]["service_avg_ms"], 462)

    def test_compare_interval_validation(self):
        from core.store import _validate_settings_patch, default_settings
        self.assertEqual(default_settings()["auto_switch"]["compare_interval_sec"], 300)
        for value in (59, 3601, True):
            with self.assertRaises(ValueError):
                _validate_settings_patch(default_settings(), {"auto_switch": {"compare_interval_sec": value}})

    def test_hysteresis_thresholds_and_no_repeat(self):
        self.online()
        self.auto.update(compare_interval_sec=60, perf_check=False)
        for cur, other, switch in [(200, 170, False), (100, 81, False), (100, 80, True), (100, 106, False)]:
            with self.subTest(cur=cur, other=other):
                self.sup._last_compare_ts = 0
                self.sup.start = Mock(return_value={"ok": True})
                pair = dict(a=probe(cur), b=probe(other))
                self.sup._run_probe = Mock(side_effect=[
                    {"a": probe(cur)}, {"b": probe(other)}, pair, *([pair] if switch else []), {"a": probe(cur)}])
                with patch("core.supervisor.time.monotonic", return_value=60):
                    self.tick()
                    self.tick()
                self.assertEqual(self.sup.start.called, switch)
                self.assertEqual(self.sup._run_probe.call_count, 5 if switch else 4)
                if not switch:
                    self.assertIn("остаёмся", self.sup._balancer_history[-1]["text"])

    def test_fastest_comparison_respects_cooldown(self):
        self.online()
        self.auto.update(compare_interval_sec=60, cooldown_sec=150, perf_check=False)
        self.sup._last_compare_ts = self.sup._last_switch_ts = 0
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._run_probe = Mock(side_effect=[{"a": probe(300)}, {"a": probe(300)}, {"b": probe(90)}, dict(a=probe(300), b=probe(90))])
        with patch("core.supervisor.time.monotonic", return_value=60) as clock:
            self.tick()
            self.sup.start.assert_not_called()
            self.assertIn("90 с", self.sup._balancer_last_action)
            clock.return_value = 150
            self.tick()
            self.sup.start.assert_called_once_with("b", source="balancer.fastest")

    def test_degradation_searches_before_timer(self):
        self.online()
        self.auto.update(perf_check=False, fail_threshold=2, compare_interval_sec=3600)
        self.sup._last_compare_ts = 0
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._run_probe = Mock(side_effect=[{"a": probe(480)}, {"a": probe(490)}, {"b": probe(90)}, dict(a=probe(490), b=probe(90))])
        with patch("core.supervisor.time.monotonic", return_value=45):
            self.tick()
            self.sup.start.assert_not_called()
            self.tick()
        self.sup.start.assert_called_once_with("b", source="balancer.fastest")

    def test_ping_and_service_average_are_separate(self):
        checks = [dict(ms=x, ok=True) for x in (716, 454, 233, 314, 594)]
        with patch.object(netprobe, "_http_204_test", return_value=dict(ok=True, ms=100, jitter_ms=1, reason="OK")), \
             patch.object(netprobe, "_check_single_service", side_effect=checks):
            result = netprobe._probe_on_http_port(1, [{}] * 5, 5, True)
        self.assertEqual(result["http204_ms"], 100)
        self.assertEqual(result["service_avg_ms"], 462)
        self.assertIn("HTTP 204: 100", result["summary"])
        self.assertNotIn("Пинг 462", result["summary"])

    def test_rotation_waits_for_cooldown(self):
        self.online()
        self.auto["mode"] = "rotate"
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._run_probe = Mock(return_value={"a": probe(), "b": probe()})
        self.sup._last_switch_ts = 10
        with patch("core.supervisor.time.monotonic", return_value=69):
            self.tick()
        self.sup.start.assert_not_called()
        with patch("core.supervisor.time.monotonic", return_value=70):
            self.tick()
        self.sup.start.assert_called_once_with("b", source="balancer.rotate")

    def test_fail_threshold_and_no_eligible_server(self):
        self.online()
        self.auto.update(cooldown_sec=0, fail_threshold=2, mode="services")
        self.sup._last_deep_ts = float("-inf")
        self.sup.start = Mock()
        self.sup._run_probe = Mock(return_value={"a": probe(), "b": probe()})
        self.tick()
        self.assertEqual(self.sup._run_probe.call_count, 1)
        self.tick()
        self.assertEqual(self.sup._run_probe.call_count, 4)
        self.sup.start.assert_not_called()
        self.assertTrue(self.sup.is_running())
        self.assertEqual(self.sup._balancer_state, "degraded")

    def test_healthy_ticks_are_light_until_five_minutes(self):
        self.online()
        self.sup._last_deep_ts = self.sup._last_switch_ts = 0
        self.auto.update(mode="services", require_services=["gpt"])
        self.sup._run_probe = Mock(return_value={"a": probe(services=[{"id": "gpt", "ok": True}])})
        with patch("core.supervisor.time.monotonic", return_value=45) as clock:
            self.tick()
            self.assertEqual(self.sup._balancer_state, "ok")
            clock.return_value = 300
            self.tick()
            clock.return_value = 345
            self.tick()
        light = call(["a"], full_services=False, perf_check=False)
        self.assertEqual(self.sup._run_probe.call_args_list, [
            light, call(["a"], full_services=True, perf_check=True), light,
        ])

    def test_first_rotation_when_system_just_booted(self):
        self.online()
        self.auto.update(mode="rotate", perf_check=False)
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._run_probe = Mock(return_value={"a": probe(), "b": probe()})
        with patch("core.supervisor.time.monotonic", return_value=2):
            self.tick()
        self.sup.start.assert_called_once_with("b", source="balancer.rotate")
        for sample in self.sup._run_probe.call_args_list:
            self.assertFalse(sample.kwargs["perf_check"])

    def test_service_scan_tries_next_batch_only_if_needed(self):
        self.auto.update(mode="services", require_services=["gpt"])
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._run_probe = Mock(side_effect=[
            {k: probe(i) for i, k in enumerate("cbda", 1)},
            {k: probe() for k in "cbd"},
            {"a": probe(services=[{"id":"gpt", "ok":True}])},
        ])
        self.sup._balance_once(self.sup._generation, True, True)
        self.assertEqual(self.sup._run_probe.call_args_list[1:], [
            call(list("cbd"), full_services=True, perf_check=True),
            call(["a"], full_services=True, perf_check=True),
        ])
        self.sup.start.assert_called_once_with("a", source="balancer.services")

    def test_stop_during_probe_cancels_idle_connect(self):
        self.sup.start = Mock()
        def stop(*args, **kwargs):
            self.sup.stop()
            return {"a": probe()}
        self.sup._run_probe = stop
        self.sup._balance_once(self.sup._generation, True, True)
        self.sup.start.assert_not_called()
        self.assertEqual(self.sup._balancer_state, "idle")

    def test_disable_while_scanning(self):
        self.online()
        self.sup.start = Mock()
        def disable(*args, **kwargs):
            self.sup.save_settings({"auto_switch": {"enabled": False}})
            return {"b": probe()}
        self.sup._run_probe = disable
        self.sup._balance_once(self.sup._generation, True, True)
        self.sup.start.assert_not_called()

    def queue_search(self, **kwargs):
        self.sup._ensure_watchdog = Mock()
        res = self.sup.trigger_balancer(connect_if_idle=True, **kwargs)
        self.assertTrue(res["ok"])
        self.sup._balancer_force = self.sup._balancer_connect_if_idle = False
        return res["status"]["balancer"]["search"]["id"]

    def test_repeated_connect_during_both_rounds_keeps_result(self):
        sup = self.sup
        sup._ensure_watchdog = Mock()
        def connect():
            return sup.set_balancer_mode("fastest", enabled=True, trigger=True)
        search = connect()["status"]["balancer"]["search"]
        generation = sup._generation
        self.assertTrue(connect()["duplicate"])
        sup._balancer_force = sup._balancer_connect_if_idle = False
        stages = []
        def measure(ids, **options):
            with patch("core.supervisor.time.monotonic", return_value=108 if stages else 103):
                reply = connect()
            self.assertTrue(reply["duplicate"])
            self.assertEqual(sup._generation, generation)
            progress = reply["status"]["balancer"]["search"]
            self.assertEqual(progress["id"], search["id"])
            stages.append(progress["stage"])
            return {"a": probe(90), "b": probe(70)}
        def commit(node, *, source):
            current = sup.poll_status()["balancer"]["search"]
            self.assertEqual((current["stage"], current["target"]), ("connecting", "b"))
            self.assertTrue(connect()["duplicate"])
            return {"ok": True}
        sup._run_probe = Mock(side_effect=measure)
        sup.start = Mock(side_effect=commit)
        sup._balance_once(generation, True, True)
        self.assertEqual(stages, ["search", "final"])
        sup.store.save_settings.assert_called_once()
        sup.start.assert_called_once_with("b", source="balancer.fastest")
        self.assertIsNone(sup.poll_status()["balancer"]["search"])
        self.assertFalse(sup._balancer_force)
        log = sup.log_file.read_text(encoding="utf-8")
        for part in ("#1 · Начат поиск", "Повторный запуск", "Билли · финал", "source=balancer.fastest"):
            self.assertIn(part, log)
        self.assertNotIn("Поиск отменён", log)

    def test_cancel_during_final_rejects_late_samples_and_stale_cancel(self):
        sup = self.sup
        sid = self.queue_search()
        sup.start = Mock()
        def measure(ids, **options):
            if options["perf_check"]:
                self.assertFalse(sup.cancel_search(True)["ok"])
                self.assertTrue(sup.cancel_search(sid)["ok"])
                self.assertFalse(sup._balancer_force)
                self.queue_search()
                self.assertFalse(sup.cancel_search(sid)["ok"])
            return {"a": probe()}
        sup._run_probe = measure
        sup._balance_once(sup._generation, True, True)
        sup.start.assert_not_called()
        self.assertEqual(sup.get_status()["balancer"]["search"]["id"], sid + 1)
        self.assertIn("По команде пользователя", sup.log_file.read_text(encoding="utf-8"))
        self.assertTrue(self.auto["enabled"])

    def test_fighter_change_during_final_invalidates_search(self):
        self.queue_search()
        def measure(ids, **options):
            if options["perf_check"]:
                self.sup.set_balancer_mode("rotate")
            return {"a": probe()}
        self.sup._run_probe = measure
        self.sup.start = Mock()
        self.sup._balance_once(self.sup._generation, True, True)
        self.sup.start.assert_not_called()
        self.assertEqual(self.auto["mode"], "rotate")
        self.assertIn("Смена режима · rotate", self.sup.log_file.read_text(encoding="utf-8"))

    def test_manual_server_during_final_wins(self):
        sup = self.sup
        self.queue_search()
        self.enterContext(patch("core.supervisor.detect_physical_interface", return_value={}))
        self.enterContext(patch("core.supervisor.build_singbox_config", return_value=({}, {})))
        self.enterContext(patch("core.supervisor.write_runtime_json", return_value="fake.json"))
        self.enterContext(patch("core.supervisor.time.sleep"))
        popen = self.enterContext(patch("core.supervisor.subprocess.Popen"))
        popen.return_value.poll.return_value = None
        sup.validate_config = Mock(return_value=(True, ""))
        def measure(ids, **options):
            if options["perf_check"]:
                self.assertTrue(sup.start("d", tun_mode=False, source="ui.server")["ok"])
            return {"a": probe()}
        sup._run_probe = measure
        sup._balance_once(sup._generation, True, True)
        self.assertEqual(sup.active_node_id, "d")
        self.assertEqual(sup.get_status()["connection_source"], "ui.server")
        sup.sb_tag_map = {"b": "test"}
        sup._clash_switch = Mock(return_value=True)
        self.assertTrue(sup.start("b", tun_mode=False, source="balancer.rotate")["hot"])
        self.assertEqual(sup.get_status()["connection_source"], "balancer.rotate")
        sup.stop()
        self.assertEqual(sup.get_status()["connection_source"], "")
        log = sup.log_file.read_text(encoding="utf-8")
        self.assertIn("Поиск отменён · Прямое подключение · ui.server", log)
        self.assertIn("source=ui.server", log)
        self.assertNotIn("source=balancer.fastest", log)

    def test_search_log_redacts_links_identifiers_and_secrets(self):
        self.queue_search()
        self.sup._set_balancer_action("https://example.test/abc token=abc "
                                      "c6f17be9-3421-4cca-94f1-952d68dd5be1", record=True)
        for text in (self.sup.log_file.read_text(encoding="utf-8"), self.sup._balancer_history[-1]["text"]):
            self.assertNotIn("abc", text)
            self.assertNotIn("c6f17be9", text)
            self.assertIn("#1", text)

    def test_group_one_shot_uses_fresh_final_and_keeps_manual_settings(self):
        self.auto.update(mode="manual", enabled=False)
        self.nodes[1]["group"] = self.nodes[2]["group"] = "Private group"
        self.assertFalse(self.sup.trigger_balancer(group="missing")["ok"])
        self.queue_search(group="Private group")
        self.assertTrue(self.sup.trigger_balancer(group="Private group", connect_if_idle=True)["duplicate"])
        self.sup._run_probe = Mock(side_effect=[
            {"b": probe(70), "c": probe(90)}, {"b": probe(120), "c": probe(80)}])
        self.sup.start = Mock(return_value={"ok": True})
        self.sup._balance_once(self.sup._generation, True, True)
        self.assertEqual(self.sup._run_probe.call_args_list, [
            call(["b", "c"], full_services=False, perf_check=False),
            call(["b", "c"], full_services=False, perf_check=True)])
        self.sup.start.assert_called_once_with("c", source="ui.group")
        self.sup.store.save_settings.assert_not_called()
        self.assertNotIn("Private group", self.sup.log_file.read_text(encoding="utf-8"))

    @patch("core.supervisor.running_game", return_value="PathOfExileSteam.exe")
    def test_group_search_keeps_live_game_connection(self, game):
        self.online()
        self.auto.update(game_mode=True, game_processes=["PathOfExileSteam.exe"])
        self.nodes[2]["group"] = "Other"
        self.queue_search(group="Other")
        self.sup.start = Mock()
        self.sup._run_probe = Mock(return_value={"a": probe(110)})
        self.sup._balance_once(self.sup._generation, True, True)
        self.sup._run_probe.assert_called_once_with(["a"], full_services=False, perf_check=False)
        self.sup.start.assert_not_called()
        self.assertTrue(self.sup._game_hold)
        self.assertIsNone(self.sup.get_status()["balancer"]["search"])

    def isolated_client(self):
        # Load the real handler without reading tokens or touching any running core.
        with patch("core.rpc.get_or_create_token", return_value="test"), \
             patch("core.store.LOGS_DIR", self.sup.log_file.parent), \
             patch("core.store.Store", return_value=self.sup.store), \
             patch("core.supervisor.Supervisor", return_value=self.sup):
            handler = runpy.run_path(str(Path(__file__).resolve().parents[1] / "daemon.py"))["DaemonHandler"]
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        client = self.enterContext(requests.Session())
        client.trust_env = False
        client.headers.update({"Authorization": "Bearer test"})
        return client, f"http://127.0.0.1:{server.server_port}/api"

    @unittest.skipUnless(os.name == "nt", "Windows window ownership")
    def test_poe2_label_requires_matching_window_pid(self):
        from core.platform import _game_label
        exe = "PathOfExileSteam.exe"
        with patch("core.platform.ctypes.WinDLL") as dll:
            user = dll.return_value
            user.FindWindowW.side_effect = lambda cls, title: 100 if title == "Path of Exile 2" else 0
            def owner(hwnd, out):
                out._obj.value = 42
                return 1
            user.GetWindowThreadProcessId.side_effect = owner
            self.assertEqual(_game_label(exe, 42), "Path of Exile 2 (PathOfExileSteam.exe)")
            self.assertEqual(_game_label(exe, 15), exe)
            user.FindWindowW.side_effect = OSError()
            self.assertEqual(_game_label(exe, 42), exe)

    def test_journal_filters_are_bounded_and_only_accept_known_sections(self):
        client, api = self.isolated_client()
        self.sup._log("Connect · source=ui.server")
        self.sup._log("Balancer · Билли · финал · 90 мс")
        self.sup._log("Новая подписка")
        log = self.sup.log_file.with_name("update.log")
        log.write_text("старый\n" * 155 + r"C:\Users\Fake Name\app Bearer private-key" +
                       "\nОбновление 2.13.9\n", encoding="utf-8")
        general = client.get(api + "/logs", timeout=2).json()["logs"]
        self.assertEqual(len(general), 3)
        picks = client.get(api + "/logs?view=balancer", timeout=2).json()["logs"]
        self.assertEqual(picks, general[:2])
        installs = client.get(api + "/logs?view=updates", timeout=2).json()["logs"]
        self.assertEqual(len(installs), 150)
        self.assertEqual(installs[-1], "Обновление 2.13.9")
        self.assertNotIn("Fake Name", installs[-2])
        self.assertNotIn("private-key", installs[-2])
        self.assertEqual(client.get(api + "/logs?view=other", timeout=2).status_code, 400)

    def test_verified_download_logs_game_and_status_follows_exit(self):
        from core import updates
        self.auto.update(enabled=False, game_mode=False)
        logged = threading.Event()
        self.sup.on_event = lambda event: logged.set() if event["type"] == "log" else None
        def download(*args, **kwargs):
            updates._set_progress(state="ready", path="test.zip", version="99.0.0", sha256="fake")
            return {"verified": True, "version": "99.0.0"}
        with patch.dict(updates._progress, state="idle"), \
             patch.object(updates, "download_and_verify_update", side_effect=download), \
             patch("core.platform.running_game", return_value="PathOfExileSteam.exe") as game, \
             patch("core.rpc.is_service_up", return_value=True), \
             patch.object(updates, "install_update_and_restart") as install:
            client, api = self.isolated_client()
            self.assertTrue(client.post(api + "/update/download", json={}, timeout=2).json()["started"])
            self.assertTrue(logged.wait(2))
            def guardian():
                return client.get(api + "/status", timeout=2).json()["guardian"]
            state = guardian()
            self.assertEqual(state["game"], "PathOfExileSteam.exe")
            self.assertEqual(state["ready_version"], "99.0.0")
            self.assertNotIn("path", state)
            self.assertIn("отложена", state["reason"])
            game.return_value = None
            self.assertEqual(guardian(), {"game": "", "reason": "", "ready_version": "99.0.0"})
            self.assertEqual(self.sup.log_file.read_text(encoding="utf-8").count("PathOfExileSteam.exe"), 1)
            entries = client.get(api + "/logs?view=updates", timeout=2).json()["logs"]
            self.assertIn("ZIP скачан · SHA-256 OK", entries[-1])
            self.assertIn("PathOfExileSteam.exe", entries[-1])
            install.assert_not_called()

    def test_game_blocks_update_even_with_balancer_off(self):
        from core import updates
        self.auto.update(enabled=False, game_mode=False)
        ready = dict(state="ready", path="test.zip", sha256="fake", version="99.0.0")
        with patch.dict(updates._progress, ready), patch.object(updates, "_extract") as extract, \
             patch("core.platform.running_game", return_value="PathOfExileSteam.exe") as game:
            client, api = self.isolated_client()
            res = client.post(api + "/update/apply", json={}, timeout=2).json()
            self.assertTrue(res["deferred"])
            self.assertFalse(res["ok"])
            self.assertIn("PathOfExileSteam.exe", game.call_args.args[0])
            self.assertEqual(updates.get_update_progress()["state"], "ready")
            extract.assert_not_called()
            self.assertFalse(self.sup._stop_watchdog.is_set())
            self.assertIn("PathOfExileSteam.exe", self.sup.log_file.read_text(encoding="utf-8"))

    def test_update_check_rechecks_custom_game_and_process_errors(self):
        from core import updates
        self.auto.update(enabled=False, game_mode=True, game_processes=["AnotherGame.exe"])
        info = {"ok": True, "available": True}
        with patch.object(updates, "check_for_update", return_value=info), \
             patch("core.platform.running_game", side_effect=["AnotherGame.exe", None, OSError()]) as game, \
             patch.dict(updates._progress, state="ready", path="test.zip", sha256="fake"), \
             patch.object(updates, "_extract") as extract:
            client, api = self.isolated_client()
            self.assertTrue(client.get(api + "/update", timeout=2).json()["download_only"])
            self.assertIn("AnotherGame.exe", game.call_args.args[0])
            self.assertFalse(client.get(api + "/update", timeout=2).json()["download_only"])
            self.assertNotIn("download_only", info)
            result = client.post(api + "/update/apply", json={}, timeout=2).json()
            self.assertTrue(result["deferred"])
            self.assertEqual(updates.get_update_progress()["state"], "ready")
            extract.assert_not_called()

    def test_game_launch_during_staging_blocks_handoff_and_allows_retry(self):
        from core import updates
        with tempfile.TemporaryDirectory() as tmp, patch.dict(updates._progress, state="ready", version="99.0.0"), \
             patch.object(updates, "_extract") as extract, patch.object(updates.subprocess, "Popen") as spawn:
            root = Path(tmp)
            archive = root / "test.zip"
            archive.touch()
            def stage(*args, **kwargs):
                path = root / ("stage" + str(spawn.call_count))
                path.mkdir()
                (path / "ready").touch()
                return path
            extract.return_value = root / "test"
            spawn.return_value.poll.return_value = None
            with patch.object(updates.tempfile, "mkdtemp", side_effect=stage):
                hold = Mock(side_effect=["", "Game.exe", "", ""])
                def apply():
                    return updates.install_update_and_restart(archive, "fake", downloads_dir=root, hold_reason=hold)
                self.assertTrue(apply()["deferred"])
                self.assertFalse((root / "stage0" / "go").exists())
                spawn.return_value.terminate.assert_called_once()
                self.assertTrue(apply()["restarting"])
                self.assertTrue((root / "stage1" / "go").exists())

    def test_group_cancel_and_connection_source_via_http(self):
        self.sup._ensure_watchdog = Mock()
        client, api = self.isolated_client()
        def post(path, **body):
            return client.post(api + path, json=body, timeout=2).json()
        self.assertFalse(post("/balancer/group", group="")["ok"])
        result = post("/balancer/group", group="Imported")
        sid = result["status"]["balancer"]["search"]["id"]
        self.assertTrue(post("/balancer/group", group="Imported")["duplicate"])
        self.assertTrue(post("/balancer/cancel", id=sid)["ok"])
        self.assertFalse(post("/balancer/cancel", id=sid)["ok"])
        self.sup.start = Mock(return_value={"ok": True})
        self.assertTrue(post("/toggle", source="tray")["ok"])
        self.sup.start.assert_called_once_with(None, source="tray")
        self.assertTrue(post("/connect", node_id="a", source="ui.server")["ok"])
        self.sup.start.assert_called_with("a", source="ui.server")
        self.assertTrue(post("/connect", node_id="b", source="untrusted")["ok"])
        self.sup.start.assert_called_with("b", source="api")

    def test_http_repeat_while_watchdog_is_in_final(self):
        client, api = self.isolated_client()
        final, resume, done = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        def measure(ids, **options):
            if options["perf_check"]:
                final.set()
                if not resume.wait(5):
                    return None
            return {"a": probe(81), "b": probe(65)}
        self.sup._run_probe = Mock(side_effect=measure)
        self.sup.start = Mock(side_effect=lambda node, **kwargs: done.set() or {"ok": True})
        def click():
            return client.post(api + "/balancer/mode", timeout=2, json={
                "mode": "fastest", "enabled": True, "trigger": True}).json()
        first = click()["status"]["balancer"]["search"]
        self.assertTrue(final.wait(2))
        try:
            for _ in range(2):
                response = click()
                self.assertTrue(response["duplicate"])
                search = response["status"]["balancer"]["search"]
                self.assertEqual((search["id"], search["stage"]), (first["id"], "final"))
        finally:
            resume.set()
        self.assertTrue(done.wait(2))
        self.sup.start.assert_called_once_with("b", source="balancer.fastest")
        self.assertEqual(self.sup._run_probe.call_count, 2)

    def test_quick_connect_via_http(self):
        done = threading.Event()
        self.sup._run_probe = Mock(return_value={"a": probe(90), "b": probe(40)})
        self.sup.start = Mock(side_effect=lambda node, **kwargs: done.set() or {"ok": True})
        client, api = self.isolated_client()
        url = api + "/balancer/mode"
        response = client.post(url, headers={"Authorization": "Bearer test"},
                               json={"mode": "fastest", "enabled": True, "trigger": True}, timeout=2)
        self.assertTrue(response.json()["ok"])
        self.assertTrue(done.wait(2))
        self.sup.start.assert_called_once_with("b", source="balancer.fastest")
        self.assertEqual(self.sup._run_probe.call_args_list, [
            call(list("abcd"), full_services=False, perf_check=False),
            call(["b", "a"], full_services=False, perf_check=True),
        ])

    def test_watchdog_survives_cold_restart_and_reads_new_mode(self):
        sup = self.sup
        self.enterContext(patch("core.supervisor.detect_physical_interface", return_value={}))
        self.enterContext(patch("core.supervisor.build_singbox_config", return_value=({}, {})))
        self.enterContext(patch("core.supervisor.write_runtime_json", return_value="fake.json"))
        self.enterContext(patch("core.supervisor.time.sleep"))
        popen = self.enterContext(patch("core.supervisor.subprocess.Popen"))
        popen.return_value.poll.return_value = None
        sup.validate_config = Mock(return_value=(True, ""))
        sup.start_background_balancer()
        thread = sup._watchdog_thread
        self.assertTrue(sup.start("a", tun_mode=False)["ok"])
        import subprocess
        self.assertEqual(popen.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(popen.call_args.kwargs["stderr"], subprocess.STDOUT)
        sup.stop()
        done = threading.Event()
        sup.start = Mock(side_effect=lambda node, **kwargs: done.set() or {"ok": True})
        sup._run_probe = Mock(return_value={"a": probe(), "b": probe(services=[{"id":"gpt","ok":True}])})
        self.auto["require_services"] = ["gpt"]
        sup.set_balancer_mode("services", enabled=True, trigger=True)
        self.assertTrue(done.wait(2))
        sup.start.assert_called_once_with("b", source="balancer.services")
        self.assertIs(sup._watchdog_thread, thread)
        self.assertTrue(thread.is_alive())


class PerformanceTests(unittest.TestCase):
    def test_ttfb_reaches_score_and_missing_measurement_keeps_baseline(self):
        with patch.object(netprobe, "_http_204_test", return_value={"ok": True, "ms": 80, "reason": "OK"}), \
             patch.object(netprobe, "_perf_test") as perf:
            scores = []
            for ttfb in (None, 100, 900):
                perf.return_value = {"ttfb_ms": ttfb, "speed_mbps": 15}
                scores.append(netprobe._probe_on_http_port(1, [], 1, False, True)["perf_score"])
            self.assertEqual(scores[0], 100)
            self.assertGreater(scores[1], scores[2])


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class PortableTests(unittest.TestCase):
    def test_token_is_only_in_child_environment(self):
        from launcher import gui_environment
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)
            previous = os.environ.get("GA4I_TOKEN")
            (data / "api_token.txt").write_text("per-installation")
            self.assertEqual(gui_environment(data)["GA4I_TOKEN"], "per-installation")
            self.assertEqual(os.environ.get("GA4I_TOKEN"), previous)
            self.assertEqual([p.name for p in data.iterdir()], ["api_token.txt"])

    def test_preferences_are_local_and_validated(self):
        from core import store
        with tempfile.TemporaryDirectory() as root, patch.object(store, "ensure_dirs"):
            for fighter in (0, 2):
                directory = Path(root) / str(fighter)
                directory.mkdir()
                with patch.object(store, "DATA_DIR", directory):
                    current = store.Store()
                    self.assertEqual(current.get_prefs()["fighter"], 0)
                    current.save_prefs(dict(fighter=fighter, sound=False, linked=True))
                    with self.assertRaises(ValueError):
                        current.save_prefs(dict(fighter=4, sound=True, linked=True))
                    self.assertEqual(current.get_prefs()["fighter"], fighter)
