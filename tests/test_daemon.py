import json
import runpy
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from core import store, subscriptions, supervisor
from core.parsers import parse_text_or_config


class DaemonHarness(unittest.TestCase):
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
        # This instance owns a fresh runpy namespace. Preserve state between requests.
        self.env.update(read_json_body=lambda _: body, send_json=reply)
        handler._handle_post(req)
        return reply.call_args.args[2]


class SubscriptionTests(DaemonHarness):
    def test_catalog_revision_tracks_successful_node_and_group_writes(self):
        version = self.env["_CATALOG_REVISION"]
        nid = self.initial["id"]
        for path, body in [("node/role", dict(node_id=nid, role="relay")),
                           ("group/rename", dict(old_name="North", new_name="West")),
                           ("group/delete", dict(name="West", expected_ids=[nid]))]:
            self.assertTrue(self.post(path, **body)["ok"])
            version += 1
            self.assertEqual(self.env["_CATALOG_REVISION"], version)
        self.assertFalse(self.post("node/delete", node_id=nid)["ok"])
        self.assertEqual(self.env["_CATALOG_REVISION"], version)

    def test_deletion_is_bound_to_the_confirmed_session_and_group(self):
        for path, body in [
                ("node/delete", dict(node_id=self.initial["id"], expected={"connected": True})),
                ("group/delete", dict(name="North", expected={"connected": True})),
                ("group/delete", dict(name="North", expected_ids=["old"])),
                ("group/delete", dict(name="North", expected_ids=[{}]))]:
            self.assertTrue(self.post(path, **body)["conflict"])
        self.assertEqual(self.db.get_nodes(), [self.initial])
        self.sup.stop.assert_not_called()
        self.sup._cancel_scan.assert_not_called()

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

    def test_partial_subscription_history_does_not_block_the_scheduler_or_expose_raw_fields(self):
        old = dict(self.sub, updated_at="broken", refresh_seq="7", last_attempt={"ts":3},
                   count="2", last_diff={"added":"1", "extra":self.url}, last_error=self.url,
                   history=[None, "bad", {"ts":9, "error":self.url, "added":self.url}, {"ts":self.url}])
        self.db.save_subs([old])
        public = self.env["_public_subs"]()[0]
        self.assertNotIn("secret-path", json.dumps(public))
        self.assertEqual(public["updated_at"], 0)
        self.assertEqual(public["count"], 2)
        self.assertEqual(public["last_diff"], dict(added=1, removed=0, updated=0))
        self.assertEqual(public["history"], [dict(ts=9, added=0, removed=0, updated=0, failed=True)])
        self.db.save_settings({"sub_refresh_hours":1})
        self.env["_scheduled_sub_refresh"]()
        saved = self.db.get_subs()[0]
        self.assertEqual(saved["refresh_seq"], 8)
        self.assertEqual(saved["last_error"], "")
        self.assertEqual(self.db.get_nodes(), [self.initial])

    def test_clock_rollback_and_invalid_optional_metadata_cannot_disable_refresh(self):
        sub = dict(self.sub, updated_at=20000, last_attempt=20000, history=[{"error":"timeout"}])
        self.assertTrue(subscriptions.refresh_due(sub, 1, 10000))
        self.assertFalse(subscriptions.refresh_due(sub, 0, 10000))
        sub.update(history={"bad":1}, refresh_seq="not an integer")
        subscriptions.record_error(sub, "timeout")
        self.assertEqual(sub["refresh_seq"], 1)
        self.assertEqual(len(sub["history"]), 1)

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

    def test_slow_refresh_and_both_imports_cannot_delete_a_new_sessions_server_or_relay(self):
        self.sup.is_running = Mock(return_value=True)
        self.sup.trigger_balancer = Mock()
        self.sup._connected_since_wall = 10
        self.key = self.key.replace("example.org", "second.example")
        self.env["extract_from_text"] = Mock(return_value={
            "subs":[self.url], "nodes":[], "rules":{"domain_suffix":["new.example"]}})
        old_split = self.db.get_split_tun()
        nid = self.initial["id"]

        def reconnect(url, group):
            self.sup._session_id = "new"
            return self.fetch(url, group)

        self.env["fetch_subscription"].side_effect = reconnect
        for relay in (False, True):
            self.sup.active_node_id = "exit" if relay else nid
            self.sup._active_relay_id = nid if relay else None
            nodes = [self.initial] + ([{"id":"exit"}] if relay else [])
            self.db.save_nodes(nodes)
            for path, body in [("group/refresh", {"name":"North"}), ("subs/refresh", {}),
                               ("import", {"text":self.url}), ("import/client", {"text":"fixture"})]:
                with self.subTest(path=path, relay=relay):
                    self.sup._session_id = "old"
                    expected = dict(connected=True, node_id=self.sup.active_node_id, connected_since=10, session_id="old")
                    result = self.post(path, expected=expected, **body)
                    self.assertTrue(result.get("conflict"), result)
                    self.assertEqual(self.db.get_nodes(), nodes)
                    self.assertEqual(self.db.get_subs(), [self.sub])
                    self.assertEqual(self.db.get_split_tun(), old_split)
        self.sup._cancel_scan.assert_not_called()
        self.sup.stop.assert_not_called()

    def test_scheduled_refresh_drops_stale_data_before_contacting_the_next_provider(self):
        self.db.save_settings({"sub_refresh_hours":1})
        self.db.save_subs([dict(self.sub, updated_at=1), dict(self.sub, url=self.url + "2", updated_at=1)])
        self.sup.is_running = Mock(return_value=True)
        self.sup.active_node_id = self.initial["id"]
        self.key = self.key.replace("example.org", "second.example")

        def reconnect(url, group):
            self.sup._session_id = "new"
            return self.fetch(url, group)

        self.env["fetch_subscription"].side_effect = reconnect
        self.env["_scheduled_sub_refresh"]()
        self.env["fetch_subscription"].assert_called_once()
        self.assertEqual(self.db.get_nodes(), [self.initial])
        self.sup.stop.assert_not_called()

    def test_game_start_while_fetching_blocks_disruptive_refresh_only_until_confirmed(self):
        self.sup.is_running = Mock(return_value=True)
        self.sup.trigger_balancer = Mock()
        self.sup.active_node_id = self.initial["id"]
        expected = dict(connected=True, node_id=self.sup.active_node_id, session_id=self.sup._session_id,
                        connected_since=self.sup._connected_since_wall)
        self.env["_guardian_status"].return_value = {"reason":"game started", "game":"PoE"}
        self.assertTrue(self.post("subs/refresh", expected=expected)["ok"])
        self.key = self.key.replace("example.org", "second.example")
        for info in (expected, dict(expected, game="other")):
            self.assertTrue(self.post("subs/refresh", expected=info)["conflict"])
            self.assertEqual(self.db.get_nodes(), [self.initial])
        self.env["_guardian_status"].return_value = {"reason":"cannot enumerate processes", "game":""}
        self.assertTrue(self.post("subs/refresh", expected=expected)["conflict"])
        self.sup.stop.assert_not_called()
        self.env["_guardian_status"].return_value = {"reason":"game started", "game":"PoE"}
        self.assertTrue(self.post("subs/refresh", expected=dict(expected, game="PoE"))["ok"])
        self.sup.stop.assert_called_once_with(unexpected=True)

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


class CachedSelectionTests(DaemonHarness):
    def test_route_changes_do_not_mix_latency_availability_or_service_results(self):
        nid = self.initial["id"]
        nodes = [dict(self.initial, id="relay", role="relay"), self.initial]
        self.db.save_nodes(nodes)
        self.env["_merge_probes"]({nid:{"http204_ok":True, "http204_ms":20,
                                         "services":[{"id":"gpt", "ok":True}]}})
        result = self.post("settings", routing_profile="ru_relay", ru_relay={"relay_node_id":"relay"})
        self.assertEqual(result["status"]["node_id"], nid)
        self.assertEqual(result["status"]["active_probe"], {})
        self.assertEqual(result["nodes"][1]["probe"], {})
        self.assertEqual(supervisor.Supervisor(self.db).get_status()["active_probe"], {})
        sample = self.env["_merge_probes"]({nid:{"http204_ok":True, "http204_ms":110, "via_relay_id":"relay"}})[nid]
        self.assertNotIn("services", sample)
        self.assertEqual(sample["stability"]["avg_ms_24h"], 110)
        self.assertEqual(sample["stability"]["samples_24h"], 1)
        self.assertEqual(self.env["_sanitized_nodes"]()[1]["probe"]["http204_ms"], 110)
        self.assertEqual(self.post("settings", routing_profile="ru_direct")["nodes"][1]["probe"], {})

    def test_idle_probes_and_subscription_writes_preserve_saved_choice_until_removal(self):
        chosen = self.initial["id"]
        nodes = [dict(self.initial, id="first", source_id="manual"), self.initial]
        self.db.save_nodes(nodes)
        self.db.save_state({"selected_node_id":chosen, "extra":"keep"})
        sup = self.env["SUP"] = supervisor.Supervisor(self.db)
        with patch.object(self.db, "get_state", side_effect=AssertionError("reloaded history")):
            for _ in range(3):
                self.assertEqual(sup.get_status()["node_id"], chosen)
        self.env["_merge_probes"]({"first":{"http204_ok":True, "http204_ms":20}})
        self.env["_reconcile_after_sub_sync"](nodes)
        self.assertEqual(self.db.get_state()["selected_node_id"], chosen)
        self.assertEqual(self.db.get_state()["extra"], "keep")
        self.assertEqual(supervisor.Supervisor(self.db).get_status()["node_id"], chosen)
        self.db.save_nodes(nodes[:1])
        self.env["_reconcile_after_sub_sync"](nodes[:1])
        self.assertIsNone(self.db.get_state()["selected_node_id"])
        self.assertEqual(sup.get_status()["node_id"], "first")

    def test_bad_cache_entries_do_not_break_later_probes_or_erase_valid_history(self):
        nid = self.initial["id"]
        hour = int(time.time()) // 3600
        self.db.save_state({
            "last_probe": {"bad":None, nid:{"services":[None],"stability":"bad","ttfb_ms":"wrong","http204_ms":22}},
            "probe_history": {nid:[None, "bad", {"ok":True, "ms":20}]},
            "probe_stats": {nid:[None, {"h":hour+1, "ok":5}, {"h":hour, "fail":"broken"},
                                {"h":hour, "ok":1, "ms_sum":20}]},
        })
        sup = self.env["SUP"] = supervisor.Supervisor(self.db)
        self.assertEqual(sup.get_status()["active_probe"], {"http204_ms":22})
        merged = self.env["_merge_probes"]({nid:{"http204_ok":True, "http204_ms":30}})
        stability = merged[nid]["stability"]
        self.assertEqual(stability["samples"], 2)
        self.assertEqual(stability["samples_24h"], 2)
        self.assertEqual(stability["avg_ms_24h"], 25)


class ProbeSessionTests(DaemonHarness):
    def setUp(self):
        super().setUp()
        self.nid = self.initial["id"]
        self.sup.is_running = Mock(return_value=True)
        self.sup.active_node_id = self.nid
        self.sup._save_state = Mock()
        self.sup._game = Mock(return_value="")
        self.enterContext(patch.object(self.sup._stop_watchdog, "wait", return_value=False))
        self.env["is_service_up"] = Mock(return_value=True)
        self.request = self.env["api_request"] = Mock(
            return_value={"ok": True, "results": {
                self.nid: {"http204_ok": True, "http204_ms": 47, "checked_at": int(time.time())}}})

    def test_auto_probe_checks_only_current_session_and_skips_heavy_game_traffic(self):
        probe = self.env["_auto_probe"]
        probe(self.nid, "old-session")
        self.request.assert_not_called()
        self.sup._game.return_value = "PoE2"
        probe(self.nid, self.sup._session_id)
        sent = self.request.call_args.args[3]
        self.assertTrue(sent["after_connect"])
        self.assertFalse(sent["full_services"] or sent["perf_check"])
        probe(self.nid, self.sup._session_id)
        self.request.assert_called_once()
        self.sup.last_probe_map[self.nid].update(http204_ok=False, services=[{"ok": True}])
        probe(self.nid, self.sup._session_id)
        self.assertEqual(self.request.call_count, 2)
        self.sup._game.return_value = ""
        probe(self.nid, self.sup._session_id)
        sent = self.request.call_args.args[3]
        self.assertTrue(sent["full_services"] and sent["perf_check"])

    def test_delayed_response_cannot_repopulate_removed_server_or_later_session(self):
        for field in ("_session_id", "_generation"):
            def switched(*args, **kwargs):
                setattr(self.sup, field, "new" if field == "_session_id" else self.sup._generation + 1)
                return self.request.return_value
            self.request.side_effect = switched
            result = self.env["run_probe_via_service"]([self.nid], full_services=True)
            self.assertTrue(result["stale"])
            self.assertEqual(self.sup.last_probe_map, {})
            self.assertEqual(self.sup.probe_history, {})
            self.sup._save_state.assert_not_called()

    def test_empty_probe_does_not_expand_to_all_and_unexpected_results_are_dropped(self):
        run = self.env["run_probe_via_service"]
        self.assertEqual(run([], full_services=True)["results"], {})
        self.request.assert_not_called()
        self.assertFalse(run(["another"], full_services=True)["ok"])
        self.sup._save_state.assert_not_called()

    def test_queue_downgrade_preserves_detailed_service_history(self):
        services = [{"id":"gpt", "ok":True, "ms":111}]
        self.sup.last_probe_map[self.nid] = {"services":services}
        self.request.return_value["light_only"] = True
        self.env["_auto_probe"](self.nid, self.sup._session_id)
        self.assertEqual(self.sup.last_probe_map[self.nid]["services"], services)


class QueuedProbeTests(unittest.TestCase):
    def setUp(self):
        with patch("core.rpc.get_or_create_token", return_value="test"), patch("core.store.Store"):
            self.handler = runpy.run_path(str(store.ROOT_DIR / "probe_service.py"))["ProbeHandler"]
        self.env = self.handler.do_POST.__globals__
        self.db = self.env["STORE"]
        self.db.get_settings.return_value = {"auto_switch": {"game_mode":True, "game_processes":["PoE.exe"]}}
        self.db.get_nodes.return_value = [{"id":"test"}]
        self.queue = self.env["_PROBE_SEM"] = Mock()
        self.probe = self.env["probe_nodes"] = Mock(return_value={})
        self.game = self.env["running_game"] = Mock(return_value=None)

    def request(self, **args):
        request = Mock(path="/probe", headers={"Host": "127.0.0.1:17778", "Authorization": "Bearer test"})
        request.server.server_port = 17778
        reply = Mock()
        self.env.update(read_json_body=lambda _: args, send_json=reply)
        self.handler.do_POST(request)
        return reply.call_args.args[1:]

    def test_game_start_while_queued_only_downgrades_automatic_checks(self):
        def acquire(**kwargs):
            self.game.return_value = "PoE.exe"
            return True

        self.queue.acquire.side_effect = acquire
        code, result = self.request(after_connect=True, node_ids=["test"], full_services=True, perf_check=True)
        self.assertEqual(code, 200)
        self.assertTrue(result["light_only"])
        self.game.assert_called_once_with(["PoE.exe"])
        self.assertFalse(self.probe.call_args.kwargs["full_services"] or self.probe.call_args.kwargs["perf_check"])
        self.queue.release.assert_called_once()
        self.request(node_ids=["test"], full_services=True, perf_check=True)
        self.assertTrue(self.probe.call_args.kwargs["full_services"] and self.probe.call_args.kwargs["perf_check"])

    def test_failed_process_check_does_not_start_a_heavy_probe(self):
        self.game.side_effect = OSError("test failure")
        code, result = self.request(after_connect=True, node_ids=["test"], full_services=True, perf_check=True)
        self.assertEqual(code, 200)
        self.assertTrue(result["light_only"])
        self.assertFalse(self.probe.call_args.kwargs["perf_check"])

    def test_empty_list_and_deleted_queued_server_do_not_run_any_probe(self):
        self.assertEqual(self.request(node_ids=[])[1]["results"], {})
        self.queue.acquire.assert_not_called()

        def remove_server(**kwargs):
            self.db.get_nodes.return_value = []
            return True

        self.queue.acquire.side_effect = remove_server
        self.assertEqual(self.request(node_ids=["test"])[1]["results"], {})
        self.queue.release.assert_called_once()
        self.probe.assert_not_called()

    def test_changed_route_during_queue_cannot_probe_the_wrong_chain(self):
        self.db.get_settings.side_effect = [{}, {"routing_profile":"ru_relay"}]
        self.assertEqual(self.request(node_ids=["test"])[0], 409)
        self.probe.assert_not_called()
        self.queue.release.assert_called_once()


class SessionTests(DaemonHarness):
    def test_change_during_installer_preparation_holds_the_package_without_shutdown(self):
        expected = {"connected":False, "session_id":self.sup._session_id}
        self.env["get_update_progress"] = lambda: {"state":"ready", "path":"fixture.zip", "sha256":"verified"}
        self.env["_shutdown_all"] = Mock()

        def staging(*args, hold_reason, **kwargs):
            self.assertEqual(hold_reason(), "")
            self.sup._session_id = "new-session"
            return {"ok":False, "deferred":True, "reason":hold_reason()}

        self.env["install_update_and_restart"] = staging
        result = self.post("update/apply", expected=expected)
        self.assertIn("Подключение изменилось", result["reason"])
        self.env["_shutdown_all"].assert_not_called()
        self.sup.stop.assert_not_called()

    def test_imported_rules_are_deferred_until_an_explicit_apply(self):
        self.sup.is_running = Mock(return_value=True)
        self.sup.reload_active = Mock(return_value={"ok":True})
        self.env["extract_from_text"] = Mock(return_value={
            "subs":[], "nodes":[], "rules":{"domain_suffix":["new.example"]}})
        result = self.post("import/client", text="fixture")
        self.assertTrue(result["ok"])
        self.assertEqual(result["rules_added"], 1)
        self.assertTrue(result["status"]["split_pending"])
        self.sup.reload_active.assert_not_called()
        self.sup._cancel_scan.assert_not_called()
        self.assertTrue(self.post("split-tun", **result["split_tun"])["reloaded"])
        self.sup.reload_active.assert_called_once()

    def test_client_import_rejects_bad_rules_before_saving_nodes(self):
        self.env["extract_from_text"] = Mock(return_value={
            "subs":[], "nodes":[{"id":"new"}], "rules":{"ip_cidr":["invalid"]}})
        self.assertFalse(self.post("import/client", text="fixture")["ok"])
        self.assertEqual(self.db.get_nodes(), [self.initial])
        self.assertEqual(self.db.get_subs(), [self.sub])

    def test_inactive_rules_save_without_bouncing_full_tunnel_or_relay(self):
        self.sup.is_running = Mock(return_value=True)
        self.sup.reload_active = Mock(return_value={"ok":True})
        for index, (profile, mode) in enumerate([("ru_exit","full_tunnel"),
                                                ("ru_relay","full_tunnel"), ("ru_relay","ru_direct_relay")]):
            self.sup._active_profile, self.sup._active_split_mode = profile, mode
            domains = [f"example{index}.org"]
            result = self.post("split-tun", domain_suffix=domains)
            self.assertTrue(result["ok"])
            self.assertFalse(result["reloaded"])
            self.assertEqual(self.db.get_split_tun()["domain_suffix"], domains)
        self.sup.reload_active.assert_not_called()
        self.assertTrue(self.post("split-tun", proxy_override_domains=["example.net"])["reloaded"])
        self.sup._active_split_mode = "custom_split"
        self.assertTrue(self.post("split-tun", enabled=False)["reloaded"])
        self.assertFalse(self.post("split-tun", enabled=False, domain_suffix=["example.net"])["reloaded"])
        self.assertEqual(self.sup.reload_active.call_count, 2)

    def test_settings_from_a_stale_connection_do_not_reload_or_write(self):
        old = self.db.get_settings()
        split = self.db.get_split_tun()
        self.sup.reload_active = Mock()
        expected = {"connected":False, "session_id":"previous"}
        for path, body in [("settings", {"ipv6_mode":"off"}), ("split-tun", {"enabled":False}),
                           ("config/import", {"schema":"ga4ivpn-profile-v1", "settings":{"tun_mtu":1400}})]:
            self.assertTrue(self.post(path, expected=expected, **body)["conflict"])
        self.assertEqual(self.db.get_settings(), old)
        self.assertEqual(self.db.get_split_tun(), split)
        self.sup.reload_active.assert_not_called()

    def test_fractional_integer_settings_are_rejected_without_truncation(self):
        before = self.db.get_settings()
        for patch in [{"sub_refresh_hours":0.1}, {"auto_switch":{"interval_sec":55.5}}, {"tun_mtu":1399.7}]:
            self.assertFalse(self.post("settings", **patch)["ok"])
        self.assertEqual(self.db.get_settings(), before)

    def test_noop_settings_and_profile_updates_never_restart_a_running_tunnel(self):
        self.sup.is_running = Mock(return_value=True)
        self.sup.reload_active = Mock(return_value={"ok": True})
        current = self.db.get_settings()
        for path, data in [
            ("settings", {"dpi":current["dpi"], "routing_profile":"ru_direct", "ipv6_mode":"auto"}),
            ("split-tun", self.db.get_split_tun()),
            ("config/import", {"schema":"ga4ivpn-profile-v1", "settings":{"auto_recovery":False},
                               "split_tun":self.db.get_split_tun()}),
        ]:
            result = self.post(path, **data)
            self.assertTrue(result["ok"])
            self.assertFalse(result["reloaded"])
        self.sup.reload_active.assert_not_called()
        self.assertFalse(self.db.get_settings()["auto_recovery"])
        self.assertTrue(self.post("settings", ipv6_mode="off")["reloaded"])
        self.sup.reload_active.assert_called_once()

    def test_invalid_split_profile_does_not_cancel_a_running_comparison(self):
        result = self.post("config/import", schema="ga4ivpn-profile-v1",
                           settings={"auto_switch":{"interval_sec":55}}, split_tun={"mode":"invalid"})
        self.assertFalse(result["ok"])
        self.assertEqual(self.db.get_settings()["auto_switch"]["interval_sec"], 45)
        self.sup._cancel_scan.assert_not_called()

    def test_stale_commands_never_toggle_another_session_or_shutdown(self):
        self.sup.is_running = Mock(return_value=True)
        self.sup.start = Mock()
        self.sup.active_node_id = "current"
        self.sup._connected_since_wall = 300
        self.env["_shutdown_all"] = Mock()
        for expected in [dict(connected=False),
                         dict(connected=True, node_id="current", connected_since=300, session_id="earlier"),
                         dict(connected=True, node_id="old", connected_since=300),
                         dict(connected=True, node_id="current", connected_since=200)]:
            for path in ["toggle","shutdown","connect","disconnect","balancer/run","balancer/mode"]:
                result = self.post(path, expected=expected)
                self.assertTrue(result["conflict"])
            self.assertTrue(self.post("balancer/group", group="North", expected=expected)["conflict"])
        self.assertIsNone(self.sup._scan)
        self.sup._cancel_scan.assert_not_called()
        self.assertFalse(self.db.get_settings()["auto_switch"]["enabled"])
        self.sup.start.assert_not_called()
        self.sup.stop.assert_not_called()
        self.env["_shutdown_all"].assert_not_called()
        self.sup.stop.return_value = {"ok":True}
        self.assertTrue(self.post("toggle", expected=dict(connected=True, node_id="current", connected_since=300))["ok"])
        self.sup.stop.assert_called_once()
