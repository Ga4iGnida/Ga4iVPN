import copy
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import builders, store, updates
from core.supervisor import Supervisor


class StabilityIII(unittest.TestCase):
    def test_roundtrip_preserves_manual_rules(self):
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(
                store, DATA_DIR=Path(tmp), LOGS_DIR=Path(tmp)/"logs", RUNTIME_DIR=Path(tmp)/"runtime",
                SPLIT_TUN_FILE=Path(tmp)/"rules.json"):
            db = store.Store()
            base = dict(process_name=["Telegram.exe"], domain_suffix=["steamcommunity.com"])
            saved = db.save_split_tun(dict(**base, presets=["steam", "telegram", "steam"], route_overrides=[
                dict(kind="domain", target="direct", value="SITE.RU"),
                dict(kind="domain", target="proxy", value="site.ru."),
                dict(kind="ip", target="proxy", value="2001:0db8::1")]))
            self.assertEqual(saved, db.get_split_tun())
            self.assertEqual(saved["presets"], ["steam", "telegram"])
            self.assertEqual(len(saved["route_overrides"]), 2)
            self.assertEqual(saved["route_overrides"][0]["target"], "proxy")
            self.assertEqual(saved["route_overrides"][1]["value"], "2001:db8::1")
            saved.update(presets=[], route_overrides=[])
            self.assertEqual(db.save_split_tun(saved), {**store.default_split_tun(), **base})

    def test_invalid_quick_rules_do_not_write(self):
        with patch.object(store, "ensure_dirs"), patch.object(store, "save_json") as save:
            db = store.Store()
            for kind, value in [("ip", "::/0"), ("process", "regexp:.*exe"), ("process", "../x.exe"),
                                ("domain", "*.ru"), ("suffix", "ru")]:
                with self.assertRaises(ValueError):
                    db.save_split_tun(dict(route_overrides=[dict(kind=kind, value=value, target="direct")]))
            with self.assertRaises(ValueError):
                db.save_split_tun(dict(presets=["unknown"]))
            save.assert_not_called()

    def test_priority_and_presets_in_both_modes(self):
        for mode in ("blacklist", "whitelist"):
            sp = dict(mode=mode, presets=["telegram", "discord", "steam"], domain_suffix=["ru"],
                      process_name=["Telegram.exe"], ip_cidr=["0.0.0.0/0"], route_overrides=[
                          dict(kind="ip", value="192.0.2.1", target="proxy"),
                          dict(kind="domain", value="music.yandex.ru", target="direct")])
            original = copy.deepcopy(sp)
            sb, _ = builders._build_sb_split_rules(sp, [], "ChainExit")
            xr = builders._build_xray_split_rules(sp)
            self.assertEqual(sb[3], dict(domain=["music.yandex.ru"], outbound="direct"))
            self.assertEqual(xr[3]["domain"], ["full:music.yandex.ru"])
            self.assertEqual(sb[4]["ip_cidr"], ["192.0.2.1/32"])
            self.assertEqual(xr[4]["ip"], ["192.0.2.1/32"])
            for name in ("Telegram.exe", "Discord.exe", "steam.exe"):
                direct = name == "steam.exe"
                self.assertEqual(next(r["outbound"] for r in sb if name in r.get("process_name", [])),
                                 "direct" if direct else "ChainExit")
                self.assertEqual(next(r["outboundTag"] for r in xr if name in r.get("process", [])),
                                 "direct" if direct else "proxy")
            self.assertEqual(builders._build_sb_dns(sp, [])["rules"][0]["server"], "local")
            self.assertEqual(builders._build_xray_dns(sp)["servers"][0]["domains"], ["full:music.yandex.ru"])
            self.assertEqual(sp, original)

    def test_ipv6_matrix(self):
        node = dict(id="exit", name="exit",
                    outbound_sb=dict(type="socks", server="127.0.0.1", server_port=1234, version="5"),
                    outbound_xr=dict(protocol="socks", settings=dict(address="127.0.0.1", port=1234)))
        for mode, native, split, block in (("auto", False, True, True), ("auto", True, True, False),
                                          ("auto", False, False, False), ("off", True, False, True),
                                          ("on", False, True, False)):
            with self.subTest(mode=mode, native=native, split=split):
                settings = dict(store.default_settings(), ipv6_mode=mode, tun_address=["172.19.0.1/30"])
                sp = dict(enabled=split, domain_suffix=["ru"])
                sb, _ = builders.build_singbox_config([node], "exit", sp, settings, direct_ipv6=native)
                xr = builders.build_xray_config(node, sp, settings, direct_ipv6=native)
                self.assertTrue(any(":" in a for a in sb["inbounds"][0]["address"]))
                self.assertIn("8000::/1", xr["inbounds"][0]["settings"]["autoSystemRoutingTable"])
                self.assertEqual(sb["route"]["rules"][2].get("action") == "reject", block)
                self.assertEqual(xr["routing"]["rules"][2]["outboundTag"] == "block", block)
                self.assertEqual(xr["dns"].get("queryStrategy") == "UseIPv4", block)
                self.assertEqual(sb["dns"]["strategy"] == "ipv4_only", block)
                if mode == "on":
                    self.assertEqual(xr["dns"]["servers"][0]["queryStrategy"], "UseIPv4")
                    self.assertEqual(sb["dns"]["rules"][0]["domain_suffix"], ["ru"])
                    self.assertEqual(sb["dns"]["rules"][0]["query_type"], ["AAAA"])

    def test_direct_errors_ignored_proxy_dns_failures_wake_balancer(self):
        sup = Supervisor(Mock())
        sup.store.get_settings.return_value = {"auto_switch": {"enabled": True}}
        sup.is_running = Mock(return_value=True)
        sup._set_balancer_action = Mock()
        err = b"ERROR dns: exchange failed for site.ru. IN A: i/o timeout"
        with patch("core.supervisor.time.monotonic", return_value=2):
            for _ in range(3):
                sup._record_core_log_line(err + b" outbound/direct")
            self.assertFalse(sup._proxy_err_ts)
            for _ in range(6):
                sup._record_core_log_line(err)
            sup._set_balancer_action.assert_called_once()
            self.assertTrue(sup._balancer_wake.is_set())

    def test_dev_version_and_isolation(self):
        with patch.object(store, "DEV_MODE", True), patch.object(updates.subprocess, "run") as git:
            updates._dev_version.cache_clear()
            self.addCleanup(updates._dev_version.cache_clear)
            git.return_value.stdout = b"v2.13.1-0-g123abc\n"
            self.assertEqual(updates.get_current_version(), "2.13.1-0-g123abc DEV")
        if (store.ROOT_DIR / ".git").exists():
            subprocess.run([sys.executable, "-c", """
from core import store
assert store.DEV_MODE and store.DATA_DIR == store.ROOT_DIR / "data-dev"
assert (store.DAEMON_PORT, store.PROBE_PORT) == (18777, 18778)
s = store.default_settings()
assert not s["kill_switch"] and not s["auto_connect"]
assert s["local_mixed_port"] == 11809 and s["local_socks_port"] == 11808
assert s["clash_api_listen"] == "127.0.0.1:19091"
"""], cwd=store.ROOT_DIR, env=dict(os.environ, GA4I_DEV="1"), check=True, timeout=10)
