"""Elevated CI only. Limit every deny rule to a dedicated test destination."""
import ipaddress
import os
from pathlib import Path
import socket
import sys
import unittest

from core import wfp


class ScopedGuard(wfp.Guard):
    def _add(self, layer, action, fields):
        if action == wfp.BLOCK:
            family = next(k[0] for k, v in wfp.LAYERS.items() if v == layer)
            fields = {"remote": ipaddress.ip_address("1.1.1.1" if family == 4 else "2606:4700:4700::1111")}
        return super()._add(layer, action, fields)


def dial():
    with socket.create_connection(("1.1.1.1", 443), timeout=3):
        pass


class LiveWfp(unittest.TestCase):
    def test_scoped_windows_policy(self):
        self.assertEqual(os.environ.get("GITHUB_ACTIONS"), "true")
        dial()
        guard = ScopedGuard()
        try:
            guard.apply(Path(sys.executable), "192.0.2.1", 443)
            self.assertTrue(guard.active)
            with self.assertRaises(PermissionError):
                dial()
            guard.apply(Path(sys.executable), "1.1.1.1", 443, 1)
            dial()
            guard.apply(Path(sys.executable), "2001:db8::1", 443)
            with self.assertRaises(PermissionError):
                dial()
        finally:
            guard.close()
        dial()


if __name__ == "__main__":
    unittest.main()
