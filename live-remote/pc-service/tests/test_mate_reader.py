import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

try:
    import numpy as np
    import mate_reader as reader
except ImportError:
    reader = None


@unittest.skipIf(reader is None, "未安装可选的 Windows OCR 依赖")
class ReaderTests(unittest.IsolatedAsyncioTestCase):
    def test_parse(self):
        for suffix in ("×1", "xl", "x1；"):
            g = reader.parse("gift", "听众送出点亮粉丝团" + suffix)
            self.assertEqual((g.name, g.text, g.count), ("听众", "点亮粉丝团", 1))
        c = reader.parse("comment", "听众：想听成都")
        self.assertEqual((c.name, c.text), ("听众", "想听成都"))
        self.assertIsNone(reader.parse("comment", "听众来了"))
        self.assertIsNone(reader.parse("gift", "听众送出小心心"))

    async def test_unchanged_content_and_retry(self):
        source = SimpleNamespace(dpi=96, next_check=0, kind=None, last=None)
        img = np.zeros((800, 600, 4), dtype="uint8")
        with patch.object(reader, "panel_kind", AsyncMock(side_effect=["", "comment"])), \
             patch.object(reader, "strips", return_value=[img]) as strips, \
             patch.object(reader, "recognize", AsyncMock(return_value="朋友：你好")) as recognize:
            self.assertIsNone(await reader.read_panel(None, source, img))
            source.next_check = 0
            self.assertEqual((await reader.read_panel(None, source, img))[0].name, "朋友")
            img[-20:] = 255
            self.assertIsNone(await reader.read_panel(None, source, img))
            self.assertEqual(strips.call_count, 1)
            self.assertEqual(recognize.await_count, 1)
            img[180:240] = 255
            self.assertTrue(await reader.read_panel(None, source, img))
            self.assertEqual(recognize.await_count, 2)
