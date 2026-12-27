import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from core import builders, geo_rules as geo, store


class GeoTests(unittest.TestCase):
    def setUp(self):
        cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(geo, "CACHE", cache))
        self.enterContext(patch.object(geo, "_errors", {}))
        self.get = self.enterContext(patch.object(geo.requests.Session, "get", side_effect=OSError("offline")))
        self.split = store.default_split_tun()
        self.specs, self.tags = builders._collect_rule_sets(self.split, store.default_settings())
        self.ip = self.specs[0]["url"]
        self.seed = geo.BUNDLE / "geoip-ru.srs"

    def route(self):
        rules, final = builders._build_sb_split_rules(self.split, self.tags, "Imported")
        return dict(rules=rules, final=final, rule_set=geo.prepare(self.specs))

    def response(self, data):
        res = MagicMock(status_code=200)
        res.iter_content.return_value = [data]
        self.get.side_effect = None
        self.get.return_value.__enter__.return_value = res

    def test_all_presets_offline(self):
        self.split["countries"] = [c["code"] for c in store.COUNTRY_PRESETS]
        specs, tags = builders._collect_rule_sets(self.split, store.default_settings())
        self.assertEqual(len(tags), 7)
        local = geo.prepare(specs)
        self.assertTrue(all(r["type"] == "local" for r in local))
        self.get.assert_not_called()
        config = {"route": {"rule_set": local}}
        subprocess.run([store.DEPS_DIR / "sing-box.exe", "check", "-c", "stdin"],
                       input=json.dumps(config).encode(), check=True, capture_output=True, timeout=8)

    def test_no_silent_fallback_or_custom_url_mix(self):
        custom = [dict(tag="geoip-ru", url="https://mirror.invalid/geoip-ru.srs")]
        with self.assertRaises(geo.Missing):
            geo.prepare(custom)
        self.assertIn("автоповтор", geo.status(custom, {})[0])
        self.assertEqual(self.route()["rule_set"][0]["path"], str(self.seed))

    def test_weekly_cache_and_retry(self):
        geo.maintain(self.specs[:1], lambda: False)
        self.assertIn("автоповтор", geo.status(self.specs, self.route())[0])
        self.response(self.seed.read_bytes())
        geo.refresh(self.ip)
        self.assertEqual(self.get.call_count, 1)
        with patch.object(geo.time, "time", return_value=geo._errors[self.ip]+1):
            geo.maintain(self.specs[:1], lambda: False)
        self.assertEqual(self.get.call_count, 2)
        geo.maintain(self.specs[:1], lambda: False)
        self.assertEqual(self.get.call_count, 2)
        path, stamp = geo._cached(self.ip)
        self.assertEqual(path.parent, geo.CACHE)
        self.assertEqual(path.read_bytes(), self.seed.read_bytes())
        with patch.object(geo.time, "time", return_value=stamp+geo.WEEK+1):
            geo.maintain(self.specs[:1], lambda: False)
        self.assertEqual(self.get.call_count, 3)

    def test_bad_update_preserves_cache_and_corruption_uses_seed(self):
        self.response(self.seed.read_bytes())
        geo.refresh(self.ip)
        good = geo._cached(self.ip)
        self.assertIsNotNone(good[0])
        self.response(b"SRS\x03invalid")
        geo.refresh(self.ip)
        self.assertIn(self.ip, geo._errors)
        self.assertEqual(geo._cached(self.ip), good)
        good[0].write_bytes(b"corrupt")
        self.assertEqual(self.route()["rule_set"][0]["path"], str(self.seed))

    def test_yandex_geo_only_both_families_and_override(self):
        self.split["domain_suffix"] = []
        answers = [(socket.AF_INET, 1, 0, "", ("213.180.204.186", 443)),
                   (socket.AF_INET6, 1, 0, "", ("2a02:6b8::186", 443, 0, 0))]
        with patch.object(socket, "getaddrinfo", return_value=answers):
            lines = geo.diagnose(self.route(), "Music.Yandex.RU.")
            self.assertEqual(len(lines), 2)
            for line in lines:
                self.assertIn("DIRECT", line)
                self.assertIn("geoip-ru", line)
                self.assertIn("geosite-category-ru", line)
            self.split["proxy_override_domains"] = ["yandex.ru"]
            self.assertIn("VPN", geo.diagnose(self.route(), "music.yandex.ru")[0])
            self.split["proxy_override_domains"] = []
            self.split["mode"] = "whitelist"
            self.assertIn("VPN", geo.diagnose(self.route(), "api.music.yandex.net")[0])

    def test_ip_and_default(self):
        self.assertIn("VPN", geo.diagnose(self.route(), "1.1.1.1")[0])
        self.split["ip_cidr"] = ["1.1.1.0/24"]
        self.assertIn("DIRECT", geo.diagnose(self.route(), "1.1.1.1")[0])
        with self.assertRaises(ValueError):
            geo.diagnose(self.route(), "https://music.yandex.ru/")

    def test_disabled_and_bad_names(self):
        self.split["geosites"] = ["../../file"]
        with self.assertRaises(ValueError):
            builders._collect_rule_sets(self.split, {})
        self.split["enabled"] = False
        self.assertEqual(builders._collect_rule_sets(self.split, {}), ([], []))
