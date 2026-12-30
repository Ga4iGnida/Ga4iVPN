import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from core import diagnostics, probe_history, store

# Avoid reading the user's data while importing the handler.
with patch("core.rpc.get_or_create_token", return_value="test"), patch("core.store.Store"):
    import daemon


class RedactionTests(unittest.TestCase):
    def test_escaped_fields_headers_and_paths(self):
        body = json.dumps({
            "api_token": "plain-secret",
            "password": 'part"more-secret',
            "privateKey": "another-secret",
            "file": r"C:\Users\Fake Name\Ga4iVPN\logs",
        })
        filtered = diagnostics.redact(body)
        self.assertNotIn("secret", filtered)
        self.assertNotIn("Fake Name", filtered)
        self.assertIn("Ga4iVPN", json.loads(filtered)["file"])
        message = "\n".join((
            "Authorization: Bearer abc+long/token-body==",
            "Proxy-Authorization: Basic dGhpcy1pcy1mYWtl",
            "socks5://socks-name:socks-password@localhost:1080",
            "api_token=token-value private_key=key-value shortId=the-id",
            "GET /sub/sensitive-path?ref=hidden HTTP/1.1",
            "192.0.2.3:443 -> [fe80::1%my-lan]:8080",
            "user@example.test at edge.example.test:443 12:34:56",
        ))
        filtered = diagnostics.redact(message, hide_hosts=True)
        for secret in ("token-body", "dGhp", "socks-name", "socks-password", "token-value",
                       "key-value", "the-id", "sensitive-path", "hidden", "192.0.2.", "fe80", "my-lan",
                       "user@", "example.test"):
            self.assertNotIn(secret, filtered)
        self.assertIn("12:34:56", filtered)

    def test_log_tail_is_bounded_and_drops_incomplete_lines(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"test.log"
            tail = "вторая\r\nтретья\r\n".encode()
            path.write_bytes(b"Bearer " + b"a"*1_000_000 + b"\n" + tail)
            for limit in (len(tail), len(tail) + 10):
                self.assertEqual(diagnostics.log_tail(path, 3, limit), ["вторая", "третья"])
            self.assertEqual(diagnostics.log_tail(path, 1), ["третья"])
            self.assertEqual(diagnostics.log_tail(path, 0), [])
            self.assertEqual(diagnostics.log_tail(path, 5, 3), [])
            path.unlink()
            self.assertEqual(diagnostics.log_tail(path, 1), [])

    def test_real_diagnostic_zip_uses_only_known_fields_and_log_names(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = store.default_settings()
            settings["auto_switch"].update(game_processes=["private-game.exe"], extra="private-extra")
            settings["clash_api_secret"] = "plain-internal-key"
            settings["ru_relay"]["relay_node_id"] = "private-node-id"
            settings["sing_box_path"] = r"C:\Users\Fake Name\Ga4iVPN\deps\sing-box.exe"
            (root/"update.log").write_text("v2.13.9 · SHA-256 OK", encoding="utf-8")
            (root/"api_token.txt").write_text("private-file")
            (root/"core.log").write_text(
                "\n".join([str(i) for i in range(500)]) +
                "\nsecret-loose-value plain-internal-key edge.example.com:443\n", encoding="utf-8")
            with patch.multiple(daemon, DATA_DIR=root, LOGS_DIR=root, TOKEN="secret-loose-value"), \
                 patch.multiple(daemon.profiles, is_admin=lambda: False, is_service_up=lambda *args: False), \
                 patch.object(daemon.STORE, "get_settings", return_value=settings):
                paths = [Path(daemon._export_diagnostics()["path"]) for _ in range(2)]
            self.assertNotEqual(*paths)
            for path in paths:
                with zipfile.ZipFile(path) as archive:
                    self.assertEqual(set(archive.namelist()), {"summary.json","logs/core.log","logs/update.log"})
                    summary = json.loads(archive.read("summary.json"))
                    self.assertEqual(summary["settings"]["auto_switch"]["games_count"], 1)
                    self.assertEqual(len(archive.read("logs/core.log").splitlines()), 400)
                    contents = b"".join(archive.read(name) for name in archive.namelist()).decode()
                    self.assertIn("SHA-256 OK", contents)
                    for secret in ["secret-loose-value","plain-internal-key","example.com","Fake Name","private-"]:
                        self.assertNotIn(secret, contents)

    def test_redacts_secrets_and_all_ipv6_forms(self):
        samples = [
            "Authorization: Bearer tok_super_secret_987",
            "vless://11111111-2222-3333-4444-555555555555@example.com:443?pbk=REALITY_PUB&sid=ab12#NL",
            "https://sub.example.com/list?token=SUBTOK&api_key=KEY99",
            "ip4=192.168.10.20",
            "ipv6_short=2001:db8::1",
            "ipv6_loopback=::1",
            "ipv6_link=fe80::1",
            "ipv6_zone=fe80::1ff:fe23:4567:890a%eth0",
            "ipv6_full=2001:0db8:85a3:0000:0000:8a2e:0370:7334",
            "ipv6_mapped=::ffff:192.0.2.128",
            "ipv6_bracket=[2001:db8::42]:443",
            r"file=C:\Users\Alice\Ga4iVPN\data\api_token.txt",
            "meta=version 2.3.2 at 12:30:45 OK",
        ]
        red = daemon._redact("\n".join(samples))
        for secret in (
            "tok_super_secret_987",
            "vless://",
            "11111111-2222-3333-4444-555555555555",
            "REALITY_PUB",
            "sub.example.com",
            "SUBTOK",
            "KEY99",
            "192.168.10.20",
            "2001:db8::1",
            "::1",
            "fe80::1",
            "fe80::1ff:fe23:4567:890a",
            "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
            "::ffff:192.0.2.128",
            "2001:db8::42",
            "Alice",
        ):
            self.assertNotIn(secret, red)
        self.assertIn("version 2.3.2", red)
        self.assertIn("12:30:45", red)
        self.assertIn("OK", red)


class HourlyStatsTests(unittest.TestCase):
    def test_returns_success_rate_and_caps_at_168_buckets(self):
        now = int(time.time())
        buckets = []
        stats = {}
        for i in range(180):
            buckets, stats = probe_history._update_hourly_stats(
                buckets,
                ok=(i % 4 != 0),
                ms=120 if i % 4 != 0 else None,
                ts=now - (179 - i) * 3600,
            )
        self.assertEqual(len(buckets), 168)
        self.assertIn("success_rate_24h", stats)
        self.assertIn("success_rate_7d", stats)
        self.assertNotIn("uptime_24h", stats)
        self.assertNotIn("uptime_7d", stats)
        self.assertEqual(stats["success_rate_24h"], 75.0)
        self.assertEqual(stats["avg_ms_24h"], 120)
        self.assertEqual(stats["success_rate_7d"], 75.0)


class ProfileImportTests(unittest.TestCase):
    def _make_store(self, root: Path):
        return (
            patch.object(store, "DATA_DIR", root),
            patch.object(store, "RUNTIME_DIR", root / "rt"),
            patch.object(store, "LOGS_DIR", root / "logs"),
            patch.object(store, "SETTINGS_FILE", root / "settings.json"),
            patch.object(store, "SPLIT_TUN_FILE", root / "split.json"),
            patch.object(store, "STATE_FILE", root / "state.json"),
        )

    def test_rejects_invalid_schema_unknown_keys_and_empty_profile(self):
        cases = [
            {},
            {"schema": "wrong-v1", "settings": {"tun_mtu": 1400}},
            {"schema": "ga4ivpn-profile-v1"},
            {"schema": "ga4ivpn-profile-v1", "extra": 1, "settings": {"tun_mtu": 1400}},
            {"schema": "ga4ivpn-profile-v1", "version": 123, "settings": {"tun_mtu": 1400}},
            {"schema": "ga4ivpn-profile-v1", "settings": {"clash_api_secret": "12345678"}},
            {"schema": "ga4ivpn-profile-v1", "settings": "nope"},
            {"schema": "ga4ivpn-profile-v1", "split_tun": []},
        ]
        for body in cases:
            code, payload = daemon._validate_and_import_profile(body)
            self.assertEqual(code, 400, f"should reject {body}: {payload}")
            self.assertFalse(payload["ok"])

    def test_rolls_back_settings_and_split_tun_on_error_and_reload_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            patches = self._make_store(root)
            for p in patches:
                p.start()
            try:
                tmp_store = store.Store()
                orig_settings = tmp_store.save_settings({"tun_mtu": 1420, "sub_refresh_hours": 6})
                orig_split = tmp_store.save_split_tun({"enabled": True, "mode": "blacklist", "domain_suffix": ["ru"]})
                with patch.object(daemon, "STORE", tmp_store), \
                     patch.object(daemon.SUP, "store", tmp_store), \
                     patch.object(daemon.SUP, "is_running", return_value=True), \
                     patch.object(daemon.SUP, "reload_active", return_value={"ok": False, "error": "core crash"}):
                    # Bad split_tun value triggers ValueError rollback
                    code, _ = daemon._validate_and_import_profile({
                        "schema": "ga4ivpn-profile-v1",
                        "version": "2.3.2",
                        "settings": {"tun_mtu": 1350},
                        "split_tun": {"mode": "invalid"},
                    })
                    self.assertEqual(code, 400)
                    self.assertEqual(tmp_store.get_settings()["tun_mtu"], orig_settings["tun_mtu"])
                    self.assertEqual(tmp_store.get_split_tun()["domain_suffix"], orig_split["domain_suffix"])

                    # Valid values but reload_active() fails -> rollback BOTH
                    code, _ = daemon._validate_and_import_profile({
                        "schema": "ga4ivpn-profile-v1",
                        "version": "2.3.2",
                        "settings": {"tun_mtu": 1380, "sub_refresh_hours": 12},
                        "split_tun": {"enabled": True, "mode": "whitelist", "domain_suffix": ["example.com"]},
                    })
                    self.assertEqual(code, 400)
                    self.assertEqual(tmp_store.get_settings()["tun_mtu"], 1420)
                    self.assertEqual(tmp_store.get_settings()["sub_refresh_hours"], 6)
                    self.assertEqual(tmp_store.get_split_tun()["mode"], "blacklist")
                    self.assertEqual(tmp_store.get_split_tun()["domain_suffix"], ["ru"])
            finally:
                for p in patches:
                    p.stop()
