import io
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from core import updater, updates


class UpdateTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src, self.dst = base / "new", base / "С пробелами"
        self.data = self.dst / "data"
        self.data.mkdir(parents=True)
        self.backup = self.data / "backups/test"
        self.keep = self.data / "settings.json"
        self.keep.write_bytes(b"untouched")
        self.files = {}
        for name in sorted(updater.REQUIRED):
            for root, ver in [(self.src, "2.9.3"), (self.dst, "2.9.2")]:
                if name == "core/updater.py" and root == self.dst:
                    continue
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(json.dumps({"version": ver}).encode())
            self.files[name] = updater.digest(self.src / name)
        (self.src / "manifest.json").write_text(json.dumps(self.files))
        self.files = updater.verify_release(self.src)
        self.links = self.enterContext(patch.object(updater, "shortcuts"))
        self.launch = self.enterContext(patch.object(updater, "launch"))
        self.enterContext(patch.object(updater, "report"))

    def install(self):
        updater.install(self.src, self.dst, self.data, self.files, self.backup)

    def test_backup_install_and_health(self):
        self.install()
        self.assertEqual(updater.version(self.dst), "2.9.3")
        self.assertEqual(updater.version(self.backup / "files"), "2.9.2")
        self.assertEqual((self.backup / "profile/settings.json").read_bytes(), b"untouched")
        self.launch.assert_called_once_with(self.dst, self.data, "2.9.3")
        self.assertEqual([c.args[-1] for c in self.links.call_args_list], ["save", "repair"])
        self.assertEqual(self.keep.read_bytes(), b"untouched")

    def test_health_failure_restores_old_and_removes_new(self):
        self.launch.side_effect = [RuntimeError("unhealthy"), None]
        with self.assertLogs(level=logging.ERROR), self.assertRaisesRegex(RuntimeError, "восстановлена"):
            self.install()
        self.assertEqual(updater.version(self.dst), "2.9.2")
        self.assertFalse((self.dst / "core/updater.py").exists())
        self.launch.assert_called_with(self.dst, self.data)
        self.assertEqual(self.links.call_args.args[-1], "restore")
        self.assertEqual(self.keep.read_bytes(), b"untouched")

    def test_failed_migration_restores_originals_and_keeps_changed_profile_for_review(self):
        catalog = self.data / "nodes.json"
        catalog.write_bytes(b"old-catalog")
        unrelated = self.data / "notes.txt"
        unrelated.write_bytes(b"private")

        def launch(dst, data, expected=None):
            if expected:
                self.keep.write_bytes(b"changed by new launcher")
                catalog.unlink()
                raise RuntimeError("unhealthy after migration")
            self.assertEqual(self.keep.read_bytes(), b"untouched")
            self.assertEqual(catalog.read_bytes(), b"old-catalog")

        self.launch.side_effect = launch
        with self.assertLogs(level=logging.ERROR), self.assertRaisesRegex(RuntimeError, "восстановлена"):
            self.install()
        self.assertEqual((self.backup / "failed-profile/settings.json").read_bytes(), b"changed by new launcher")
        self.assertEqual(unrelated.read_bytes(), b"private")
        self.assertEqual(self.launch.call_count, 2)

    def test_rollback_of_first_launch_isolates_new_profile_and_unfinished_journal(self):
        self.keep.unlink()
        created = ("settings.json", "arcade.json", ".catalog-rollback.json")

        def launch(dst, data, expected=None):
            if expected:
                for name in created:
                    (data / name).write_bytes(b"new")
                (data / "notes.txt").write_bytes(b"keep")
                raise RuntimeError("interrupted first run")
            for name in created:
                self.assertFalse((data / name).exists())
                self.assertEqual((self.backup / "failed-profile" / name).read_bytes(), b"new")
            self.assertEqual((data / "notes.txt").read_bytes(), b"keep")

        self.launch.side_effect = launch
        with self.assertLogs(level=logging.ERROR), self.assertRaisesRegex(RuntimeError, "восстановлена"):
            self.install()
        self.assertEqual(self.launch.call_count, 2)

    def test_rollback_restores_preexisting_journal_used_by_failed_launch(self):
        journal = self.data / ".catalog-rollback.json"
        journal.write_bytes(b"previous")

        def launch(dst, data, expected=None):
            if expected:
                journal.unlink()
                raise RuntimeError("interrupted after recovery")
            self.assertEqual(journal.read_bytes(), b"previous")

        self.launch.side_effect = launch
        with self.assertLogs(level=logging.ERROR), self.assertRaisesRegex(RuntimeError, "восстановлена"):
            self.install()
        self.assertEqual(self.launch.call_count, 2)

    def test_partial_backup_index_does_not_prevent_auto_restart(self):
        write = Path.write_text

        def fail_index(path, content, **kwargs):
            write(path, content[:1], **kwargs)
            raise OSError("disk full")

        (self.src.parent / "go").touch()
        argv = ["updater", "--auto", "--target", str(self.dst), "--data", str(self.data)]
        with patch("sys.argv", argv), patch.object(updater, "SOURCE", self.src), \
                patch.object(updater, "idle", return_value=True), patch.object(updater.time, "sleep"), \
                patch.object(logging, "basicConfig"), patch.object(Path, "write_text", fail_index), \
                self.assertRaisesRegex(OSError, "disk full"):
            updater.main()
        # main() expands short Windows paths such as RUNNER~1.
        self.launch.assert_called_once_with(self.dst.resolve(), self.data.resolve())
        self.assertEqual(updater.version(self.dst), "2.9.2")
        self.assertFalse(list((self.data / "backups").glob("*/changes.json")))

    def test_damaged_profile_backup_never_overwrites_the_only_remaining_copy(self):
        def launch(*args):
            self.keep.write_bytes(b"new")
            (self.backup / "profile/settings.json").write_bytes(b"not the original")
            raise RuntimeError("failed")

        self.launch.side_effect = launch
        with self.assertLogs(level=logging.ERROR), self.assertRaisesRegex(RuntimeError, "settings.json"):
            self.install()
        self.assertEqual(self.keep.read_bytes(), b"new")
        self.launch.assert_called_once()

    def test_manifest_rejects_case_collisions_and_invalid_entries(self):
        manifest = self.src / "manifest.json"
        original = json.loads(manifest.read_text())
        for extra in [{"Launcher.py":original["launcher.py"]}, {"MANIFEST.JSON":"a"*64},
                      {"core/store.py":None}, {"missing":"bad"}]:
            with self.subTest(extra=extra):
                manifest.write_text(json.dumps({**original, **extra}))
                with self.assertRaises(ValueError):
                    updater.verify_release(self.src)
        manifest.write_text(json.dumps(original)[:-1] + ', "launcher.py":"' + original["launcher.py"] + '"}')
        with self.assertRaisesRegex(ValueError, "Повторяющийся"):
            updater.verify_release(self.src)

    def test_mid_copy_failure(self):
        (self.src / updater.GUI).write_bytes(b"damaged")
        with self.assertLogs(level=logging.ERROR), self.assertRaisesRegex(RuntimeError, "восстановлена"):
            self.install()
        self.assertEqual(updater.version(self.dst), "2.9.2")
        self.assertFalse((self.dst / "core/updater.py").exists())
        self.launch.assert_called_once_with(self.dst, self.data)

    def test_bad_manifest_and_path_rejection(self):
        (self.src / "launcher.py").unlink()
        with self.assertRaises(OSError):
            updater.verify_release(self.src)
        for name in ["data/state.json", "../payload", ".git/config", "/abs", "C:/file",
                     "dir\\file", "dir./file", "a:stream"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                updater.checked(self.dst, name)

    def test_bad_archive(self):
        path = self.data / "archive.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("Ga4iVPN-2.9.3-win-x64/../../file", "bad")
        for checksum in ["0"*64, updater.digest(path)]:
            with self.assertRaises(ValueError):
                updates._extract(path, self.src, checksum, "2.9.3")

    def test_matching_archive_and_checksum_only(self):
        tag = "v2.9.4"
        name = "Ga4iVPN-2.9.4-win-x64.zip"
        prefix = updates.DOWNLOAD_PREFIX + tag + "/"
        assets = [dict(name=n, browser_download_url=prefix+n) for n in
                  (name, name+".sha256", "other-win-x64.zip", "other.sha256")]
        assets.append(dict(name=name, browser_download_url=updates.DOWNLOAD_PREFIX+"v2.9.2/"+name))
        with patch.object(updates, "_cache", None), patch.object(updates.requests, "Session") as session:
            resp = session.return_value.__enter__.return_value.get.return_value.__enter__.return_value
            resp.iter_content.return_value = [json.dumps({"tag_name": tag, "assets": assets}).encode()]
            result = updates.check_for_update("2.9.3")
        self.assertEqual(result["asset_url"], prefix+name)
        self.assertEqual(result["sha256_url"], prefix+name+".sha256")

    def test_zip_with_an_unlisted_file_is_rejected(self):
        path = self.data / "extra.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name in self.files:
                archive.write(self.src / name, "Ga4iVPN-2.9.3-win-x64/" + name)
            archive.writestr("Ga4iVPN-2.9.3-win-x64/unlisted.txt", "unexpected")
        with self.assertRaisesRegex(ValueError, "Состав архива"):
            updates._extract(path, self.data / "stage", updater.digest(path), "2.9.3")

    def test_version_ignores_git(self):
        with patch.object(updates, "SK_CONFIG", self.src / updater.CONFIG), \
             patch("subprocess.run", side_effect=AssertionError):
            self.assertEqual(updates.get_current_version(), "2.9.3")


class OutputTest(unittest.TestCase):
    def test_cp1251_redirect(self):
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1251") as out, patch("sys.stdout", out):
            updater.report("2.9.2 → 2.9.3")
