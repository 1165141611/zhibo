"""只在临时目录使用明文合成 QRC。ASGI 直接调用应用，不绑定端口或启动播放器。"""

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import karaoke_data as karaoke
import server


class KaraokeDataTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.lib, self.res = root / "library", root / "res"
        self.enterContext(patch.multiple(karaoke.config, KARAOKE_LIBRARY_DIR=str(self.lib),
                                         WESING_RES_DIR=str(self.res)))
        self.enterContext(patch.object(karaoke, "_CACHE", OrderedDict()))

    def song(self, mid="s1", title="唱", *, root=None):
        directory = (root or self.lib) / mid
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (mid + ".qrc")
        path.write_text(f'<QrcInfos LyricContent="[0,400]{title}(0,400)"/>', encoding="utf-8")
        return path

    def test_cache_hit_reuses_bytes_and_dict_callers_cannot_mutate_cache(self):
        directory = self.song().parent
        (directory / "s1.note").write_text("30 20 64\n10 20 60\n20 20 61\n", encoding="utf-8")
        (directory / "meta.json").write_text('{"chorus":[[10,30]]}', encoding="utf-8")
        expected = {"mid": "s1", "lines": [{"start": 0, "end": 400,
                    "chars": [{"text": "唱", "start": 0, "dur": 400}]}],
                    "notes": [{"start": 10, "dur": 20, "pitch": 0.0},
                              {"start": 20, "dur": 20, "pitch": 0.25},
                              {"start": 30, "dur": 20, "pitch": 1.0}], "chorus": [[10, 30]]}
        with patch.object(karaoke, "_parse_song", wraps=karaoke._parse_song) as parse:
            first = karaoke.song_karaoke_json("s1")
            self.assertIsInstance(first, bytes)
            self.assertEqual(json.loads(first), expected)
            karaoke.song_karaoke("s1")["lines"].clear()
            self.assertEqual(karaoke.song_karaoke("s1"), expected)
            self.assertIs(first, karaoke.song_karaoke_json("s1"))
            self.assertEqual(parse.call_count, 1)

    def test_source_priority_reimport_and_file_versions(self):
        self.assertIsNone(karaoke.song_karaoke("s1"))
        self.assertFalse(karaoke._CACHE)

        def title():
            return karaoke.song_karaoke("s1")["lines"][0]["chars"][0]["text"]

        fallback = self.song(title="甲", root=self.res)
        self.assertEqual(title(), "甲")
        path = self.song(title="乙")
        self.assertEqual(title(), "乙")
        old_time = path.stat().st_mtime_ns
        self.song(title="丙")
        os.utime(path, ns=(old_time, old_time + 2_000_000_000))
        self.assertEqual(title(), "丙")
        note = path.with_suffix(".note")
        note.write_text("0 400 60", encoding="utf-8")
        self.assertEqual(karaoke.song_karaoke("s1")["notes"], [{"start": 0, "dur": 400, "pitch": 0.0}])
        meta = path.with_name("meta.json")
        meta.write_text('{"chorus":[[50,90]]}', encoding="utf-8")
        self.assertEqual(karaoke.song_karaoke("s1")["chorus"], [[50, 90]])
        note.unlink()
        meta.unlink()
        self.assertEqual(karaoke.song_karaoke("s1")["notes"], [])
        self.assertEqual(karaoke.song_karaoke("s1")["chorus"], [])
        path.unlink()
        self.assertEqual(title(), "甲")
        fallback.unlink()
        self.assertIsNone(karaoke.song_karaoke("s1"))
        self.assertFalse(karaoke._CACHE)

    def test_file_changed_mid_parse_and_invalid_qrc_not_cached(self):
        path = self.song()
        with patch.object(karaoke, "_load_lines", side_effect=ValueError):
            self.assertIsNone(karaoke.song_karaoke("s1"))
        self.assertFalse(karaoke._CACHE)
        parse = karaoke._parse_song

        def edit_once(mid, directory):
            result = parse(mid, directory)
            if not path.with_suffix(".note").exists():
                path.with_suffix(".note").write_text("0 50 61", encoding="utf-8")
            return result

        with patch.object(karaoke, "_parse_song", side_effect=edit_once) as calls:
            self.assertEqual(karaoke.song_karaoke("s1")["notes"][0]["dur"], 50)
            self.assertEqual(calls.call_count, 2)

    def test_lru_and_byte_limits_do_not_truncate_oversized_response(self):
        for mid in ("s1", "s2", "s3"):
            self.song(mid)
        self.song("s4", title="长" * 200)
        with patch.object(karaoke, "_MAX_SONGS", 2):
            for mid in ("s1", "s2", "s1", "s3"):
                body = karaoke.song_karaoke_json(mid)
            self.assertEqual(list(karaoke._CACHE), ["s1", "s3"])
        with patch.object(karaoke, "_MAX_BYTES", len(body)):
            self.assertEqual(len(karaoke.song_karaoke_json("s2")), len(body))
            self.assertEqual(list(karaoke._CACHE), ["s2"])
            self.assertEqual(karaoke.song_karaoke("s4")["lines"][0]["chars"][0]["text"], "长" * 200)
            self.assertEqual(list(karaoke._CACHE), ["s2"])

    def test_same_miss_parsed_once_without_blocking_another_cached_song(self):
        self.song("s1")
        self.song("s2")
        cached = karaoke.song_karaoke_json("s1")
        started, finish = threading.Event(), threading.Event()
        parse = karaoke._parse_song

        def wait_for_release(mid, directory):
            started.set()
            self.assertTrue(finish.wait(5))
            return parse(mid, directory)

        with patch.object(karaoke, "_parse_song", side_effect=wait_for_release) as calls, \
                ThreadPoolExecutor(max_workers=3) as pool:
            cold = pool.submit(karaoke.song_karaoke_json, "s2")
            try:
                self.assertTrue(started.wait(3))
                duplicate = pool.submit(karaoke.song_karaoke_json, "s2")
                hit = pool.submit(karaoke.song_karaoke_json, "s1")
                self.assertIs(hit.result(timeout=3), cached)
            finally:
                finish.set()
            self.assertIs(cold.result(timeout=3), duplicate.result(timeout=3))
            self.assertEqual(calls.call_count, 1)

    def test_asgi_json_and_404_off_event_loop(self):
        self.song()
        loop_thread = threading.get_ident()
        workers = []
        fetch = karaoke.song_karaoke_json

        def capture(mid):
            workers.append(threading.get_ident())
            return fetch(mid)

        async def get(mid):
            messages = []

            async def receive():
                return {"type": "http.request", "body": b""}

            async def send(message):
                messages.append(message)

            await server.app(dict(type="http", method="GET", path=f"/song/{mid}/karaoke",
                                  headers=[], query_string=b"", http_version="1.1"), receive, send)
            self.assertEqual(dict(messages[0]["headers"])[b"content-type"], b"application/json")
            return messages[0]["status"], json.loads(messages[1]["body"])

        with patch.object(karaoke, "song_karaoke_json", side_effect=capture):
            self.assertEqual(asyncio.run(get("s1")), (200, json.loads(fetch("s1"))))
            self.assertEqual(asyncio.run(get("absent")), (404, {"error": "not found"}))
        self.assertEqual(len(workers), 2)
        self.assertNotIn(loop_thread, workers)
