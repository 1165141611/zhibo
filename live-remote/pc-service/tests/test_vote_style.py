"""用临时缓存和内存管道验证评论点歌榜样式，不启动播放器。"""

from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import server
from song_vote import SongVote, VoteCommand, ballot


DEFAULTS = dict(vote_scale=0.66, vote_title="想听什么你来选", vote_subtitle="评论发送歌名 · 每人每首限3票")
LAYOUT = dict(setlist_y=392, gift_x=0, gift_y=419, song_vote_pos=[4, 440])


class VoteStyleTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.json"
        self.pipe = StringIO()
        proc = SimpleNamespace(poll=lambda: None, stdin=self.pipe)
        midi = Mock()
        midi.snapshot.return_value = {"mute_state": {}}
        self.votes = SongVote(server._publish_vote, Mock())
        self.enterContext(patch.dict(server.STATE, server.DEFAULT_GREEN_SCREEN_STYLE,
                                     song_vote=self.votes.remote, studio_visible=True))
        self.enterContext(patch.multiple(
            server, PERSIST_PATH=str(self.path), _persist_ready=True, _desktop_preferences={},
            _midi=midi, studio_win=Mock(), current_settings=Mock(return_value=SimpleNamespace(player=None)),
            _song_vote=self.votes, _song_vote_pos=list(LAYOUT["song_vote_pos"]), _last_vote_pushed=None,
            _layout_revision=0,
            _threadsafe_broadcast=Mock(), _player_proc=proc, _start_child=Mock(return_value=proc),
            _player_io_exec=SimpleNamespace(submit=lambda write, cmd: write(cmd)),
            _gift_delivery_exec=Mock(), _push_setlist=Mock()))
        self.enterContext(patch("builtins.print"))

    def take_lines(self):
        lines = self.pipe.getvalue().splitlines()
        self.pipe.seek(0)
        self.pipe.truncate()
        return lines

    def test_new_layout_without_cache_and_legacy_auto_position(self):
        server._restore_persist()
        self.assertEqual(server.STATE["lyric_pt"], 24)
        self.assertEqual({k: server.STATE[k] for k in DEFAULTS}, DEFAULTS)
        self.assertNotIn("song_vote_pos", server.STATE)
        self.assertNotIn("layout_revision", server.STATE)
        with patch("server.threading.Thread"):
            server.start_player()
        lines = self.take_lines()
        self.assertIn("setlist_y 392", lines)
        self.assertIn("gift_pos 0 419", lines)
        self.assertIn("song_vote_pos 4 440", lines)
        self.assertLess(lines.index("song_vote_pos 4 440"), lines.index("layout_revision 1"))

        for data in ({}, {"gift_x": -1, "gift_y": True, "setlist_y": "坏值", "song_vote_pos": [1, -2]}):
            self.path.write_text(json.dumps(data), encoding="utf-8")
            server._restore_persist()
            server._save_persist()
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual({k: saved[k] for k in LAYOUT}, LAYOUT)
            self.assertNotIn("layout_revision", saved)

        # 旧版主动保存的自动跟随模式仍能回放，和从未配置过榜单的缓存区分开。
        self.path.write_text('{"song_vote_pos": null}', encoding="utf-8")
        server._restore_persist()
        with patch("server.threading.Thread"):
            server.start_player()
        self.assertIn("song_vote_pos auto", self.take_lines())
        self.assertIsNone(server._song_vote_pos)

    def test_late_position_frames_cannot_undo_restore_or_reset(self):
        proc = server._player_proc
        frame = dict(playing=False, dur=1000, key=0, vocal=False, mid="test", title="测试", artist="")
        custom = dict(setlist_y=50, gift_x=100, gift_y=10, song_vote_pos=[220, 222])

        def report(revision, data, pos):
            proc.stdout = ["STATE " + json.dumps(dict(frame, **data, pos=pos, layout_revision=revision))]
            server._player_reader(proc)
            self.assertEqual(server.STATE["k_pos"], pos)
            return {**{k: server.STATE[k] for k in ("setlist_y", "gift_x", "gift_y")},
                    "song_vote_pos": server._song_vote_pos}

        self.path.write_text(json.dumps(custom), encoding="utf-8")
        server._restore_persist()
        with patch("server.threading.Thread"):
            server.start_player()
        startup = server._layout_revision
        self.assertEqual(report(0, LAYOUT, 100), custom)
        server.restore_default_style()
        reset = server._layout_revision
        self.assertGreater(reset, startup)
        self.assertEqual(report(startup, custom, 200), LAYOUT)
        self.assertEqual(report(reset, custom, 300), custom)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({k: saved[k] for k in custom}, custom)

    def test_scale_preview_clamps_without_saving(self):
        for value in (-1, 3, 0.8, None, "坏值", float("nan"), float("inf")):
            server.set_style("vote_scale", value, save=False)
        self.assertEqual(self.take_lines(), ["vote_scale 0.400", "vote_scale 1.500", "vote_scale 0.800"])
        self.assertEqual(server.STATE["vote_scale"], 0.8)
        self.assertFalse(self.path.exists())
        server._threadsafe_broadcast.assert_not_called()

    def test_text_is_one_json_argument_with_limits_and_blank_fallback(self):
        for key, limit in (("vote_title", 20), ("vote_subtitle", 36)):
            with self.subTest(key=key):
                label = '榜"单\\ 🎤'
                server.set_style(key, ' \r榜"\n单\\\x00\t 🎤\u2028\ud800  ')
                server.set_style(key, "歌" * (limit + 1))
                self.assertEqual(server.STATE[key], "歌" * limit)
                for invalid in (None, 123, ["评论"], {}):
                    server.set_style(key, invalid)
                self.assertEqual(server.STATE[key], "歌" * limit)
                server.set_style(key, " \t\r\n　")
                self.assertEqual(server.STATE[key], DEFAULTS[key])
                lines = self.take_lines()
                self.assertEqual([s.partition(" ")[0] for s in lines], [key] * 3)
                self.assertEqual([json.loads(s.partition(" ")[2]) for s in lines],
                                 [label, "歌" * limit, DEFAULTS[key]])

    def test_old_and_malformed_cache_keep_valid_settings(self):
        data = dict(setlist_pt=26, song_vote_pos=[88, 90])
        self.path.write_text(json.dumps(data), encoding="utf-8")
        server._restore_persist()
        self.assertEqual({k: server.STATE[k] for k in DEFAULTS}, DEFAULTS)
        self.assertEqual(server.STATE["setlist_pt"], 26)
        self.assertEqual(server._song_vote_pos, [88, 90])
        data.update(vote_scale=12, vote_title=[], vote_subtitle=" 先\n投票\x00 ")
        self.path.write_text(json.dumps(data), encoding="utf-8")
        server._restore_persist()
        self.assertEqual(server.STATE["vote_scale"], 1.5)
        self.assertEqual(server.STATE["vote_title"], DEFAULTS["vote_title"])
        self.assertEqual(server.STATE["vote_subtitle"], "先投票")
        self.assertEqual(self.pipe.getvalue(), "")

    def test_restart_replays_saved_style_and_reset_preserves_active_round(self):
        votes = self.votes
        votes.catalog = ballot([("song", "晴天")])
        votes.connect(True)
        votes.flush()
        votes.apply(VoteCommand("show", votes.remote["token"]))
        votes.comment(dict(kind="comment", text="晴天", viewer="甲", _vote_id="1"))
        votes.flush()
        remote = votes.remote.copy()
        server._song_vote_pos = [123, 456]
        server.STATE.update(setlist_y=222, gift_x=420, gift_y=60, player_x=-15, player_y=24)
        custom = dict(vote_scale=1.25, vote_title='点歌 "今晚"', vote_subtitle="投票\\选歌", lyric_pt=40)
        for key, value in custom.items():
            server.set_style(key, value)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({k: saved[k] for k in custom}, custom)
        self.assertNotIn("song_vote", saved)

        server.STATE.update(server.DEFAULT_GREEN_SCREEN_STYLE)
        server._song_vote_pos = None
        server._restore_persist()
        self.take_lines()
        with patch("server.threading.Thread"):
            server.start_player(show_on_start=True)
        lines = self.take_lines()
        self.assertEqual(lines[-1], "show")
        self.assertIn("vote_scale 1.250", lines)
        self.assertIn("lyric_font 40", lines)
        self.assertIn("song_vote_pos 123 456", lines)
        self.assertIn("setlist_y 222", lines)
        self.assertIn("gift_pos 420 60", lines)
        args = dict(s.split(" ", 1) for s in lines[:-1])
        for key in ("vote_title", "vote_subtitle"):
            self.assertEqual(json.loads(args[key]), custom[key])
        top = [dict(title="晴天", count=1)]
        self.assertEqual(json.loads(args["song_vote"])["top"], top)

        server.restore_default_style()
        self.assertEqual(self.take_lines(), [f"style_reset {server._layout_revision}"])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        for key, value in server.DEFAULT_GREEN_SCREEN_STYLE.items():
            self.assertEqual(saved[key], value)
        self.assertEqual({k: saved[k] for k in LAYOUT}, LAYOUT)
        self.assertEqual((saved["player_x"], saved["player_y"]), (-15, 24))
        self.assertEqual(server.STATE["song_vote"], remote)
        self.assertEqual(votes.board["top"], top)

        # 重置样式后仍能投票，原有额度和手机指令令牌继续有效。
        for i in (2, 3, 4):
            votes.comment(dict(kind="comment", text="晴天", viewer="甲", _vote_id=str(i)))
        votes.apply(VoteCommand("lock", remote["token"]))
        votes.flush()
        self.assertTrue(votes.board["locked"])
        self.assertEqual(votes.board["top"], [dict(title="晴天", count=3)])
