"""Exercise the actual ZIP on a disposable previous installation. No TUN, UI or UAC on CI."""
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

from core import updater, updates

BASES = {
    "2.13.8": "c98083e1c908f8f1b1237d2ce07a497096fb94d56adf366e70a8bfd927f8aea1",
    "2.13.9": "cc6a39699856918d716fcbf18c65f1e192a229d5c043f35141763d881c295369",
    "2.9.2": "5b2be1fb7dad0039957804c931e67c6ea9d62c55b60d1775ac1d82c92fca2625",
    "2.9.3": "210e1aa17e3c5bcfd03458254d91b48e870087468f376d6c02f4ff417b74697a",
}


def smoke(dst, data, expected):
    code = """
import launcher, daemon, probe_service, os
from pathlib import Path
from core import store, updates
assert store.DATA_DIR.resolve() == Path(os.environ["GA4I_DATA_DIR"]).resolve()
assert store.ROOT_DIR.resolve() == Path.cwd().resolve()
db = store.Store()
db.check_profile()
assert db.get_settings()["auto_connect"] is False
assert db.get_nodes()[0]["id"] == "fixture"
assert db.get_split_tun()["domain_suffix"] == ["example.org"]
assert db.get_prefs()["sound"] is False
store.verify_binaries()
print(updates.get_current_version())
"""
    result = subprocess.run([dst / "runtime/python.exe", "-I", "-B", "-c", code],
                            cwd=dst, env=dict(os.environ, GA4I_DATA_DIR=str(data), GA4I_DEV="0"),
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith(expected.encode()), result.stdout


def exercise(old, new, *, rollback=False):
    before = old.stem.split("-")[1]
    assert updater.digest(old) == BASES[before]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / f"Переход с {before}"
        with zipfile.ZipFile(old) as z:
            z.extractall(root)
        dst = root / old.stem
        assert updater.version(dst) == before
        version = new.stem.split("-")[1]
        src = updates._extract(new, root / "new", updater.digest(new), version)
        data = dst / "data"
        data.mkdir()
        fixtures = {
            "settings.json":{"auto_connect":False}, "nodes.json":[{"id":"fixture","name":"Тестовый сервер"}],
            "subscriptions.json":[{"name":"Тестовая группа", "url":"https://provider.test/sub"}],
            "split-tun.json":{"domain_suffix":["example.org"]}, "arcade.json":{"sound":False},
            "state.json":{"selected_node_id":"fixture"},
        }
        for name, content in fixtures.items():
            (data / name).write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        files = updater.verify_release(src)
        if rollback:
            baseline = updater.verify_release(dst)

            def fail_first_launch(dest, profile, expected=None):
                if expected:
                    (profile / "settings.json").write_text("interrupted migration", encoding="utf-8")
                    (profile / ".catalog-rollback.json").write_bytes(b"unfinished transaction")
                    raise RuntimeError("Simulated launch failure")
                assert updater.version(dest) == before
                assert not (profile / ".catalog-rollback.json").exists()

            with patch.object(updater, "launch", side_effect=fail_first_launch) as launches, \
                    patch.object(updater, "shortcuts"), patch.object(logging, "exception"):
                try:
                    updater.install(src, dst, data, files, data / "failed")
                except RuntimeError as exc:
                    assert "восстановлена" in str(exc), exc
                else:
                    raise AssertionError("Expected rollback")
                assert launches.call_count == 2
            assert updater.verify_release(dst) == baseline
            assert (data / "failed/failed-profile/.catalog-rollback.json").read_bytes() == b"unfinished transaction"
            for name in files.keys() - baseline.keys():
                assert not (dst / name).exists(), name
            for name, content in fixtures.items():
                assert json.loads((data / name).read_text(encoding="utf-8")) == content
            print(f"Verified binary and profile rollback to v{before}")
        with patch.object(updater, "launch", side_effect=smoke), patch.object(updater, "shortcuts"):
            updater.install(src, dst, data, files, data / "backup")
        assert updater.verify_release(dst) == files
        for name, content in fixtures.items():
            assert json.loads((data / name).read_text(encoding="utf-8")) == content
            assert json.loads((data / "backup/profile" / name).read_text(encoding="utf-8")) == content
        assert updater.version(data / "backup/files") == before
        print(f"Verified upgrade from v{before} to", version)


if __name__ == "__main__":
    old, new = map(Path, sys.argv[1:])
    exercise(old, new, rollback=old.stem.startswith("Ga4iVPN-2.13.9-"))
