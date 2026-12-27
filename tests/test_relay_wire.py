"""Real pinned Windows cores, synthetic SOCKS peers, no adapter or external server."""
import ipaddress
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest

from core import builders, store


def node(name, port):
    return dict(id=name, name=name,
                outbound_sb=dict(type="socks", server="127.0.0.1", server_port=port, version="5"),
                outbound_xr=dict(protocol="socks", settings=dict(address="127.0.0.1", port=port)))


def read_exact(sock, count):
    data = b""
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise ConnectionError("closed")
        data += part
    return data


OK = bytes.fromhex("050000017f0000010000")


def destination(sock):
    version, methods = read_exact(sock, 2)
    if version != 5 or 0 not in read_exact(sock, methods):
        raise ConnectionError("bad greeting")
    sock.sendall(b"\x05\x00")
    version, cmd, _, kind = read_exact(sock, 4)
    if (version, cmd) != (5, 1):
        raise ConnectionError("not SOCKS CONNECT")
    if kind == 3:
        host = read_exact(sock, read_exact(sock, 1)[0]).decode()
    else:
        host = str(ipaddress.ip_address(read_exact(sock, {1: 4, 4: 16}[kind])))
    return host, int.from_bytes(read_exact(sock, 2), "big")


class Peer(socketserver.BaseRequestHandler):
    """Emulate both hops inside a single connection. Never forward a packet."""
    def handle(self):
        sock = self.request
        sock.settimeout(3)
        try:
            self.server.events.append(destination(sock))
            if self.server.fail == "relay":
                return
            sock.sendall(OK)
            self.server.events.append(destination(sock))
            if self.server.fail == "exit":
                return
            sock.sendall(OK)
            if read_exact(sock, 4) == b"PING":
                sock.sendall(b"PONG")
        except OSError:
            pass


def exchange(port, addr, dns=False, aaaa=False):
    ip = ipaddress.ip_address(addr)
    with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
        client.sendall(b"\x05\x01\x00")
        if read_exact(client, 2) != b"\x05\x00":
            return False
        payload = b"PING"
        if dns:
            # DNS-over-TCP A query for wire.test
            query = bytes.fromhex("123401000001000000000000047769726504746573740000010001")
            if aaaa:
                query = query[:-4] + bytes.fromhex("001c0001")
            payload = len(query).to_bytes(2, "big") + query
        client.sendall(b"\x05\x01\x00" + (b"\x01" if ip.version == 4 else b"\x04")
                       + ip.packed + (53 if dns else 443).to_bytes(2, "big") + payload)
        if read_exact(client, 4)[1] != 0:
            return False
        read_exact(client, 6)
        if aaaa:
            return read_exact(client, int.from_bytes(read_exact(client, 2), "big"))
        return read_exact(client, 4) == b"PONG"


@unittest.skipUnless(os.name == "nt" and (store.DEPS_DIR / "xray.exe").exists(), "requires pinned Windows deps")
class WireTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.verify_binaries()

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.peer = self.enterContext(socketserver.ThreadingTCPServer(("127.0.0.1", 0), Peer))
        self.peer.daemon_threads = True
        self.peer.events = []
        self.peer.fail = None
        thread = threading.Thread(target=self.peer.serve_forever, args=(.03,), daemon=True)
        thread.start()
        self.addCleanup(self.peer.shutdown)
        # Any TCP connection here is a direct Exit leak, even if SOCKS fails.
        self.trap = self.enterContext(socket.socket())
        self.trap.bind(("127.0.0.1", 0))
        self.trap.listen()
        self.trap.settimeout(.12)
        self.exit_port = self.trap.getsockname()[1]
        self.relay = node("relay", self.peer.server_address[1])
        self.exit = node("exit", self.exit_port)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def config(self, engine, tun, mode="full_tunnel", dns=False, ipv6="auto"):
        settings = store.default_settings()
        settings["ipv6_mode"] = ipv6
        settings.update(local_mixed_port=self.port, local_socks_port=self.port + 1 if tun else self.port)
        args = dict(tun_mode=tun, routing_profile="ru_relay", relay_node=self.relay, split_mode=mode)
        split = store.default_split_tun()
        if mode == "custom_split":
            split.update(presets=["telegram", "steam"], route_overrides=[
                dict(kind="domain", value="wire.test", target="proxy"),
                dict(kind="ip", value="192.0.2.52", target="proxy")])
        if engine == "sing-box":
            cfg, _ = builders.build_singbox_config([self.relay, self.exit], "exit", split, settings,
                                                    **args)
            cfg.pop("experimental")  # no clash listener
        else:
            cfg = builders.build_xray_config(self.exit, split, settings, **args)
        if dns:
            # Keep production routing and DNS. Feed packets through SOCKS instead of Windows TUN.
            listener = cfg["inbounds"][1]
            listener["tag"] = "tun-in"
            listener["listen_port" if engine == "sing-box" else "port"] = self.port
            cfg["inbounds"] = [listener]
        path = self.tmp / "config.json"
        path.write_text(json.dumps(cfg), encoding="utf8")
        return [str(store.DEPS_DIR / (engine + ".exe")), "run", "-c", str(path)]

    def test_tun_configs_parse_without_starting_tun(self):
        for engine in ("sing-box", "xray"):
            for mode in ("full_tunnel", "ru_direct_relay", "custom_split"):
                with self.subTest(engine=engine, mode=mode):
                    cmd = self.config(engine, True, mode, ipv6="off" if mode == "custom_split" else "auto")
                    cmd[1:2] = ["check"] if engine == "sing-box" else ["run", "-test"]
                    result = subprocess.run(cmd, capture_output=True, timeout=15, cwd=store.DEPS_DIR)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def exercise(self, engine, dns=False, blocked=False):
        log = self.enterContext((self.tmp / (engine + ".log")).open("w+b"))
        proc = subprocess.Popen(self.config(engine, dns, dns=dns, ipv6="off" if blocked else "auto"), cwd=store.DEPS_DIR, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    log.seek(0)
                    self.fail(log.read())
                try:
                    socket.create_connection(("127.0.0.1", self.port), timeout=.05).close()
                    break
                except OSError:
                    time.sleep(.04)
            else:
                self.fail("SOCKS listener not ready")
            if blocked:
                try:
                    passed = exchange(self.port, "2606:4700:4700::1111")
                except OSError:
                    passed = False
                self.assertFalse(passed)
                answer = exchange(self.port, "192.0.2.53", dns=True, aaaa=True)
                self.assertEqual(answer[:2], bytes.fromhex("1234"))
                self.assertTrue(answer[2] & 128)
                self.assertEqual(answer[3] & 15, 0)
                self.assertEqual(answer[6:8], bytes(2))
                self.assertEqual(self.peer.events, [])
                self.assertTrue(exchange(self.port, "1.1.1.1"))
                self.assertIn(("1.1.1.1", 443), self.peer.events)
                self.peer.events.clear()
            if dns:
                try:
                    exchange(self.port, "192.0.2.53", dns=True)
                except OSError:
                    pass  # The fake peer deliberately closes instead of serving TLS.
                self.assertEqual(self.peer.events[:2], [("127.0.0.1", self.exit_port), ("1.1.1.1", 443)])
                with self.assertRaises(socket.timeout):
                    self.trap.accept()[0].close()
                return
            for failure in (None, "relay", "exit", None):
                for addr in ("192.0.2.52", "2001:db8::52"):
                    with self.subTest(engine=engine, failure=failure, addr=addr):
                        self.peer.events.clear()
                        self.peer.fail = failure
                        try:
                            passed = exchange(self.port, addr)
                        except OSError:
                            passed = False
                        with self.assertRaises(socket.timeout):
                            self.trap.accept()[0].close()
                        self.assertTrue(self.peer.events)
                        self.assertEqual(self.peer.events[0], ("127.0.0.1", self.exit_port))
                        if failure != "relay":
                            self.assertIn((addr, 443), self.peer.events)
                        self.assertEqual(passed, failure is None)
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_ipv6_off_rejects_literal_and_answers_aaaa_locally(self):
        for engine in ("sing-box", "xray"):
            with self.subTest(engine=engine):
                self.peer.events.clear()
                self.exercise(engine, dns=True, blocked=True)

    def test_dns_over_chain(self):
        for engine in ("sing-box", "xray"):
            with self.subTest(engine=engine):
                self.peer.events.clear()
                self.exercise(engine, dns=True)

    def test_sing_box(self):
        self.exercise("sing-box")

    def test_xray(self):
        self.exercise("xray")
