"""看板图标离线测试。内存生成图片，不发网络请求、不创建桌面窗口。"""

from collections import OrderedDict
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

from PIL import Image

import mate_art as art


URL = "https://p11-webcast.douyinpic.com/static/label.webp?size=64"
STICKER = "https://p3-pc-sign.douyinpic.com/obj/tos-cn-i-tsj2vxp0zn/abcd1234?sign=first"
LOCAL = "cached:" + art.asset_key(STICKER)
FAN = "https://p3-webcast.douyinpic.com/img/webcast/fans_club_level_10.png"


def png(width=64, height=32):
    data = BytesIO()
    Image.new("RGBA", (width, height), (220, 40, 20, 170)).save(data, format="PNG")
    return data.getvalue()


def response(data, status=200):
    result = MagicMock()
    result.__enter__.return_value = result
    result.length = len(data)
    result.status = status
    result.will_close = False
    result.read.return_value = data
    return result


class ArtTests(unittest.TestCase):
    def test_normalizes_signatures_not_arbitrary_paths(self):
        alias = STICKER.replace("p3-", "p11-").replace("first", "next")
        self.assertRegex(art.asset_key(STICKER), "^[a-f0-9]{32}$")
        self.assertEqual(art.asset_key(alias), art.asset_key(STICKER))
        self.assertEqual(art.asset_key(LOCAL), art.asset_key(STICKER))
        self.assertEqual(art.image_url(LOCAL), "")
        self.assertNotEqual(art.asset_key(STICKER.replace("1234", "4321")), art.asset_key(STICKER))
        self.assertNotEqual(art.asset_key(URL), art.asset_key(URL + "1"))
        for invalid in ("cached:", LOCAL + ".png", "cached:../icon", LOCAL.upper(), "http://fake/a"):
            self.assertEqual(art.asset_key(invalid), "")

    def test_only_known_public_icons_persist(self):
        static = "https://p11-webcast.douyinpic.com/img/webcast/"
        for url in (static+"grade_23.png", static+"badge14.png", static+"f"*32+".png~tplv-obj.png",
                    STICKER, FAN):
            self.assertTrue(art._static(art.urlsplit(url)))
        for url in (static+"profile/grade.jpg", static+"gift_avatar.png", URL, static+"user/info"):
            self.assertFalse(art._static(art.urlsplit(url)))

    def test_compact_fan_badge_keeps_icon_and_rounded_end(self):
        image = Image.new("RGBA", (150, 48), "#ffadde")
        image.paste("#aaff00", (0, 0, 48, 48))
        image.putpixel((149, 0), (0, 0, 0, 0))
        image.putpixel((149, 24), (255, 252, 240, 255))
        for name in ("fans_club_level", "fansclub_web_level", "fans-club-level"):
            with self.subTest(name=name):
                compact = art._compact(FAN.replace("fans_club_level", name), image)
                self.assertEqual(compact.size, (60, 48))
                self.assertEqual(compact.crop((0, 0, 48, 48)), image.crop((0, 0, 48, 48)))
                self.assertEqual(compact.crop((48, 0, 60, 48)), image.crop((138, 0, 150, 48)))
                self.assertIs(art._compact(FAN, compact), compact)
        self.assertIs(art._compact(URL+"?fans_club_level", image), image)
        self.assertIs(art._compact(FAN.replace("fans_club", "grade"), image), image)

    @patch("mate_art.HTTPSConnection")
    def test_connections_reused_per_host_only_when_fully_read(self, connection):
        client = connection.return_value
        pool = OrderedDict()
        client.getresponse.side_effect = [response(png()), response(png()), response(b"", 404)]
        art._download(FAN, pool)
        art._download(FAN, pool)
        self.assertEqual(len(pool), 1)
        self.assertIsNone(art._download(FAN, pool))
        self.assertFalse(pool)
        connection.assert_called_once()
        client.close.assert_called_once()

    def test_disk_limit_only_manages_its_own_files(self):
        with TemporaryDirectory() as d, patch.object(art, "_MAX_IMAGES", 2):
            store = art._Thumbnails(Path(d))
            other = Path(d) / "unrelated.png"
            other.write_bytes(b"keep")
            image = Image.new("RGBA", (32, 32), "red")
            image.info["icc_profile"] = b"private"
            for key in ("a"*32, "b"*32, "c"*32):
                store.save(key, image)
            self.assertEqual(other.read_bytes(), b"keep")
            self.assertEqual(len(list(Path(d).glob("*.png"))), 3)
            self.assertIsNone(store.load("a"*32))
            self.assertEqual(store.load("b"*32).info, {})
            (Path(d) / ("c"*32 + ".png")).write_bytes(b"broken")
            self.assertIsNone(store.load("c"*32))
            self.assertFalse(list(Path(d).glob("*.part")))

    def test_url_keeps_encoded_cdn_path_only(self):
        for url in (URL, "https://p3.pstatp.com:443/a%2Fb", "https://i.byteimg.com/img.png"):
            self.assertEqual(art.image_url(url), url)
        for url in (None, 123, {}, "", URL + "\n", URL + "#b", URL + " "*8, URL + "x"*2048,
                    "https://example.net?q=douyinpic.com", "https://douyinpic.com.example.net/1",
                    "https://notdouyinpic.com/1", "https://user:pass@p11.douyinpic.com/1",
                    "https://p3..douyinpic.com/1", "https://-p3.douyinpic.com/path",
                    "https://foo\\bar.douyinpic.com/1", "https://douyinpic.com:8080/1",
                    "https://douyinpic.com", "https://[::1", "https://[::1]/1", "https://127.0.0.1/1",
                    "https://p3.douyinpic.com/文件", "http://p3.douyinpic.com/1", "file:///a.png"):
            with self.subTest(url=url):
                self.assertEqual(art.image_url(url), "")

    @patch("mate_art.HTTPSConnection")
    def test_decode_preserves_alpha_no_cookies_or_redirects(self, connection):
        client = connection.return_value
        client.getresponse.return_value = response(png())
        result = art._download(URL)
        self.assertEqual(result.size, (64, 32))
        self.assertEqual(result.getpixel((0, 0)), (220, 40, 20, 170))
        client.request.assert_called_once_with("GET", "/static/label.webp?size=64",
                                               headers={"Accept": "image/*"})
        client.close.assert_called_once()
        redirect = response(b"", status=302)
        client.getresponse.return_value = redirect
        self.assertIsNone(art._download(URL))
        redirect.read.assert_not_called()
        self.assertEqual(client.request.call_count, 2)

    @patch("mate_art.HTTPSConnection")
    def test_rejects_large_images_before_conversion(self, connection):
        for length in (art._MAX_BYTES + 1, None):
            web = response(b"x" * (art._MAX_BYTES + 1))
            web.length = length
            connection.return_value.getresponse.return_value = web
            self.assertIsNone(art._download(URL))
            if length:
                web.read.assert_not_called()
            else:
                web.read.assert_called_once_with(art._MAX_BYTES + 1)
        connection.return_value.getresponse.return_value = response(png(2049, 2))
        self.assertIsNone(art._download(URL))


class CacheTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.enterContext(patch.object(art, "_CACHE_DIR", self.folder))
        self.root, self.ready = Mock(), Mock()
        self.cache = art.ArtCache(self.root, self.ready)
        self.addCleanup(self.cache.close)

    def deliver(self):
        # 等待后台确实已交付结果，再模拟 Tk 的下一次 after 调用。
        results = self.cache._results
        results.put(results.get(timeout=2))
        self.root.after.call_args.args[1]()

    def test_fly_sends_memory_copy_when_disk_evicted_a_frequently_used_icon(self):
        first, second, last = [STICKER.replace("abcd1234", f"abcd{i}") for i in range(3)]
        key = art.asset_key(first)
        with patch.object(art, "_MAX_IMAGES", 2), patch("mate_art._download",
                side_effect=lambda *_: Image.new("RGBA", (96, 96), "#5533ff")) as fetch:
            for url in (first, second):
                self.cache.prefetch([url], priority=True)
                self.deliver()
            self.assertEqual(self.cache.fly_icon(first), key)
            # 看板反复用到第一张，内存中它最常用，但磁盘按写入时间淘汰。
            self.cache._sources.move_to_end(key)
            self.cache.prefetch([last], priority=True)
            self.deliver()
            self.assertFalse((self.folder / (key + ".png")).exists())
            self.assertIn(key, self.cache._sources)
            with patch.object(Path, "stat", side_effect=AssertionError("unexpected stat")), \
                    patch.object(Path, "open", side_effect=AssertionError("unexpected disk read")):
                result = self.cache.fly_icon(first)
                self.assertTrue(result.startswith("png:"))
                self.assertEqual(self.cache.fly_icon(first), result)
                self.assertEqual(self.cache.fly_icon(last), art.asset_key(last))
            self.assertEqual(fetch.call_count, 3)

    def test_fly_uses_ready_static_key_or_compact_in_memory_thumbnail(self):
        from base64 import b64decode
        for url in (STICKER, URL):
            icon = Image.new("RGBA", (112, 112), "#5533ff")
            with patch("mate_art._download", return_value=icon) as fetch:
                self.cache.prefetch([url], priority=True)
                self.assertIsNone(self.cache.fly_icon(url))
                self.deliver()
                result = self.cache.fly_icon(url)
                self.assertEqual(self.cache.fly_icon(url), result)
                fetch.assert_called_once()
            if url == STICKER:
                self.assertEqual(result, art.asset_key(url))
                self.assertTrue((self.folder / (result + ".png")).is_file())
            else:
                self.assertTrue(result.startswith("png:"))
                with Image.open(BytesIO(b64decode(result[4:]))) as thumb:
                    self.assertEqual(thumb.size, (64, 64))
                    self.assertEqual(thumb.getpixel((0, 0)), (85, 51, 255, 255))
                self.assertFalse((self.folder / (art.asset_key(url) + ".png")).exists())

    @patch("mate_art.ImageTk.PhotoImage")
    def test_shared_download_resizing_and_ui_thread(self, photo):
        ui_thread = threading.get_ident()
        caller_threads = []

        def download(url, pool):
            caller_threads.append(threading.get_ident())
            return Image.new("RGBA", (80, 40))

        def create(image, master):
            self.assertIs(master, self.root)
            self.assertEqual(threading.get_ident(), ui_thread)
            return image.size

        photo.side_effect = create
        with patch("mate_art._download", side_effect=download) as fetch:
            self.assertIsNone(self.cache.get(URL, 30))
            self.assertIsNone(self.cache.get(URL, 50, 60))
            self.assertIsNone(self.cache.get("https://example.org/nope.png", 30))
            self.root.after.assert_called_once()
            self.deliver()
            self.ready.assert_called_once_with()
            self.assertEqual(self.cache.get(URL, 30), (60, 30))
            self.assertEqual(self.cache.get(URL, 30), (60, 30))
            self.assertEqual(self.cache.get(URL, 50, 50), (50, 25))
            self.assertEqual(photo.call_count, 2)
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[0], URL)
            self.assertNotEqual(caller_threads[0], ui_thread)
            self.assertIsNone(self.cache._timer)

    @patch("mate_art._download", side_effect=OSError("offline"))
    def test_missing_picture_does_not_loop(self, fetch):
        self.assertIsNone(self.cache.get(URL, 24))
        self.deliver()
        self.assertIsNone(self.cache.get(URL, 24))
        self.assertIsNone(self.cache.get(URL, 48))
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], URL)
        self.root.after.assert_called_once()

    @patch("mate_art._WORKERS", 0)
    @patch("mate_art.perf_counter")
    def test_failure_cools_down_until_next_demand(self, clock):
        clock.return_value = 10
        self.cache.get(URL, 24)
        key, url = self.cache._jobs.take()
        self.cache._results.put((key, url, None))
        self.cache._poll()
        self.assertIsNone(self.cache._timer)
        self.cache.get(URL, 24)
        self.assertFalse(self.cache.is_pending(URL))
        clock.return_value += art._RETRY_AFTER + 1
        self.root.after.assert_called_once()
        self.cache.get(URL, 24)
        self.assertTrue(self.cache.is_pending(URL))
        self.assertEqual(self.cache._jobs.take(), (key, url))

    @patch("mate_art._WORKERS", 0)
    def test_signature_refresh_survives_late_result_and_stale_redraw(self):
        new = STICKER.replace("first", "second")
        self.cache.get(STICKER, 36)
        key, old = self.cache._jobs.take()
        self.cache.prefetch([new])
        self.cache.get(old, 36)
        self.cache._results.put((key, old, None))
        self.cache._poll()
        self.ready.assert_not_called()
        self.assertEqual(self.cache._jobs.take(), (key, new))
        self.cache._results.put((key, new, None))
        self.cache._poll()
        self.ready.assert_called_once()
        for url in (old, new, old):
            self.cache.get(url, 36)
        self.assertFalse(self.cache.is_pending(old))
        self.assertIsNone(self.cache._timer)
        variants = [STICKER + str(i) for i in range(10)]
        for variant in variants:
            self.cache.prefetch([variant])
        for stale in (old, new, *reversed(variants[:-1])):
            self.cache.get(stale, 36)
        self.assertEqual(self.cache._jobs.take(), (key, variants[-1]))

    @patch("mate_art.ImageTk.PhotoImage", side_effect=lambda image, master: image)
    def test_full_palette_retains_first_favorites(self, photo):
        urls = [STICKER.replace("abcd1234", str(i)) for i in range(480)]
        icon = Image.new("RGBA", (8, 8))
        for url in urls:
            self.cache._sources[art.asset_key(url)] = icon
        self.cache.prepare(16)
        self.cache.prefetch(urls)
        while self.cache._to_prime:
            self.cache._prime()
        self.assertEqual(photo.call_count, 480)
        self.assertIsNotNone(self.cache.get(urls[0], 16, 16))
        self.assertEqual(photo.call_count, 480)

    @patch("mate_art._download", side_effect=TimeoutError())
    def test_transient_timeout_is_retried_only_once(self, fetch):
        self.assertIsNone(self.cache.get(URL, 24))
        self.deliver()
        self.assertIsNone(self.cache.get(URL, 24))
        self.assertEqual(fetch.call_count, 2)

    @patch("mate_art._WORKERS", 0)
    def test_bounded_requests_and_close_cancels_callbacks(self):
        for i in range(art._MAX_PENDING * 3):
            self.cache.get(URL + str(i), 34)
        self.assertEqual(len(self.cache._pending), art._MAX_PENDING)
        self.cache.close()
        self.cache.close()
        self.root.after_cancel.assert_called_once_with(self.root.after.return_value)
        self.root.after.call_args.args[1]()
        self.ready.assert_not_called()
        self.assertIsNone(self.cache.get(URL, 34))
        self.assertIsNone(self.cache.emoji("🙂", 40))
        self.assertFalse(self.cache._pending)

    @patch("mate_art._WORKERS", 0)
    @patch("mate_art._MAX_PENDING", 4)
    def test_prefetch_promotion_and_priority_under_load(self):
        first, second, third, last, urgent = (URL + str(n) for n in range(5))
        self.cache.prefetch(iter([first, second, third, last, first, "bad"]))
        self.cache.prefetch([second], priority=True)
        self.cache.get(third, 32)
        self.cache.get(urgent, 32)
        self.assertFalse(self.cache.is_pending(last))
        self.assertEqual(len(self.cache._pending), 4)
        self.assertEqual([self.cache._jobs.take()[1] for _ in range(4)], [second, third, urgent, first])

    @patch("mate_art._download", return_value=Image.new("RGBA", (96, 96)))
    @patch("mate_art.ImageTk.PhotoImage", side_effect=lambda image, master: image)
    def test_warmup_shares_signed_variants_and_local_cache(self, photo, fetch):
        self.cache.prefetch([STICKER, STICKER, LOCAL])
        self.assertTrue(self.cache.is_pending(LOCAL))
        self.deliver()
        self.assertFalse(self.cache.is_pending(STICKER))
        self.ready.assert_not_called()
        token = self.cache.get(LOCAL, 42)
        self.assertEqual(token.size, (42, 42))
        self.assertIs(token, self.cache.get(STICKER + "new", 42))
        self.assertEqual([p.name for p in self.folder.iterdir()], [art.asset_key(STICKER)+".png"])
        self.assertNotIn(b"douyinpic", next(self.folder.iterdir()).read_bytes())
        other = art.ArtCache(self.root, None)
        self.addCleanup(other.close)
        other.prefetch([LOCAL])
        self.assertIsNone(other.get(LOCAL, 24))
        results = other._results
        results.put(results.get(timeout=2))
        other._poll()
        self.assertEqual(other.get(LOCAL, 24).size, (24, 24))
        fetch.assert_called_once()

    @patch("mate_art._download", return_value=Image.new("RGBA", (96, 96)))
    @patch("mate_art.ImageTk.PhotoImage", side_effect=lambda image, master: image)
    def test_board_prepares_exact_size_once_and_reuses_on_reopen(self, photo, fetch):
        self.cache.prepare(48)
        self.cache.prefetch([STICKER])
        self.deliver()
        self.root.after_idle.call_args.args[0]()
        self.assertEqual(self.cache.get(LOCAL, 48, 48).size, (48, 48))
        self.cache.prepare(48)
        self.cache.prefetch([LOCAL])
        self.root.after_idle.assert_called_once()
        photo.assert_called_once()
        self.cache.prepare(32)
        self.root.after_idle.call_args.args[0]()
        self.assertEqual(self.cache.get(STICKER, 32, 32).size, (32, 32))
        self.assertEqual(photo.call_count, 2)
        fetch.assert_called_once()
        self.ready.assert_not_called()

    @patch("mate_art._download", return_value=Image.new("RGBA", (96, 96)))
    def test_local_only_miss_then_real_url(self, fetch):
        self.cache.prefetch([LOCAL])
        self.deliver()
        self.assertIsNone(self.cache.get(LOCAL, 40))
        self.assertFalse(self.cache.is_pending(LOCAL))
        fetch.assert_not_called()
        self.cache.get(STICKER, 40)
        self.assertTrue(self.cache.is_pending(LOCAL))
        self.deliver()
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], STICKER)
        self.ready.assert_called_once_with()
        self.assertEqual(self.cache.ready_urls, {STICKER})

    @patch("mate_art._download", return_value=Image.new("RGBA", (96, 96)))
    def test_local_miss_while_real_url_is_arriving(self, fetch):
        gate = threading.Event()
        fetch.side_effect = lambda *args: gate.wait(timeout=2) and fetch.return_value
        self.cache.get(LOCAL, 24)
        result = self.cache._results.get(timeout=2)
        self.cache.prefetch([STICKER], priority=True)
        self.cache._results.put(result)
        self.cache._poll()
        self.assertTrue(self.cache.is_pending(LOCAL))
        gate.set()
        self.deliver()
        self.assertIn(art.asset_key(STICKER), self.cache._sources)
        self.assertEqual(self.cache.ready_urls, {LOCAL})
        fetch.assert_called_once()

    @patch("mate_art._font", side_effect=OSError)
    def test_missing_font_falls_back_to_text(self, font):
        self.assertIsNone(self.cache.emoji("🐱", 36))
        self.assertIsNone(self.cache.emoji("🐱", 36))
        font.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "使用 Windows 彩色表情字体")
    @patch("mate_art.ImageTk.PhotoImage", side_effect=lambda image, master: image)
    def test_colored_emoji_without_window_or_download(self, photo):
        icon = self.cache.emoji("🥰", 40)
        self.assertEqual(icon.height, 40)
        self.assertIs(icon, self.cache.emoji("🥰", 40))
        colors = icon.getcolors(icon.width * icon.height)
        self.assertTrue(any(r != g and a > 150 for _, (r, g, b, a) in colors))
        self.assertEqual(icon.getextrema()[-1], (0, 255))
        photo.assert_called_once()
        self.root.after.assert_not_called()
