"""模拟后台入库时曲库编辑和点歌同时保存，只写临时目录。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import library


class ManifestTests(unittest.TestCase):
    def test_import_and_edit_can_save_concurrently(self):
        songs = {"A": {"title": "旧歌", "key": 0, "plays": 0}}
        start = threading.Barrier(3, timeout=5)

        def save_updates(field):
            for n in range(1, 9):
                start.wait()
                if field == "import":
                    songs[str(n)] = {"title": f"新歌 {n}"}
                else:
                    songs["A"][field] = n
                library._save_manifest(songs)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "library.json")
            with patch.multiple(library.config, KARAOKE_LIBRARY_DIR=directory, LIBRARY_JSON=str(path)), \
                    ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(save_updates, ("import", "key", "plays")))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), songs)
            self.assertFalse(path.with_suffix(".json.tmp").exists())
