import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import netprobe, store
from core.parsers import parse_text_or_config
from core.subscriptions import sync_nodes


class PortableTests(unittest.TestCase):
    def test_settings_cannot_choose_executables(self):
        fake = dict.fromkeys(store.CORE_FILES, "other.exe")
        with patch.object(store, "ensure_dirs"), patch.object(store, "load_json", return_value=fake), \
             patch.object(store, "save_json"):
            obj = store.Store()
            for settings in (obj.get_settings(), obj.save_settings(fake)):
                for key, name in store.CORE_FILES.items():
                    self.assertEqual(settings[key], str(store.DEPS_DIR / name))

    def test_modified_binary_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DEPS_DIR", Path(tmp)):
            (Path(tmp) / "sing-box.exe").write_bytes(b"invalid")
            with self.assertRaisesRegex(RuntimeError, "Контрольная сумма"):
                store.verify_binaries()

    def test_physical_interface_cache_expires(self):
        with patch.object(netprobe, "_interface_until", 0), patch.object(netprobe, "_interface", {}), \
             patch.object(netprobe, "_detect_interface", return_value={"ip": "192.0.2.1"}) as detect, \
             patch.object(netprobe.time, "monotonic", return_value=1) as clock:
            netprobe.detect_physical_interface()["ip"] = ""
            self.assertEqual(netprobe.detect_physical_interface()["ip"], "192.0.2.1")
            detect.assert_called_once()
            clock.return_value = 32
            netprobe.detect_physical_interface()
            self.assertEqual(detect.call_count, 2)


class RefreshTests(unittest.TestCase):
    def test_update_uuid_remove_expired_preserve_manual(self):
        sub = {"name": "group"}
        nodes = [{"id": "manual", "group": "group", "source_id": "manual"}]
        first = "vless://00000000-0000-4000-8000-000000000001@example.org:443#one"
        second = first.replace("1@", "2@")
        expired = first.replace("#one", "#two")
        self.assertEqual(sync_nodes(nodes, sub, parse_text_or_config(first + chr(10) + expired, "group")), 2)
        nodes[1]["engine"] = "xray"
        self.assertEqual(sync_nodes(nodes, sub, parse_text_or_config(second, "group")), 0)
        self.assertEqual(len(nodes), 2)
        self.assertEqual(nodes[0]["id"], "manual")
        self.assertEqual(nodes[1]["engine"], "xray")
        self.assertTrue(nodes[1]["outbound_sb"]["uuid"].endswith("2"))
        self.assertEqual(sub["count"], 1)

    def test_empty_response_preserves_previous_snapshot(self):
        nodes = [{"id": "first", "source_id": "old"}]
        with self.assertRaises(ValueError):
            sync_nodes(nodes, {"source_id": "old", "name": "a"}, [])
        self.assertEqual(len(nodes), 1)
