import hashlib
import io
import re
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
portable = runpy.run_path(str(ROOT / "packaging/portable.py"))


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_partial_download_cannot_poison_cache(self):
        spec = {"url":"https://example.test/fixture", "sha256":hashlib.sha256(b"valid").hexdigest()}
        path = self.root / "archive.zip"
        with patch("urllib.request.urlopen", side_effect=[io.BytesIO(b"short"), io.BytesIO(b"valid")]) as get:
            with self.assertRaisesRegex(ValueError, "Digest mismatch"):
                portable["fetch"](self.root, path.name, spec)
            self.assertFalse(path.exists())
            path.write_bytes(b"old partial file")
            portable["fetch"](self.root, path.name, spec)
            portable["fetch"](self.root, path.name, spec)
            self.assertEqual(get.call_count, 2)
        self.assertEqual(path.read_bytes(), b"valid")

    def test_application_includes_runtime_modules_without_user_data(self):
        gui = self.root / "build"
        gui.mkdir()
        for name in ("Ga4iVPN.exe","icu.skpk"):
            (gui / name).write_bytes(b"fixture")
        stage = self.root / "stage"
        portable["copy_application"](stage, gui)
        for path in (ROOT / "core").glob("*.py"):
            self.assertTrue((stage / "core" / path.name).is_file(), path.name)
        for guide in ("README.md", "README.en.md"):
            text = (stage / guide).read_text(encoding="utf-8")
            for path in re.findall(r"!\[[^\]]*\]\((docs/images/[^)]+)\)", text):
                self.assertTrue((stage / path).is_file(), path)
        for private in ["data","data-dev","tests",".git","skathi/node_modules"]:
            self.assertFalse((stage / private).exists())

    def test_zip_and_checksum_are_published_after_successful_compression_only(self):
        stage = self.root / "stage"
        stage.mkdir()
        (stage/"test.txt").write_text("first")
        output = self.root / "stage.zip"
        sha = portable["write_bundle"](stage, output)
        self.assertEqual(portable["digest"](output), sha)
        with ZipFile(output) as archive:
            self.assertEqual(set(archive.namelist()), {"stage/test.txt", "stage/manifest.json"})
        (stage/"test.txt").write_text("second")
        with patch("zipfile.ZipFile.write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            portable["write_bundle"](stage, output)
        self.assertEqual(portable["digest"](output), sha)
        self.assertEqual(output.with_suffix(".zip.sha256").read_text().strip(), sha + "  " + output.name)
