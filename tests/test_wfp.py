import ctypes
import ipaddress
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from core import builders, store, supervisor, wfp


class PolicyTests(unittest.TestCase):
    def test_denies_both_families_before_and_after_tun(self):
        for ip in ("192.0.2.1", "2001:db8::1"):
            for luid in (0, 123):
                rules = list(wfp.rules(ip, 443, luid, 99))
                for (family, stage), layer in wfp.LAYERS.items():
                    subset = [(action, fields) for key, action, fields in rules if key == layer]
                    self.assertEqual(subset[-1], (wfp.BLOCK, {}))
                    permits = [fields for action, fields in subset if action == wfp.PERMIT]
                    self.assertNotIn({}, permits)
                    self.assertIn({"flags": 1}, permits)
                    self.assertEqual([x["interface"] for x in permits if "interface" in x], [123] if luid else [])
                    endpoints = [x for x in permits if "remote" in x]
                    if family == ipaddress.ip_address(ip).version:
                        self.assertEqual(len(endpoints), 1)
                        self.assertEqual(endpoints[0]["port"], 443)
                        self.assertEqual(endpoints[0].get("app"), 99 if stage == "ale" else None)
                    else:
                        self.assertFalse(endpoints)
                    self.assertFalse(any(x.get("port") in (53, 853) for x in permits))

    def test_bad_filter_aborts_without_losing_previous_transaction(self):
        guard = wfp.Guard()
        guard.api = Mock()
        guard.handle = ctypes.c_void_p(1)
        guard.ids = [7]
        def call(name, *args):
            if name == "GetAppIdFromFileName":
                args[-1]._obj.value = 19
        guard._call = Mock(side_effect=call)
        guard._add = Mock(side_effect=OSError("test"))
        with self.assertRaises(OSError):
            guard.apply(Path("dummy"), "192.0.2.3", 443)
        guard.api.FwpmTransactionAbort0.assert_called_once()
        self.assertEqual(guard.ids, [7])
        self.assertTrue(guard.active)
        guard.close()
        self.assertFalse(guard.active)

    def test_default_off_and_strict_boolean(self):
        s = store.default_settings()
        self.assertIs(s["kill_switch"], False)
        for val in (1, "true", None, []):
            with self.assertRaises(ValueError):
                store._validate_settings_patch(s, {"kill_switch": val})

    def test_pin_only_relay_preserving_tls(self):
        cfg = {"outbounds": [
            {"tag": "ru-relay", "server": "first.test", "server_port": 443, "tls": {"enabled": True}},
            {"tag": "exit", "server": "exit.test"}],
            "inbounds": [{"interface_name": "test-sb"}]}
        cache = {}
        with patch("socket.getaddrinfo", return_value=[(0,0,0,0,("192.0.2.1",443))]) as resolve:
            for _ in range(2):
                clone = json.loads(json.dumps(cfg))
                self.assertEqual(wfp.pin_server(clone, "sing-box", True, cache), ("192.0.2.1",443,"test-sb"))
                self.assertEqual(clone["outbounds"][0]["tls"]["server_name"], "first.test")
                self.assertEqual(clone["outbounds"][1]["server"], "exit.test")
            resolve.assert_called_once()
            self.assertEqual(resolve.call_args.args[0], "first.test")


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(supervisor, LOGS_DIR=root, RUNTIME_DIR=root,
                                         CORE_PID_FILE=root / "core.pid", is_admin=lambda: True,
                                         detect_physical_interface=lambda **kw: {}, stop_process_cleanly=Mock()))
        self.enterContext(patch.object(builders, "RUNTIME_DIR", root))
        self.enterContext(patch.object(wfp, "interface_luid", side_effect=lambda _: 555 if self.sup.is_running() else 0))
        self.db = Mock()
        self.db.get_state.return_value = {}
        self.settings = store.default_settings()
        self.settings["kill_switch"] = True
        self.db.get_settings.return_value = self.settings
        self.db.save_settings.side_effect = self.settings.update
        self.db.get_nodes.return_value = [dict(id="e", name="exit", engine="sing-box",
            outbound_sb=dict(type="socks", server="192.0.2.1", server_port=443))]
        self.sup = s = supervisor.Supervisor(self.db)
        self.guard = s.guard = Mock(active=False)
        self.guard.apply.side_effect = lambda *a: setattr(self.guard, "active", True)
        self.guard.close.side_effect = lambda: setattr(self.guard, "active", False)
        s._ensure_watchdog = Mock()
        s._check_protected_link = Mock(return_value=True)
        s.validate_config = Mock(return_value=(True, ""))
        def spawn(*args, **kw):
            self.assertTrue(s.guard.active)
            s.proc = Mock()
            s.proc.poll.return_value = None
            return {"ok": True}
        s._spawn_core = Mock(side_effect=spawn)

    def test_full_tunnel_and_recovery_window(self):
        self.assertTrue(self.sup.start("e")["ok"])
        self.assertEqual(self.guard.apply.call_count, 2)
        self.assertEqual(self.guard.apply.call_args.args[-1], 555)
        self.db.get_split_tun.assert_not_called()
        self.sup.stop(silent=True)
        self.assertTrue(self.sup.get_status()["kill_switch_active"])
        self.sup.stop(unexpected=True)
        self.assertTrue(self.guard.active)
        self.sup.stop()
        self.assertFalse(self.guard.active)

    def test_failure_on_first_activation_releases_lock(self):
        self.sup._check_protected_link.return_value = False
        self.assertFalse(self.sup.start("e")["ok"])
        self.assertFalse(self.guard.active)
        self.assertFalse(self.sup.is_running())

    def test_failed_reconnect_stays_locked_until_user_disables(self):
        self.assertTrue(self.sup.start("e")["ok"])
        self.sup.proc = None
        self.sup._spawn_core.side_effect = OSError("offline")
        self.assertFalse(self.sup.start("e")["ok"])
        self.assertTrue(self.guard.active)
        self.sup.save_settings({"kill_switch": False})
        self.assertFalse(self.guard.active)

    def test_never_starts_unprotected_if_filter_add_fails(self):
        self.guard.apply.side_effect = OSError("denied")
        self.assertFalse(self.sup.start("e")["ok"])
        self.sup._spawn_core.assert_not_called()

    def test_no_socks_only_activation(self):
        self.assertFalse(self.sup.start("e", tun_mode=False)["ok"])
        self.guard.apply.assert_not_called()

    def test_restore_command_stops_core_and_disables_policy(self):
        import runpy
        self.assertTrue(self.sup.start("e")["ok"])
        with patch("core.rpc.get_or_create_token", return_value="test"), patch("core.store.Store", return_value=self.db), \
             patch("core.supervisor.Supervisor", return_value=self.sup):
            handler = runpy.run_path(str(store.ROOT_DIR / "daemon.py"))["DaemonHandler"]
        request = Mock(path="/api/restore-internet",
                       headers={"Host": "127.0.0.1:17777", "Authorization": "Bearer test"})
        request.server.server_port = 17777
        with patch.dict(handler._handle_post.__globals__, read_json_body=lambda _: {}, send_json=Mock()) as env:
            handler._handle_post(request)
            self.assertEqual(env["send_json"].call_args.args[1], 200)
        self.assertFalse(self.sup.is_running())
        self.assertFalse(self.guard.active)
        self.assertFalse(self.settings["kill_switch"])

    def test_shutdown_releases_session(self):
        self.assertTrue(self.sup.start("e")["ok"])
        self.sup.shutdown()
        self.assertFalse(self.guard.active)
