import json
import runpy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import builders, netprobe, store, supervisor


def node(name):
    return dict(id=name, name=name, engine="sing-box",
                outbound_sb=dict(type="socks", server=name + ".test", server_port=1080),
                outbound_xr=dict(protocol="socks", settings=dict(address=name + ".test", port=1080)))


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for mod, key, value in [(supervisor, "LOGS_DIR", self.root), (supervisor, "RUNTIME_DIR", self.root),
                                (supervisor, "CORE_PID_FILE", self.root / "pid"),
                                (builders, "RUNTIME_DIR", self.root)]:
            self.enterContext(patch.object(mod, key, value))
        self.settings = store.default_settings()
        self.settings["routing_profile"] = "ru_relay"
        self.settings["ru_relay"]["relay_node_id"] = "r"
        self.settings["auto_switch"]["perf_check"] = False
        self.r, self.e, self.other = node("r"), node("e"), node("other")
        self.db = Mock()
        self.db.get_settings.side_effect = lambda: dict(self.settings)
        self.db.save_settings.side_effect = self.settings.update
        self.db.get_nodes.return_value = [self.r, self.e, self.other]
        self.db.get_state.return_value = {}
        self.db.get_split_tun.return_value = store.default_split_tun()
        self.sup = supervisor.Supervisor(self.db)
        self.sup._ensure_watchdog = Mock()
        self.sup._wait_tun_released = Mock()
        self.phys = self.enterContext(patch.object(supervisor, "detect_physical_interface",
                                                   return_value={"ip": "192.0.2.1", "alias": "Ethernet"}))
        self.enterContext(patch.object(supervisor, "stop_process_cleanly"))
        self.enterContext(patch.object(supervisor, "is_admin", return_value=True))
        self.enterContext(patch.object(supervisor.time, "sleep"))
        self.sup.validate_config = Mock(return_value=(True, ""))
        self.sup._spawn_core = Mock(return_value={"ok": False, "error": "failed", "raw_err": "rule-set"})

    def daemon(self):
        with patch("core.rpc.get_or_create_token", return_value="test"), patch("core.store.Store", return_value=self.db), \
             patch("core.supervisor.Supervisor", return_value=self.sup):
            return runpy.run_path(str(store.ROOT_DIR / "daemon.py"))

    def online(self):
        s = self.sup
        s.proc = Mock()
        s.proc.poll.return_value = None
        s.active_node_id = "e"
        s.active_engine = "sing-box"
        s._active_cmd = ["old"]
        s._active_env = {}
        s._active_profile = "ru_relay"
        s._active_relay_id = "r"
        s._should_be_connected = True
        (self.root / "active_singbox.json").write_text("old")

    def test_missing_same_and_incompatible_relay_rejected_before_spawn(self):
        for rid in (None, "gone", "e", "r"):
            with self.subTest(rid=rid):
                self.settings["ru_relay"]["relay_node_id"] = rid
                self.r.pop("outbound_sb", None)
                self.e.pop("outbound_xr", None)
                self.assertFalse(self.sup.start("e")["ok"])
        self.sup._spawn_core.assert_not_called()

    def test_failed_switch_never_restores_direct_other_relay_or_split(self):
        for profile, rid, split in [("ru_exit", None, "full_tunnel"), ("ru_relay", "other", "full_tunnel"),
                                    ("ru_relay", "r", "custom_split")]:
            with self.subTest(profile=profile, rid=rid, split=split):
                self.online()
                s = self.sup
                s._active_profile, s._active_relay_id, s._active_split_mode = profile, rid, split
                s._spawn_core.reset_mock()
                s._spawn_core.return_value["raw_err"] = "bad config"
                self.assertFalse(s.start("other", force_cold=True)["rolled_back"])
                s._spawn_core.assert_called_once()
                self.assertFalse(s._should_be_connected)
                self.assertFalse(s.is_running())

    def test_same_chain_rollback_restores_config_and_exit(self):
        self.online()
        self.sup.connection_source = "balancer.services"

        def spawn(*args, **kwargs):
            if self.sup._spawn_core.call_count == 1:
                return {"ok": False, "error": "failed"}
            self.sup.proc = Mock()
            self.sup.proc.poll.return_value = None
            return {"ok": True}

        self.sup._spawn_core.side_effect = spawn
        original_session = self.sup._session_id
        self.assertTrue(self.sup.start("other", force_cold=True)["rolled_back"])
        self.assertNotEqual(self.sup._session_id, original_session)
        self.assertGreater(self.sup.get_status()["connected_since"], 0)
        self.assertEqual(self.sup._last_phys_sig, ("Ethernet", "192.0.2.1", ""))
        self.assertEqual(self.sup.active_node_id, "e")
        self.assertEqual((self.root / "active_singbox.json").read_text(), "old")
        self.assertEqual(self.sup.get_status()["connection_source"], "balancer.services")

    def test_rollback_restores_hot_selection_not_original_default(self):
        self.online()
        self.sup._active_selector_tag = "ChainExit"
        cfg, self.sup.sb_tag_map = builders.build_singbox_config(
            self.db.get_nodes(), "other", {}, self.settings, routing_profile="ru_relay", relay_node=self.r)
        path = self.root / "active_singbox.json"
        path.write_text(json.dumps(cfg))
        self.sup._spawn_core.side_effect = [{"ok": False, "error": "failed"}, {"ok": True}]
        self.assertTrue(self.sup.start("other", force_cold=True)["rolled_back"])
        self.assertEqual(json.loads(path.read_text())["outbounds"][0]["default"], "e")

    def test_split_failure_never_drops_remote_rules(self):
        self.settings["ru_relay"]["split_mode"] = "ru_direct_relay"
        self.assertFalse(self.sup.start("e")["ok"])
        self.sup._spawn_core.assert_called_once()
        self.assertEqual(self.sup._geo_route, {})

    def test_failed_direct_to_relay_validation_stops_old_process(self):
        self.online()
        self.sup._active_profile = self.settings["routing_profile"] = "ru_direct"
        self.sup._active_relay_id = None
        handler = self.daemon()["DaemonHandler"]
        req = Mock(path="/api/settings", headers={"Host": "127.0.0.1:17777", "Authorization": "Bearer test"})
        req.server.server_port = 17777
        body = {"routing_profile": "ru_relay", "ru_relay": {"relay_node_id": "missing"}}
        with patch.dict(handler._handle_post.__globals__, read_json_body=lambda _: body, send_json=Mock()) as env:
            handler._handle_post(req)
            self.assertEqual(env["send_json"].call_args.args[1], 400)
        self.assertFalse(self.sup.is_running())
        self.assertFalse(self.sup._should_be_connected)

    def test_no_direct_probe_without_relay_or_with_stale_response(self):
        fn = self.daemon()["run_probe_via_service"]
        request = Mock(return_value={"ok": True, "results": {"e": {"http204_ok": True}}})
        with patch.dict(fn.__globals__, is_service_up=lambda *a, **k: True, api_request=request):
            for rid in ("r", None):
                self.settings["ru_relay"]["relay_node_id"] = rid
                self.assertFalse(fn(["e"], full_services=False)["ok"])
                with self.assertRaises(ValueError):
                    netprobe.probe_nodes([self.e], self.settings)
            request.assert_called_once()
            self.assertEqual(request.call_args.args[3]["relay_node_id"], "r")
            self.assertEqual(self.sup.last_probe_map, {})

    def test_probe_engine_matches_connection(self):
        self.e["engine"] = "xray"
        with patch.object(netprobe, "detect_physical_interface", return_value={}), \
             patch.object(netprobe, "_probe_xray_node", return_value={}) as xr, \
             patch.object(netprobe, "_probe_sb_batch") as sb:
            res = netprobe.probe_nodes([self.r, self.e], self.settings, relay_node=self.r)
            self.assertEqual(res["e"]["via_relay_id"], "r")
            self.assertEqual(xr.call_args.kwargs["relay_node"], self.r)
            sb.assert_not_called()

    def test_balance_restricts_exits_and_invalidates_inflight_scan(self):
        self.other["role"] = "exit"
        s = self.sup
        s.start = Mock()
        def probe(ids, **kw):
            self.assertEqual(ids, ["other"])
            s.save_settings({"ru_relay": {"relay_node_id": "e"}})
            return {"other": {"http204_ms": 10}}
        s._run_probe = probe
        s._balance_once(s._generation, True, True)
        s.start.assert_not_called()

    def test_group_search_keeps_relay_out_of_exit_candidates(self):
        self.r["group"] = self.e["group"] = "One"
        self.e["role"] = "exit"
        s = self.sup
        self.assertTrue(s.trigger_balancer(connect_if_idle=True, group="One")["ok"])
        s._run_probe = Mock(return_value={"e": {"http204_ok": True, "http204_ms": 90}})
        s.start = Mock(return_value={"ok": True})
        s._balance_once(s._generation, True, True)
        self.assertEqual([c.args[0] for c in s._run_probe.call_args_list], [["e"], ["e"]])
        s.start.assert_called_once_with("e", source="ui.group")

    def test_no_auto_fallback_when_marked_exit_incompatible(self):
        self.other["role"] = "exit"
        self.other.pop("outbound_xr")
        self.other.pop("outbound_sb")
        self.sup._run_probe = Mock()
        self.sup._balance_once(self.sup._generation, True, True)
        self.sup._run_probe.assert_not_called()
        status = self.sup.get_status()
        self.assertIsNone(status["node_id"])
        self.assertIn("Exit", status["chain_error"])
        self.assertFalse(self.sup.start(source="startup")["ok"])
        self.sup._spawn_core.assert_not_called()

    def test_idle_choice_and_startup_skip_relay_and_honor_exit_labels(self):
        self.sup._selected_node_id = "r"
        self.assertEqual(self.sup.get_status()["node_id"], "e")
        self.other["role"] = "exit"
        self.assertEqual(self.sup.get_status()["node_id"], "other")
        self.sup._spawn_core.return_value = {"ok": True}
        self.assertTrue(self.sup.start(source="startup")["ok"])
        self.assertEqual(self.sup.active_node_id, "other")
        self.assertEqual(self.sup._active_relay_id, "r")

    def test_missing_relay_has_no_suggested_direct_node_and_recovers_on_reselection(self):
        self.settings["ru_relay"]["relay_node_id"] = "gone"
        self.assertIsNone(self.sup.get_status()["node_id"])
        self.assertFalse(self.sup.start()["ok"])
        self.sup._spawn_core.assert_not_called()
        self.sup._chain_error = "Old failed connection"
        self.sup.save_settings({"ru_relay":{"relay_node_id":"r"}})
        status = self.sup.get_status()
        self.assertEqual(status["chain_error"], "")
        self.assertEqual(status["node_id"], "e")

    def test_removed_relay_cancels_pending_recovery(self):
        self.online()
        self.sup.proc = None
        self.daemon()["_reconcile_after_sub_sync"]([self.e])
        self.assertIsNone(self.settings["ru_relay"]["relay_node_id"])
        self.assertFalse(self.sup._should_be_connected)
        self.assertEqual(self.sup._relay_status, "error")

    def test_wake_offline_then_network_change_reloads_chain(self):
        self.online()
        s = self.sup
        s._last_hb_mono = time.monotonic() - 70
        s.start = Mock(return_value={"ok": True})
        self.phys.return_value = {}
        s._recovery_tick()
        s.start.assert_not_called()
        for alias in ("Wi-Fi", "Ethernet"):
            self.phys.return_value = {"alias": alias, "ip": "192.0.2.1"}
            s._last_net_check_mono = -100
            s._recovery_tick()
            s.start.assert_called_once_with("e", tun_mode=True, force_cold=True, source="recovery")
            s._last_phys_sig = (alias, "192.0.2.1", "")
            s.start.reset_mock()

    def test_network_change_detection_cannot_restart_a_new_session(self):
        self.online()
        s = self.sup
        s._last_phys_sig = ("Wi-Fi", "192.0.2.2", "")
        s._last_net_check_mono = -100
        s.start = Mock()

        def reconnected(**kwargs):
            s._begin_session({"ip": "192.0.2.3", "alias": "LTE"})
            return {"alias": "Ethernet", "ip": "192.0.2.1"}

        self.phys.side_effect = reconnected
        s._recovery_tick()
        s.start.assert_not_called()
        self.assertEqual(s._last_phys_sig, ("LTE", "192.0.2.3", ""))

    def test_crash_recovery_respects_offline_and_user_stop(self):
        self.online()
        s = self.sup
        s.proc = None
        s.start = Mock()
        self.phys.return_value = {}
        s._recovery_tick()
        self.assertEqual(s._crash_restarts, 0)
        self.phys.side_effect = lambda **kwargs: s.stop() and {"ip": "192.0.2.5"}
        s._recovery_tick()
        s.start.assert_not_called()

    def test_dns_whitelist_override_and_bootstrap_are_isolated(self):
        split = dict(enabled=True, mode="whitelist", domain_suffix=["private.test"])
        cfg = builders.build_xray_config(self.e, split, self.settings, tun_mode=True,
                                          routing_profile="ru_relay", relay_node=self.r, split_mode="custom_split")
        self.assertTrue(cfg["dns"]["disableFallbackIfMatch"])
        for server in cfg["dns"]["servers"]:
            if isinstance(server, dict):
                self.assertTrue(server["skipFallback"])
        self.assertEqual(cfg["routing"]["rules"][1]["outboundTag"], "proxy")
        self.assertEqual(cfg["routing"]["rules"][-1]["outboundTag"], "direct")

    def test_legacy_exit_setting_ignored(self):
        settings = store._validate_settings_patch(self.settings, {"ru_relay": {"exit_node_id": "old"}})
        self.assertNotIn("exit_node_id", settings["ru_relay"])
