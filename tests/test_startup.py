import os
import runpy
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core import store, supervisor


class FirstRunTests(unittest.TestCase):
    def test_parallel_processes_share_one_token_even_after_interrupted_creation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "api_token.txt"
        path.touch()
        env = dict(os.environ, GA4I_DEV="0", GA4I_DATA_DIR=str(root))
        code = ("from core.rpc import get_or_create_token; import sys; "
                "sys.stdin.readline(); print(get_or_create_token())")
        workers = [self.enterContext(subprocess.Popen(
            [sys.executable, "-B", "-c", code], cwd=store.ROOT_DIR, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))) for _ in range(4)]
        for proc in workers:
            proc.stdin.write("go\n")
            proc.stdin.flush()
        results = [proc.communicate(timeout=15)[0].strip() for proc in workers]
        self.assertTrue(all(proc.returncode == 0 for proc in workers))
        self.assertEqual(len(path.read_text()), 48)
        self.assertTrue(all(value == path.read_text() for value in results))
        self.assertFalse(list(root.glob("*.tmp")))


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = Mock()
        self.db.get_settings.return_value = {"auto_switch": {"enabled": True}, "auto_connect": True}
        self.db.get_state.return_value = {}
        self.enterContext(patch("core.rpc.get_or_create_token", return_value="test"))
        self.enterContext(patch.object(store, "Store", return_value=self.db))
        self.enterContext(patch.object(store, "verify_binaries"))
        self.enterContext(patch.object(supervisor, "CORE_PID_FILE", self.root / "core.pid"))
        self.reap = self.enterContext(patch.object(supervisor, "stop_orphan"))
        supervisor.CORE_PID_FILE.write_text("123456")

    def load(self, name):
        return runpy.run_path(str(store.ROOT_DIR / name))["main"].__globals__

    def busy_port(self):
        listener = self.enterContext(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        return listener.getsockname()[1]

    def test_import_and_duplicate_daemon_do_not_touch_existing_connection(self):
        env = self.load("daemon.py")
        env.update(DATA_DIR=self.root, DAEMON_PORT=self.busy_port(), harden_data_dir=Mock(return_value=True),
                   _shutdown_all=Mock(), _auto_connect_on_boot=Mock())
        env["SUP"].start_background_balancer = Mock()
        self.reap.assert_not_called()
        with self.assertRaises(OSError):
            env["main"]()
        self.reap.assert_not_called()
        self.assertEqual(supervisor.CORE_PID_FILE.read_text(), "123456")
        env["_auto_connect_on_boot"].assert_not_called()
        env["_shutdown_all"].assert_not_called()
        env["SUP"].start_background_balancer.assert_not_called()

    def test_owning_daemon_retains_orphan_cleanup(self):
        env = self.load("daemon.py")
        env.update(DATA_DIR=self.root, DAEMON_PORT=0, harden_data_dir=Mock(return_value=True),
                   _install_shutdown_handlers=Mock(), _shutdown_all=Mock())
        self.db.get_settings.return_value = {}
        with patch.object(env["ExclusiveThreadingHTTPServer"], "serve_forever"):
            env["main"]()
        self.reap.assert_called_once_with(123456)
        env["_shutdown_all"].assert_called_once_with(None)
        self.assertFalse(supervisor.CORE_PID_FILE.exists())

    def test_duplicate_probe_service_preserves_in_flight_measurements(self):
        env = self.load("probe_service.py")
        env.update(PROBE_PORT=self.busy_port(), cleanup_stale_probe_configs=Mock(), stop_active_probes=Mock())
        with self.assertRaises(OSError):
            env["main"]()
        env["cleanup_stale_probe_configs"].assert_not_called()
        env["stop_active_probes"].assert_not_called()

    def test_auto_connect_rechecks_user_intent_after_health_request(self):
        env = self.load("daemon.py")
        sup = env["SUP"]
        sup.start = Mock()
        sup.trigger_balancer = Mock()
        sup._stop_watchdog.wait = Mock(return_value=False)
        env.update(is_admin=lambda: True, is_service_up=lambda *a: True)
        self.db.get_settings.return_value["auto_connect"] = False
        env["_auto_connect_on_boot"](sup._generation)
        sup.start.assert_not_called()
        sup.trigger_balancer.assert_not_called()

        self.db.get_settings.return_value["auto_connect"] = True
        def intervene(*args):
            sup._cancel_scan("user stop")
            return True
        env["is_service_up"] = intervene
        env["_auto_connect_on_boot"](sup._generation)
        sup.start.assert_not_called()
        sup.trigger_balancer.assert_not_called()

        env["is_service_up"] = lambda *a: True
        env["_auto_connect_on_boot"](sup._generation)
        sup.trigger_balancer.assert_called_once_with(connect_if_idle=True, source="startup")
