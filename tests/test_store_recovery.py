import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import store


class StoreRecoveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = root
        self.enterContext(patch.multiple(
            store, DATA_DIR=root, RUNTIME_DIR=root / "runtime", LOGS_DIR=root / "logs",
            SETTINGS_FILE=root / "settings.json", NODES_FILE=root / "nodes.json",
            SUBS_FILE=root / "subscriptions.json", SPLIT_TUN_FILE=root / "split-tun.json",
            STATE_FILE=root / "state.json", _JSON_CACHE={}))
        self.db = store.Store()

    def test_denied_reads_are_retried_without_replacing_the_profile(self):
        self.db.save_settings({"kill_switch": True})
        before = store.SETTINGS_FILE.read_bytes()
        original = store._read_json
        with patch.object(store.time, "sleep"), patch.object(store, "_read_json") as read:
            read.side_effect = [PermissionError(), PermissionError(), original(store.SETTINGS_FILE, {})]
            self.assertTrue(self.db.get_settings()["kill_switch"])
            read.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                self.db.save_settings({"kill_switch": False})
            read.side_effect = OSError("unavailable")
            with self.assertRaises(OSError):
                self.db.get_settings()
        self.assertEqual(store.SETTINGS_FILE.read_bytes(), before)
        self.assertFalse(list(self.root.glob("*.corrupt-*")))

    def test_invalid_profile_prevents_silent_reset(self):
        for path, broken in [
            (store.SETTINGS_FILE, b'{"kill_switch":true'),
            (store.SETTINGS_FILE, b'{"auto_switch":null}'),
            (store.SETTINGS_FILE, b'{"auto_connect":"false"}'),
            (store.SETTINGS_FILE, b'{"kill_switch":1}'),
            (store.SPLIT_TUN_FILE, b'{"mode":"invalid"}'),
            (store.NODES_FILE, b'null'), (store.NODES_FILE, b'[{}]'),
            (store.SUBS_FILE, b'[{"url":100}]'), (store.SUBS_FILE, b'\xff'),
        ]:
            with self.subTest(path=path, broken=broken):
                path.write_bytes(broken)
                with self.assertRaisesRegex(store.ProfileError, path.name):
                    self.db.check_profile()
                self.assertEqual(path.read_bytes(), broken)
                path.unlink()

    def test_cosmetic_corruption_preserves_bytes_and_recovers(self):
        prefs = self.root / "arcade.json"
        prefs.write_bytes(b"unfinished")
        self.assertEqual(self.db.get_prefs()["fighter"], 0)
        self.assertEqual(next(self.root.glob("arcade.json.corrupt-*")).read_bytes(), b"unfinished")
        self.assertTrue(json.loads(prefs.read_text())["sound"])
        store.save_json(prefs, {"volume": -5, "fighter": True, "sound": "false"})
        self.assertEqual(self.db.get_prefs()["volume"], 100)
        self.assertEqual(self.db.get_prefs()["fighter"], 0)
        self.assertIs(self.db.get_prefs()["sound"], True)

    def test_invalid_runtime_fields_fail_before_startup_without_rewriting(self):
        for field, values in [
            ("interval_sec", {"auto_switch":{"interval_sec":"broken"}}),
            ("auto_switch.mode", {"auto_switch":{"mode":"invalid"}}),
            ("max_jitter_ms", {"auto_switch":{"max_jitter_ms":None}}),
            ("min_speed_mbps", {"auto_switch":{"min_speed_mbps":False}}),
            ("require_services", {"auto_switch":{"require_services":"gpt"}}),
            ("chain_mtu", {"ru_relay":{"chain_mtu":65536}}),
            ("routing_profile", {"routing_profile":"bogus"}),
            ("services", {"services":[None]}),
            ("ipv6_mode", {"ipv6_mode":"sometimes"}),
            ("clash_api_listen", {"clash_api_listen":"127.0.0.1:bad"}),
            ("портов", {"local_mixed_port":17778}),
        ]:
            with self.subTest(field=field):
                store.save_json(store.SETTINGS_FILE, values)
                before = store.SETTINGS_FILE.read_bytes()
                with self.assertRaises(store.ProfileError) as caught:
                    self.db.initialize_profile()
                self.assertIn(field, str(caught.exception))
                self.assertEqual(store.SETTINGS_FILE.read_bytes(), before)

    def test_legacy_fields_survive_read_and_save_without_dns(self):
        store.save_json(store.SETTINGS_FILE, {
            "auto_switch":{"interval_sec":"45", "min_speed_mbps":"0.75", "legacy_extra":7},
            "ru_relay":{"exit_node_id":"unused", "chain_mtu":"1400"},
            "services":[{"id":"gpt", "name":"Test", "url":"https://provider.test/test"}],
            "old_option":True, "srs_base_url":"https://provider.test"})
        with patch("socket.getaddrinfo", side_effect=AssertionError("unexpected network access")):
            self.db.initialize_profile()
            updated = self.db.save_settings({"auto_connect":True})
        self.assertEqual(updated["auto_switch"]["interval_sec"], 45)
        self.assertEqual(updated["auto_switch"]["min_speed_mbps"], .75)
        self.assertEqual(updated["auto_switch"]["legacy_extra"], 7)
        self.assertEqual(updated["services"][0]["url"], "https://provider.test/test")
        self.assertTrue(updated["old_option"])
        self.assertNotIn("exit_node_id", updated["ru_relay"])
        self.assertEqual(updated["ru_relay"]["chain_mtu"], 1400)

    def test_exponent_overflow_is_also_invalid_json_for_the_profile(self):
        content = b'{"ping_timeout_sec":1e999}'
        store.SETTINGS_FILE.write_bytes(content)
        with self.assertRaises(store.ProfileError):
            self.db.get_settings()
        self.assertEqual(store.SETTINGS_FILE.read_bytes(), content)

    def test_profile_initialization_is_idempotent_for_legacy_partial_settings(self):
        store.save_json(store.SETTINGS_FILE, {"auto_connect": False, "tun_mtu": 1450})
        self.db.initialize_profile()
        first = self.db.get_settings()
        store.Store().initialize_profile()
        self.assertEqual(self.db.get_settings(), first)
        self.assertEqual(first["tun_mtu"], 1450)
        self.assertTrue(first["clash_api_secret"])

    def test_cache_isolation_and_external_replacement(self):
        self.db.save_nodes([{"id":"a"}])
        self.db.get_nodes()[0]["id"] = "edited"
        self.assertEqual(self.db.get_nodes()[0]["id"], "a")
        replacement = self.root / "new.json"
        replacement.write_bytes(store.NODES_FILE.read_bytes().replace(b'"a"', b'"b"'))
        st = store.NODES_FILE.stat()
        os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(replacement, store.NODES_FILE)
        self.assertEqual(self.db.get_nodes()[0]["id"], "b")
        with patch.object(store, "parse_json", side_effect=AssertionError("unexpected cache miss")):
            self.assertEqual(self.db.get_nodes()[0]["id"], "b")

    def test_simultaneous_first_write_keeps_the_existing_profile(self):
        create = os.rename if os.name == "nt" else os.link
        def intervene(source, target):
            target.write_text('{"kill_switch":true}')
            create(source, target)
        with patch.object(store.os, "rename" if os.name == "nt" else "link", side_effect=intervene):
            self.assertTrue(self.db.get_settings()["kill_switch"])
        self.assertTrue(self.db.get_settings()["kill_switch"])
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_invalid_unicode_or_deep_json_does_not_replace_a_valid_catalog(self):
        self.db.save_nodes([{"id":"keep"}])
        before = store.NODES_FILE.read_bytes()
        nested = {}
        for _ in range(160):
            nested = {"next":nested}
        for bad in (nested, {"\udfff":0}, {"name":"\ud800"}):
            with self.assertRaises(ValueError):
                self.db.save_nodes([{"id":"broken", **bad}])
            self.assertEqual(store.NODES_FILE.read_bytes(), before)
            self.assertEqual(self.db.get_nodes(), [{"id":"keep"}])

    def test_nonfinite_json_does_not_replace_a_valid_profile(self):
        self.db.save_nodes([{"id":"a"}])
        with self.assertRaises(ValueError):
            self.db.save_nodes([{"id":"b", "invalid":float("nan")}])
        self.assertEqual(self.db.get_nodes(), [{"id":"a"}])
        store.SETTINGS_FILE.write_text('{"sub_refresh_hours":NaN}')
        with self.assertRaises(store.ProfileError):
            self.db.get_settings()

    def test_second_write_failure_rolls_both_files_back(self):
        old = ([{"id": "a"}], [{"url": "https://example.test/one"}])
        self.db.save_catalog(*old)
        save = store.save_json
        def fail_second(path, data):
            if path == store.SUBS_FILE and data != old[1]:
                raise OSError("out of space")
            save(path, data)
        with patch.object(store, "save_json", side_effect=fail_second), self.assertRaises(OSError):
            self.db.save_catalog([{"id": "b"}], [{"url": "https://example.test/two"}])
        self.assertEqual((self.db.get_nodes(), self.db.get_subs()), old)
        self.assertFalse(self.db._catalog_backup.exists())

    def test_interrupted_commit_recovers_only_on_owner_startup(self):
        self.db.save_catalog([{"id": "a"}], [{"url": "https://example.test/one"}])
        save = store.save_json
        def power_loss(path, data):
            if path == store.SUBS_FILE:
                raise SystemExit
            save(path, data)
        with patch.object(store, "save_json", side_effect=power_loss), self.assertRaises(SystemExit):
            self.db.save_catalog([{"id":"b"}], [{"url":"https://example.test/two"}])
        self.assertTrue(self.db._catalog_backup.exists())
        reader = store.Store()
        reader.check_profile()
        self.assertTrue(self.db._catalog_backup.exists())
        with self.assertRaises(store.ProfileError):
            reader.save_nodes([])
        self.db.initialize_profile()
        self.assertEqual(self.db.get_nodes(), [{"id":"a"}])
        self.assertEqual(self.db.get_subs(), [{"url":"https://example.test/one"}])
        self.assertFalse(self.db._catalog_backup.exists())

    def test_invalid_journal_never_overwrites_current_data(self):
        self.db.save_nodes([{"id": "kept"}])
        self.db._catalog_backup.write_text('{"nodes":[]}')
        with self.assertRaises(store.ProfileError):
            self.db.initialize_profile()
        self.assertEqual(self.db.get_nodes(), [{"id":"kept"}])

    def test_interrupted_client_import_recovers_nodes_subscriptions_and_rules(self):
        before = self.db.save_split_tun({"domain_suffix":["old.example"]})
        with patch.object(self.db, "_finish_catalog", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.db.save_catalog([{"id":"new"}], [{"url":"https://provider.test/new"}],
                                 split_tun={"domain_suffix":["new.example"]})
        self.assertEqual(self.db.get_split_tun()["domain_suffix"], ["new.example"])
        with self.assertRaises(store.ProfileError):
            self.db.save_split_tun({})
        self.db.initialize_profile()
        self.assertEqual(self.db.get_nodes(), [])
        self.assertEqual(self.db.get_subs(), [])
        self.assertEqual(self.db.get_split_tun(), before)

    def test_invalid_rule_backup_does_not_replace_catalog(self):
        self.db.save_nodes([{"id":"kept"}])
        self.db._catalog_backup.write_text('{"nodes":[],"subs":[],"split_tun":{"mode":"bad"}}')
        with self.assertRaises(store.ProfileError):
            self.db.initialize_profile()
        self.assertEqual(self.db.get_nodes(), [{"id":"kept"}])
