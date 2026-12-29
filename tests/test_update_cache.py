import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core import updates


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "downloads"
        self.root.mkdir()
        self.data = b"release archive bytes"
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.path = self.root / "Ga4iVPN-9.8.7-win-x64.zip"
        url = updates.DOWNLOAD_PREFIX + "v9.8.7/" + self.path.name
        self.info = dict(ok=True, available=True, latest="9.8.7", asset_name=self.path.name,
                         asset_url=url, sha256_url=url + ".sha256", asset_size=len(self.data),
                         asset_sha256=self.sha)
        self.enterContext(patch.dict(updates._progress, state="idle", version="", path="", sha256=""))
        self.enterContext(patch.object(updates, "_cache", None))
        session = self.enterContext(patch.object(updates.requests, "Session"))
        self.get = session.return_value.__enter__.return_value.get

    def response(self, data):
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        response.iter_content.return_value = [data]
        return response

    def download(self, **kw):
        with patch.object(updates, "check_for_update", return_value=self.info):
            return updates.download_and_verify_update(self.root, **kw)

    def test_release_metadata(self):
        asset = dict(name=self.path.name, browser_download_url=self.info["asset_url"],
                     size=len(self.data), digest="sha256:" + self.sha)
        for extra in [dict(tag_name="v9.8.7-rc.1"), dict(prerelease=True), dict(draft=True),
                      dict(assets=[dict(asset, digest="bad")]), dict(assets=[dict(asset, size=-1)]),
                      dict(assets=[dict(asset, size="large")]), dict(assets=42), {}]:
            with self.subTest(extra=extra):
                reply = dict(tag_name="v9.8.7", assets=[asset])
                reply.update(extra)
                self.get.return_value = self.response(json.dumps(reply).encode())
                info = updates.check_for_update("9.8.6")
                if extra:
                    self.assertFalse(info["ok"])
                else:
                    self.assertEqual(info["asset_sha256"], self.sha)

    def test_restart_reuses_verified_zip_and_rejects_modified_file(self):
        self.path.write_bytes(self.data)
        updates.refresh_cached_update(self.info, self.root)
        self.assertEqual(updates.get_update_progress()["state"], "ready")
        self.assertEqual(updates.get_update_progress()["sha256"], self.sha)
        self.path.write_bytes(b"x" * len(self.data))
        updates.refresh_cached_update(self.info, self.root)
        self.assertEqual(updates.get_update_progress()["state"], "idle")
        self.get.assert_not_called()

    def test_cache_is_invalidated_by_new_release_without_removing_previous_zip(self):
        self.path.write_bytes(self.data)
        updates.refresh_cached_update(self.info, self.root)
        updates.refresh_cached_update(dict(self.info, latest="9.8.8"), self.root)
        self.assertEqual(updates.get_update_progress()["state"], "idle")
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_metadata_refresh_never_overwrites_concurrent_download(self):
        def reserve(*args):
            self.assertTrue(updates.begin_download())
            self.assertFalse(updates.begin_download())
            return True
        with patch.object(updates, "_matches_archive", side_effect=reserve):
            updates.refresh_cached_update(self.info, self.root)
        self.assertEqual(updates.get_update_progress()["state"], "checking")
        self.assertFalse(self.download()["ok"])

    def test_release_change_never_fetches_or_installs_another_version(self):
        self.assertFalse(self.download(requested_version="9.8.6")["ok"])
        self.assertEqual(updates.get_update_progress()["state"], "error")
        self.get.assert_not_called()
        self.path.write_bytes(self.data)
        updates.refresh_cached_update(self.info, self.root)
        with patch.object(updates, "_extract") as extract:
            result = updates.install_update_and_restart(self.path, self.sha, downloads_dir=self.root,
                                                       requested_version="9.8.6")
            self.assertFalse(result["ok"])
            extract.assert_not_called()
        self.assertEqual(updates.get_update_progress()["state"], "ready")

    def test_checksum_fallback_never_uses_an_untrusted_local_sidecar(self):
        self.info["asset_sha256"] = ""
        self.path.write_bytes(self.data)
        self.path.with_suffix(".zip.sha256").write_text("0" * 64)
        updates.refresh_cached_update(self.info, self.root)
        self.assertEqual(updates.get_update_progress()["state"], "idle")
        self.get.side_effect = [self.response(f"{self.sha}  {self.path.name}\r\n".encode())]
        self.assertTrue(self.download()["reused"])
        self.assertEqual(self.get.call_count, 1)

    def test_checksum_for_other_filename_is_not_accepted(self):
        self.get.side_effect = [self.response(f"{self.sha}  other.zip".encode())]
        self.assertFalse(self.download()["ok"])
        self.assertEqual(self.get.call_count, 1)

    def test_download_replaces_bad_copy_only_after_verification(self):
        self.path.write_bytes(b"old")
        for sha, data in [("0" * 64, self.data), (self.sha, b"bad"), (self.sha, self.data)]:
            with self.subTest(sha=sha, data=data):
                self.get.side_effect = [self.response(sha.encode()), self.response(data)]
                result = self.download(requested_version="9.8.7")
                valid = sha == self.sha and data == self.data
                self.assertEqual(result["ok"], valid)
                self.assertEqual(self.path.read_bytes(), self.data if valid else b"old")
                self.assertFalse(list(self.root.glob("*.part")))

    def test_unavailable_metadata_releases_slot(self):
        with patch.object(updates, "check_for_update", side_effect=ValueError("bad response")):
            self.assertFalse(updates.download_and_verify_update(self.root)["ok"])
        self.assertTrue(updates.begin_download())

    def test_cleanup_error_does_not_block_retry(self):
        self.get.side_effect = [self.response(self.sha.encode()), self.response(b"bad")]
        with patch.object(Path, "unlink", side_effect=PermissionError()):
            self.assertFalse(self.download()["ok"])
        self.assertEqual(updates.get_update_progress()["state"], "error")
        self.assertTrue(updates.begin_download())

    def test_worker_that_exits_after_signalling_ready_cannot_trigger_shutdown(self):
        self.path.write_bytes(self.data)
        updates.refresh_cached_update(self.info, self.root)
        stage = self.root / "stage"
        stage.mkdir()
        (stage/"ready").touch()
        with patch.object(updates.tempfile, "mkdtemp", return_value=str(stage)), \
             patch.object(updates, "_extract", return_value=stage / "test"), \
             patch.object(updates.subprocess, "Popen") as spawn, \
             patch.object(updates, "get_current_version", return_value="9.8.6"):
            spawn.return_value.poll.return_value = 1
            result = updates.install_update_and_restart(self.path, self.sha, downloads_dir=self.root)
        self.assertFalse(result["ok"])
        self.assertIn("завершился",result["error"])
        self.assertFalse((stage/"go").exists())
        self.assertTrue(updates.begin_download())

    def test_game_hold_remains_retryable_even_if_worker_cannot_be_terminated(self):
        self.path.write_bytes(self.data)
        updates.refresh_cached_update(self.info, self.root)
        stage = self.root / "stage"
        stage.mkdir()
        (stage/"ready").touch()
        with patch.object(updates.tempfile, "mkdtemp", return_value=str(stage)), \
             patch.object(updates, "_extract", return_value=stage / "test"), \
             patch.object(updates.subprocess, "Popen") as spawn, \
             patch.object(updates, "get_current_version", return_value="9.8.6"):
            spawn.return_value.poll.return_value = None
            spawn.return_value.terminate.side_effect = PermissionError("locked")
            result = updates.install_update_and_restart(self.path, self.sha, downloads_dir=self.root,
                                                        hold_reason=MagicMock(side_effect=["","PoE"]))
        self.assertTrue(result["deferred"])
        self.assertFalse((stage/"go").exists())
        self.assertTrue((stage/"ready").exists())
        self.assertEqual(updates.get_update_progress()["state"], "ready")
