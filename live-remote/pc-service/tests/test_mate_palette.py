"""只使用内存消息和临时目录，测试表情预热、命中及失败回退。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from mate_art import asset_key
from mate_dy_view import HostMessages
from mate_palette import StickerPalette
from mate_stage import StageControl


FACE = "https://p3-pc-sign.douyinpic.com/obj/tos-cn-i-tsj2vxp0zn/face?sign=temporary"
HEART = FACE.replace("face", "heart")
CATALOG = {"[比心]": HEART, "[捂脸]": FACE}


def comment(mid):
    return dict(event=dict(type="chat", id=mid, user=dict(id="123", nickname="听众🦔"),
                           content="[捂脸]点歌[比心][其他]🎵"))


class PaletteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.palette = StickerPalette(self.directory)

    def test_disk_is_static_keys_only_and_skips_missing_files(self):
        changes = self.palette.consume(CATALOG)
        self.assertEqual(list(changes), ["[捂脸]", "[比心]"])
        saved = json.loads(self.palette.path.read_text("utf-8"))
        self.assertEqual(saved, {k: asset_key(v) for k, v in CATALOG.items()})
        (self.directory / (saved["[比心]"] + ".png")).touch()
        new = StickerPalette(self.directory)
        self.assertEqual(new.restore(), {"[比心]": "cached:" + asset_key(HEART)})
        self.assertEqual(new.consume(CATALOG), CATALOG)
        signed = FACE.replace("p3-", "p11-").replace("temporary", "other")
        with patch.object(new, "_save") as save:
            self.assertEqual(new.consume({"[捂脸]": signed}), {"[捂脸]": signed})
            self.assertFalse(new.consume({"[捂脸]": signed}))
            save.assert_not_called()
        self.assertEqual(new.items["[捂脸]"], signed)

    def test_untrusted_input_or_corrupt_index(self):
        for raw in ["[", "[]", '{"[图]":"../file"}', '{"[图]":"https://example.com"}']:
            self.palette.path.write_text(raw, encoding="utf-8")
            self.assertEqual(self.palette.restore(), {})
        for data in [[], None, {"bad": FACE, "[a]": "cached:" + "a"*32, "[b]": "http://localhost",
                               "[c]": "https://douyinpic.com.example/image", "[d]": [], "[e]": None,
                               "[\ud800]": FACE},
                     {f"[x{i}]": FACE for i in range(481)}]:
            self.assertFalse(self.palette.consume(data))
        self.assertFalse(self.palette.items)

    def test_only_host_catalog_in_room_can_populate_index(self):
        messages = []
        for enabled in (True, False):
            stream = HostMessages("", messages.append, Mock(), update_images=enabled)
            stream.palette = self.palette
            stream.accept({"palette": CATALOG})
            stream.accept({"status": "room", "room": "123"})
            stream.accept({"event": {"palette": CATALOG}})
            stream.accept({"palette": CATALOG, "other": 1})
            if not enabled:
                stream.accept({"palette": CATALOG})
        self.assertFalse(messages)
        self.assertFalse(self.palette.path.exists())

    def test_before_after_and_reopen_keep_counts_order_and_own_images(self):
        control = StageControl(Mock(), Mock())
        self.addCleanup(control.close)
        cache = control._art = Mock()
        stream = HostMessages("123", control._receive, control._receive, update_images=True)
        stream.palette = self.palette
        stream.accept(comment("a"))
        control.board = Mock(closed=False, offset={"comment": 55})
        stream.accept({"palette": CATALOG})
        self.assertEqual(control.history["comment"][0]["emotes"], CATALOG)
        self.assertEqual(control.board.offset["comment"], 55)
        self.assertEqual(set(cache.prefetch.call_args.args[0]), set(CATALOG.values()))
        control.action("board")
        cache.close.assert_not_called()
        second = comment("b")
        rich = FACE.replace("face", "rich")
        second["event"]["emotes"] = [{"text":"[捂脸]", "image":rich}]
        stream.accept(second)
        self.assertEqual(control.history["comment"][0]["emotes"], {"[捂脸]": rich, "[比心]": HEART})
        self.assertTrue(cache.prefetch.call_args.kwargs["priority"])
        # 换签和真正换图都要刷新已显示的评论，不能覆盖原始富文本。
        updated = {"[捂脸]": FACE + "2", "[比心]": HEART.replace("heart", "heart-new")}
        stream.accept({"palette": updated})
        newest, old = control.history["comment"]
        self.assertEqual(old["emotes"], updated)
        self.assertEqual(newest["emotes"], {"[捂脸]": rich, "[比心]": updated["[比心]"]})
        self.assertEqual((control.comments, control.gifts), (2, 0))
        control._receive(None)
        cache.close.assert_called_once()

    def test_previous_index_is_ready_at_profile_and_updates_on_entry(self):
        self.palette.consume(CATALOG)
        for url in CATALOG.values():
            (self.directory / (asset_key(url) + ".png")).touch()
        messages = []
        stream = HostMessages("", messages.append, Mock(), update_images=True)
        stream.palette = StickerPalette(self.directory)
        stream.warm()
        self.assertEqual(messages[0]["kind"], "palette")
        stream.accept({"status": "room", "room": "123"})
        stream.accept(comment("a"))
        self.assertEqual(messages[-1]["emotes"]["[捂脸]"], "cached:" + asset_key(FACE))
        stream.accept({"palette": CATALOG})
        stream.accept(comment("b"))
        self.assertEqual(messages[-1]["emotes"], CATALOG)
