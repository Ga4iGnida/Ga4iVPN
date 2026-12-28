import json
import runpy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from core import store, subscriptions, supervisor
from core.parsers import parse_text_or_config


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            store, DATA_DIR=root, RUNTIME_DIR=root / "runtime", LOGS_DIR=root / "logs",
            SETTINGS_FILE=root / "settings.json", NODES_FILE=root / "nodes.json",
            SUBS_FILE=root / "subscriptions.json", SPLIT_TUN_FILE=root / "split-tun.json",
            STATE_FILE=root / "state.json", _JSON_CACHE={}))
        self.enterContext(patch.object(supervisor, "LOGS_DIR", root))
        with patch("core.rpc.get_or_create_token", return_value="test"):
            load = runpy.run_path(str(store.ROOT_DIR / "daemon.py"))
        self.env = load["_refresh_subscriptions"].__globals__
        self.db = self.env["STORE"]
        self.sup = self.env["SUP"]
        self.sup.stop = Mock()
        self.sup._log = Mock()
        self.sup._cancel_scan = Mock()
        self.url = "https://provider.test/sub/secret-path?token=very-private"
        self.key = "vless://00000000-0000-4000-8000-000000000001@example.org:443#one"
        self.sub = {"name":"North", "url":self.url}
        nodes = []
        subscriptions.sync_nodes(nodes, self.sub, parse_text_or_config(self.key, "North"))
        nodes[0].update(engine="xray", role="exit")
        self.initial = nodes[0]
        self.db.save_catalog(nodes, [self.sub])
        self.env["fetch_subscription"] = Mock(side_effect=self.fetch)
        self.env["_guardian_status"] = Mock(return_value={"reason":""})

    def fetch(self, url, group):
        return group, parse_text_or_config(self.key, group)

    def post(self, path, **body):
        handler = self.env["DaemonHandler"]
        req = Mock(path="/api/" + path, headers={"Host": "127.0.0.1:17777", "Authorization": "Bearer test"})
        req.server.server_port = 17777
        reply = Mock()
        with patch.dict(self.env, read_json_body=lambda _: body, send_json=reply):
            handler._handle_post(req)
        return reply.call_args.args[2]

    def test_group_rename_preserves_active_id_engine_role_and_stats(self):
        nid = self.initial["id"]
        self.sup.active_node_id = nid
        self.sup.last_probe_map = {nid: {"http204_ms":100}}
        for old, new in (("North","West"), ("West","East")):
            response = self.post("group/rename", old_name=old, new_name=new)
            self.assertTrue(response["ok"])
            self.assertNotIn("secret-path", json.dumps(response))
            refreshed = self.post("group/refresh", name=new)
            self.assertTrue(refreshed["ok"])
            self.assertEqual(refreshed["updated"], 0)
            self.assertEqual(self.db.get_nodes(), [dict(self.initial, group=new)])
            self.assertEqual(self.sup.last_probe_map[nid]["http204_ms"], 100)
        self.sup.stop.assert_not_called()
        self.sup._cancel_scan.assert_not_called()
        self.key = self.key.replace("1@", "2@")
        self.assertEqual(self.post("subs/refresh")["updated"], 1)
        self.assertTrue(self.db.get_nodes()[0]["outbound_sb"]["uuid"].endswith("2"))
        self.assertEqual(self.db.get_nodes()[0]["id"], nid)
        self.sup.stop.assert_not_called()

    def test_stale_download_cannot_undo_newer_import_or_resurrect_a_group(self):
        snapshots = self.db.get_subs()
        self.key = self.key.replace("1@", "2@")
        self.assertTrue(self.post("import", text=self.url)["ok"])
        self.key = self.key.replace("2@", "3@")
        self.assertFalse(self.env["_refresh_subscriptions"](snapshots)["ok"])
        self.assertTrue(self.db.get_nodes()[0]["outbound_sb"]["uuid"].endswith("2"))
        self.assertTrue(self.post("group/delete", name="North")["ok"])
        self.assertFalse(self.env["_refresh_subscriptions"](snapshots)["ok"])
        self.assertEqual(self.db.get_nodes(), [])

    def test_failure_retains_servers_and_hides_provider_credentials(self):
        failure = requests.HTTPError("403 Forbidden " + self.url, response=Mock(status_code=403))
        self.env["fetch_subscription"].side_effect = failure
        response = self.post("subs/refresh")
        self.assertFalse(response["ok"])
        self.assertIn("403", response["error"])
        self.assertNotIn("secret-path", json.dumps(response))
        self.assertNotIn("very-private", json.dumps(response))
        self.assertEqual(response["subs"][0]["origin"], "https://provider.test")
        self.assertTrue(response["subs"][0]["history"][-1]["failed"])
        self.assertEqual(self.db.get_nodes(), [self.initial])
        saved = self.db.get_subs()[0]
        self.assertEqual(saved["url"], self.url)
        self.assertNotIn("secret-path", saved["last_error"])
        self.assertEqual(saved["updated_at"], self.sub["updated_at"])
        self.sup._cancel_scan.assert_not_called()

    def test_legacy_errors_and_userinfo_stay_out_of_public_metadata(self):
        sub = dict(url="https://user:pass@provider.test/hidden", name="ok",
                   last_error=self.url, history=[{"ts":1, "error":self.url}])
        public = subscriptions.public_subscription(sub)
        for private in ["hidden","pass","secret-path","very-private"]:
            self.assertNotIn(private, json.dumps(public))

    def test_refresh_backoff_and_history_limit(self):
        sub = self.sub
        sub["updated_at"] = 1
        for i in range(7):
            subscriptions.record_error(sub, "timeout")
            delay = min(300 * 2**i, 3600)
            self.assertFalse(subscriptions.refresh_due(sub, 1, sub["last_attempt"] + delay - 1))
            self.assertTrue(subscriptions.refresh_due(sub, 1, sub["last_attempt"] + delay))
        self.assertEqual(len(sub["history"]), 5)
        self.assertFalse(subscriptions.refresh_due(sub, 0, sub["last_attempt"] + 7200))

    def test_scheduled_refresh_does_not_interrupt_game_or_shutdown(self):
        self.db.save_settings({"sub_refresh_hours":1})
        self.db.save_subs([dict(self.sub, updated_at=1)])
        self.sup.is_running = Mock(return_value=True)
        check = self.env["_guardian_status"]
        check.side_effect = [{"reason":"PoE"}, {"reason":""}, {"reason":"PoE"}]
        self.env["_scheduled_sub_refresh"]()
        self.env["fetch_subscription"].assert_not_called()
        self.key = self.key.replace("#one", "#two")
        self.env["_scheduled_sub_refresh"]()
        self.env["fetch_subscription"].assert_called_once()
        self.assertEqual(self.db.get_nodes(), [self.initial])
        self.sup._stop_watchdog.set()
        self.env["_scheduled_sub_refresh"]()
        self.env["fetch_subscription"].assert_called_once()

    def test_slow_provider_cannot_block_watchdog_or_spawn_duplicate_jobs(self):
        started, release = threading.Event(), threading.Event()
        def hook():
            started.set()
            release.wait(5)
        self.sup.on_sub_refresh_hook = Mock(side_effect=hook)
        try:
            self.sup._schedule_sub_refresh(100)
            self.assertTrue(started.wait(1))
            self.assertTrue(self.sup._sub_thread.is_alive())
            self.sup._schedule_sub_refresh(180)
            self.sup.on_sub_refresh_hook.assert_called_once()
        finally:
            release.set()
            self.sup._sub_thread.join(2)
