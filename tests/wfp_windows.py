"""Elevated CI only. Limit every deny rule to a dedicated test destination."""
import ipaddress
import json
import subprocess
import time
import os
from pathlib import Path
import socket
import sys
import unittest

from core import wfp, store
import test_relay_wire as wire


class ScopedGuard(wfp.Guard):
    targets = {4: "1.1.1.1", 6: "2606:4700:4700::1111"}

    def _add(self, layer, action, fields):
        if action == wfp.BLOCK:
            family = next(k[0] for k, v in wfp.LAYERS.items() if v == layer)
            fields = {"remote": ipaddress.ip_address(self.targets[family])}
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
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as dns:
                with self.assertRaises(PermissionError):
                    dns.sendto(b"test", ("1.1.1.1", 53))
            guard.apply(Path(sys.executable), "1.1.1.1", 443, 1)
            dial()
            guard.apply(Path(sys.executable), "2001:db8::1", 443)
            with self.assertRaises(PermissionError):
                dial()
        finally:
            guard.close()
        dial()



    def test_tun_exception_and_core_exit(self):
        self.assertEqual(os.environ.get("GITHUB_ACTIONS"), "true")
        store.verify_binaries()
        fixture = wire.WireTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        cmd = fixture.config("sing-box", True)
        path = Path(cmd[-1])
        cfg = json.loads(path.read_text())
        tun = cfg["inbounds"][0]
        guard = ScopedGuard()
        guard.targets = {4: "192.0.2.52", 6: "2001:db8::52"}
        tun.pop("route_exclude_address")
        tun.update(strict_route=False, route_address=["192.0.2.52/32", "2001:db8::52/128"])
        cfg["route"]["rules"] = []
        path.write_text(json.dumps(cfg))
        proc = subprocess.Popen(cmd, cwd=store.DEPS_DIR)
        try:
            for _ in range(100):
                self.assertIsNone(proc.poll(), "sing-box exited before TUN was ready")
                luid = wfp.interface_luid(tun["interface_name"])
                if luid:
                    break
                time.sleep(.1)
            self.assertTrue(luid)
            time.sleep(2)
            guard.apply(Path(cmd[0]), "192.0.2.1", 443, luid)
            for address in guard.targets.values():
                with socket.create_connection((address, 443), timeout=5) as client:
                    client.sendall(b"PING")
                    self.assertEqual(wire.read_exact(client, 4), b"PONG")
                self.assertIn((address, 443), fixture.peer.events)
            proc.kill()
            proc.wait(timeout=5)
            time.sleep(1)
            with self.assertRaises(PermissionError):
                socket.create_connection((guard.targets[4], 443), timeout=2).close()
        finally:
            guard.close()
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
