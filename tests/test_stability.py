import os
import runpy
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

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

    def tick(self):
        self.sup._balance_once(self.sup._generation, False, False)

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
        self.sup.start = Mock()
        self.sup._run_probe = Mock(return_value={"a": probe(), "b": probe()})
        self.tick()
        self.assertEqual(self.sup._run_probe.call_count, 1)
        self.tick()
        self.assertEqual(self.sup._run_probe.call_count, 3)
        self.sup.start.assert_not_called()
        self.assertTrue(self.sup.is_running())
        self.assertEqual(self.sup._balancer_state, "degraded")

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
        self.sup._run_probe.assert_called_once()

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
        self.assertTrue(popen.call_args.kwargs["stdout"].closed)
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
    def test_move_install_refreshes_token_preserves_prefs(self):
        from launcher import prepare_skathi
        with tempfile.TemporaryDirectory() as root:
            gui = Path(root) / ".ga4ivpn"
            for name in ("first", "Другая папка"):
                data = Path(root) / name
                data.mkdir()
                (data / "api_token.txt").write_text(name, encoding="utf-8")
                (data / "arcade.json").write_text(name, encoding="utf-8")
                prepare_skathi(data, gui)
                self.assertEqual((gui / "api_token.txt").read_text(encoding="utf-8"), name)
                self.assertEqual((gui / "arcade.json").read_text(), "first")
