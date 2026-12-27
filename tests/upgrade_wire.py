"""Exercise the actual ZIP on a disposable v2.9.2 installation. No TUN, UI or UAC on CI."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

from core import updater, updates

BASE = "5b2be1fb7dad0039957804c931e67c6ea9d62c55b60d1775ac1d82c92fca2625"


def smoke(dst, data, expected):
    code = """
import launcher, daemon, probe_service
from core import store, updates
store.verify_binaries()
print(updates.get_current_version())
"""
    result = subprocess.run([dst / "runtime/python.exe", "-I", "-B", "-c", code],
                            cwd=dst, env=dict(os.environ, GA4I_DATA_DIR=str(data)),
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith(expected.encode()), result.stdout


def exercise(old, new):
    assert updater.digest(old) == BASE
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "Переход с 2.9.2"
        with zipfile.ZipFile(old) as z:
            z.extractall(root)
        dst = root / old.stem
        assert updater.version(dst) == "2.9.2"
        version = new.stem.split("-")[1]
        src = updates._extract(new, root / "new", updater.digest(new), version)
        data = dst / "data"
        data.mkdir()
        (data / "settings.json").write_text('{"auto_connect":false}')
        with patch.object(updater, "launch", side_effect=smoke), patch.object(updater, "shortcuts"):
            updater.install(src, dst, data, updater.verify_release(src), data / "backup")
        assert updater.verify_release(dst) == updater.verify_release(src)
        assert not json.loads((data / "settings.json").read_text())["auto_connect"]
        assert updater.version(data / "backup/files") == "2.9.2"
        print("Verified upgrade from v2.9.2 to", version)


if __name__ == "__main__":
    exercise(*map(Path, sys.argv[1:]))
