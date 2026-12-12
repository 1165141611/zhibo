import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import gifts


class GiftCacheTest(unittest.TestCase):
    def test_simultaneous_downloads_publish_one_complete_icon(self):
        downloads = threading.Barrier(2, timeout=3)
        payload = b"complete icon contents"

        def fetch(_url, timeout):
            downloads.wait()
            return payload

        with tempfile.TemporaryDirectory() as directory:
            with (patch.object(gifts.config, "GIFT_ICONS_DIR", directory),
                  patch.object(gifts, "_http_get", side_effect=fetch),
                  patch.object(gifts.os, "replace", wraps=os.replace) as publish,
                  ThreadPoolExecutor(max_workers=2) as executor):
                results = list(executor.map(lambda _: gifts.icon_path(42, "fixture"), range(2)))

            icon = Path(directory, "42.png")
            self.assertEqual(results, [str(icon), str(icon)])
            self.assertEqual(icon.read_bytes(), payload)
            self.assertEqual(list(Path(directory).iterdir()), [icon])
            publish.assert_called_once()


if __name__ == "__main__":
    unittest.main()
