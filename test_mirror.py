import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sync


class Mirror(unittest.TestCase):
    @patch.dict(os.environ, UPDATE_SOURCE="auto")
    def test_pinned_download_and_reuse(self):
        tag = "db-20261216-071631-20045a5903"

        def get(url, path, limit):
            if "github.com" not in url:
                raise subprocess.CalledProcessError(22, "curl")
            if path.name != sync.INDEX:
                self.assertIn("/download/" + tag + "/", url)
            path.write_text(json.dumps({"version": tag}))

        with tempfile.TemporaryDirectory() as tmp, patch.object(sync, "get", side_effect=get) as fetch, \
                patch.object(sync, "verify") as verify:
            base = Path(tmp)
            sync.pull_release(base)
            self.assertEqual((base / "latest").resolve(), (base / tag).resolve())
            fetch.reset_mock()
            sync.pull_release(base)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(verify.call_count, 2)

    def test_no_switch_after_bad_metadata(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sync, "get",
                side_effect=lambda url, path, limit: path.write_text('{"version":"../bad"}')):
            with self.assertRaises(ValueError):
                sync.pull_release(Path(tmp))
            self.assertFalse((Path(tmp) / "latest").is_symlink())
