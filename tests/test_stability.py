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
        self.addCleanup(self.close)

    def close(self):
        self.sup.shutdown()
        thread = self.sup._watchdog_thread
        if thread:
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def pick(self, results, current=None, **options):
        return self.sup._pick_candidate(self.nodes, results, options, current)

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
        self.sup.start.assert_called_once_with("h")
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
        self.sup.start.assert_called_once_with("g")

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
        self.sup.start.assert_called_once_with("b")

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

    @unittest.skipUnless(os.name == "nt", "Windows process snapshot")
    def test_windows_process_name_detection(self):
        from core.platform import running_game
        import sys
        name = Path(sys.executable).name
        self.assertEqual(running_game([name.upper()]).lower(), name.lower())
        self.assertIsNone(running_game(["ga4i-no-such-game-2.13.3.exe"]))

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
        self.sup.start.assert_called_once_with("b")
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
            self.sup.start.assert_called_once_with("b")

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
        self.sup.start.assert_called_once_with("b")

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
        self.sup.start.assert_called_once_with("b")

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
        self.sup.start.assert_called_once_with("b")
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
        self.sup.start.assert_called_once_with("a")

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

    def test_quick_connect_via_http(self):
        # Load the real handler without reading tokens or touching any running core.
        with patch("core.rpc.get_or_create_token", return_value="test"), \
             patch("core.store.Store", return_value=self.sup.store), \
             patch("core.supervisor.Supervisor", return_value=self.sup):
            handler = runpy.run_path(str(Path(__file__).resolve().parents[1] / "daemon.py"))["DaemonHandler"]
        done = threading.Event()
        self.sup._run_probe = Mock(return_value={"a": probe(90), "b": probe(40)})
        self.sup.start = Mock(side_effect=lambda node: done.set() or {"ok": True})
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        client = self.enterContext(requests.Session())
        client.trust_env = False
        url = f"http://127.0.0.1:{server.server_port}/api/balancer/mode"
        response = client.post(url, headers={"Authorization": "Bearer test"},
                               json={"mode": "fastest", "enabled": True, "trigger": True}, timeout=2)
        self.assertTrue(response.json()["ok"])
        self.assertTrue(done.wait(2))
        self.sup.start.assert_called_once_with("b")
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
        sup.start = Mock(side_effect=lambda node: done.set() or {"ok": True})
        sup._run_probe = Mock(return_value={"a": probe(), "b": probe(services=[{"id":"gpt","ok":True}])})
        self.auto["require_services"] = ["gpt"]
        sup.set_balancer_mode("services", enabled=True, trigger=True)
        self.assertTrue(done.wait(2))
        sup.start.assert_called_once_with("b")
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
