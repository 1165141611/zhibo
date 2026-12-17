"""从合成网页推送到场控、遥控状态、绿幕管道和待唱队列。全程不用设备和真实曲库。"""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import server
from mate_dy_view import HostMessages
from mate_stage import SingingProtection, StageControl
from song_vote import SongVote
from state_broadcast import StateBroadcaster


class VoteFlow(unittest.TestCase):
    def setUp(self):
        self.now = 1.0
        self.enterContext(patch("song_vote.monotonic", lambda: self.now))
        self.catalog = {str(i): dict(title=name, artist="测试")
                        for i, name in enumerate(("晴天[副歌-2]", "晴天", "晴天娃娃", "成都",
                                                  "十年", "稻香", "后来", "A+B", "歌单外"))}
        self.bump = self.enterContext(patch.object(server.library, "bump_play"))
        self.enterContext(patch.object(server.library, "song_meta", self.catalog.get))
        self.enterContext(patch.object(server.library, "get_key", return_value=0))
        self.send = Mock()
        self.votes = SongVote(server._publish_vote, server._schedule_winner)
        self.enterContext(patch.multiple(
            server, _song_vote=self.votes, _last_setlist_pushed=None, _last_vote_pushed=None,
            _queue=["8"], _now_mid="singing", _broadcast=Mock(), _threadsafe_broadcast=Mock(),
            _player_audio_error=False, _player_send=self.send, _song_vote_pos=None, _persist_ready=False,
            _layout_revision=0))
        self.enterContext(patch.dict(server.STATE, song_vote=self.votes.remote, setlist=list(self.catalog)[:-1],
                                     k_playing=True))
        server._push_setlist()
        self.protection = SingingProtection(lambda: server.STATE["k_playing"])
        self.stage = StageControl(Mock(), Mock(), self.protection, self.votes)
        self.addCleanup(self.stage.close)
        with patch("mate_stage.threading.Thread"), patch("mate_art.ArtCache"):
            self.stage.action("open")
        put = self.stage._inbox.put
        self.host = HostMessages("123", put, put, update_images=True)
        self.stage.board = Mock(closed=False, offset={})
        self.status("connected")
        self.seq = 0

    def drain(self):
        self.now += .2
        self.stage._drain()

    def status(self, name):
        self.host.accept(dict(status=name))
        self.drain()

    def command(self, action, *, drain=True, **extras):
        data = dict(cmd="song_vote", action=action, token=server.STATE["song_vote"]["token"])
        server._handle_cmd({**data, **extras})
        if drain:
            self.drain()
        return data

    def say(self, text, person="123", *, admin=False, message=None):
        self.seq += 1
        self.host.accept(dict(event=dict(type="chat", id=message or str(self.seq), content=text,
                                         user=dict(id=person, nickname="保密昵称", isAdmin=admin))))

    def top(self):
        return [(s["title"], s["count"]) for s in self.votes.board["top"]]

    def overlays(self):
        return [json.loads(call.args[0].split(" ", 1)[1]) for call in self.send.call_args_list
                if call.args[0].startswith("song_vote ")]

    def test_matching_limits_ties_and_anonymous_messages(self):
        self.command("show")
        self.say("歌单外")
        self.say("晴天", person="0")
        self.say("想听晴天娃娃，然后成都", admin=True)
        self.say("《晴 天》")
        self.say("ａ＋Ｂ")
        self.say("晴天娃娃")
        self.say("晴天")
        self.drain()
        self.assertEqual(self.top(), [("晴天娃娃", 2), ("晴天", 2), ("A+B", 1)])
        self.assertEqual(len(self.stage.history["admin"]), 1)
        self.assertNotIn("_vote_id", self.stage.history["admin"][0])
        self.say("点歌 晴天 晴天")
        self.say("晴天 成都")  # 第一首满额不能顺延给第二首
        self.say("晴天", person="456")
        self.say("成都")
        self.drain()
        self.assertEqual(self.top(), [("晴天", 4), ("晴天娃娃", 2), ("A+B", 1), ("成都", 1)])
        self.bump.assert_not_called()

    def test_limits_per_title_and_viewer_reset_together(self):
        self.command("show")
        for viewer in ("123", "456"):
            for title in ("成都", "晴天"):
                for _ in range(4):
                    self.say("想听《" + title + "》", person=viewer)
        self.drain()
        self.assertEqual(self.top(), [("成都", 6), ("晴天", 6)])
        self.command("reset")
        self.say("成都")
        self.say("晴天")
        self.drain()
        self.assertEqual(self.top(), [("成都", 1), ("晴天", 1)])

    def test_rollover_of_short_message_cache_does_not_recount(self):
        self.command("show")
        self.say("成都", message="99999")
        self.say("成都", message="99999")
        self.drain()
        self.host.stream.feed._seen.clear()  # 模拟超出推送去重的 4096 个消息
        self.say("成都", message="99999")
        self.drain()
        self.assertEqual(self.top(), [("成都", 1)])
        self.command("reset")
        self.host.stream.feed._seen.clear()
        self.say("成都", message="99999")
        self.drain()
        self.assertEqual(self.top(), [])
        self.say("成都")
        self.drain()
        self.assertEqual(self.top(), [("成都", 1)])

    def test_only_live_comments_past_receipt_filter_are_counted(self):
        self.protection.configure(True, ["过滤"])
        self.command("show")
        self.say("过滤 晴天", admin=True)
        self.say("成都")
        self.host.accept(dict(event=dict(type="like", id="like", user=dict(id="123", nickname="晴天"))))
        self.stage._inbox.put(dict(kind="comment", viewer="123", text="晴天", snapshot=True, _vote_id="old"))
        self.drain()
        self.assertEqual(self.top(), [("成都", 1)])
        self.assertFalse(self.stage.history["admin"])
        server.STATE["k_playing"] = False
        self.say("过滤 晴天")
        self.drain()
        self.assertEqual(self.top(), [("成都", 1), ("晴天", 1)])

    def test_old_ineligible_messages_never_turn_into_votes_after_rollover(self):
        self.say("晴天", message="before")
        self.command("show")
        self.protection.configure(True, ["过滤"])
        self.say("过滤 晴天", message="blocked")
        for i in range(4):
            self.say("晴天", message=f"limit-{i}")
        self.command("hide")
        self.say("晴天", message="hidden")
        self.command("show")
        self.command("lock")
        self.say("晴天", message="locked")
        self.drain()
        self.assertEqual(self.top(), [("晴天", 3)])
        self.assertEqual(self.votes._total, 3)
        self.assertEqual(len(self.votes._seen_comments), 8)
        self.assertTrue(all(type(key) is bytes and len(key) == 8 for key in self.votes._seen_comments))
        self.assertFalse(any("过滤" in r["text"] for r in self.stage.history["comment"]))
        self.command("reset")
        self.assertEqual(self.votes._total, 0)
        self.protection.configure(False, [])
        self.host.stream.feed._seen.clear()
        for mid in ("before", "limit-3", "hidden", "locked", "blocked"):
            self.say("过滤 晴天" if mid == "blocked" else "晴天", message=mid)
        self.drain()
        self.assertFalse(self.top())
        self.say("晴天", message="new")
        self.drain()
        self.assertEqual(self.top(), [("晴天", 1)])
        self.status("profile")
        self.assertFalse(self.votes._seen_comments)

    def test_endpoints_of_a_round_are_ordered_with_backlogged_comments(self):
        self.say("成都")
        self.command("show", drain=False)
        self.say("晴天")
        self.drain()
        self.assertEqual(self.top(), [("晴天", 1)])
        self.say("成都")
        self.say("成都")
        self.command("lock", drain=False)
        self.say("晴天")
        self.drain()
        self.assertTrue(self.votes.board["locked"])
        self.assertEqual(self.top(), [("成都", 2), ("晴天", 1)])
        old = self.command("reset", drain=False)
        self.say("成都")
        server._handle_cmd(old)
        self.say("成都")
        self.say("成都")
        self.drain()
        self.assertEqual(self.top(), [("成都", 3)])
        self.assertEqual(self.votes.board["round"], 2)
        server._handle_cmd(old)
        self.drain()
        self.assertEqual(self.top(), [("成都", 3)])

    def test_close_board_hide_and_reconnect_retain_only_this_room(self):
        self.command("show")
        self.say("晴天")
        self.drain()
        self.assertEqual(self.stage.board.song_vote["top"], [dict(title="晴天", count=1)])
        self.stage.action("board")
        self.say("晴天")
        self.command("hide", drain=False)
        self.say("晴天")
        self.drain()
        self.assertEqual(self.overlays()[-1], {"visible": False})
        self.command("show")
        self.assertEqual(self.top(), [("晴天", 2)])
        self.status("disconnected")
        self.assertTrue(self.overlays()[-1]["paused"])
        self.say("成都")
        self.status("connected")
        self.say("晴天")
        self.say("晴天")
        self.drain()
        self.assertEqual(self.top(), [("晴天", 3)])
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor") as monitor:
            self.stage.action("board")
            self.assertEqual(monitor.call_args.kwargs["song_vote"], self.votes.board)
        self.status("profile")
        self.assertFalse(self.overlays()[-1]["visible"])
        self.assertFalse(self.top())
        self.assertEqual(self.votes.remote["round"], 0)

    def test_five_on_board_three_in_player_only_control_status_on_ws(self):
        self.command("show")
        self.send.reset_mock()
        for title in ("成都", "晴天", "十年", "后来", "稻香", "晴天娃娃"):
            self.say("保密原文" + title)
        self.stage._drain()
        self.assertFalse(self.overlays())  # 连刷合并，最后一票等空闲轮询送达
        self.drain()
        self.assertEqual(len(self.stage.board.song_vote["top"]), 5)
        self.assertEqual(len(self.overlays()), 1)
        self.assertEqual(self.overlays()[-1]["top"], self.votes.board["top"][:3])
        self.assertNotIn("保密", str(self.overlays()))
        state = json.loads(StateBroadcaster._encode(server.STATE))
        self.assertTrue({"vote_scale", "vote_title", "vote_subtitle"}.isdisjoint(state))
        self.assertEqual(set(state["song_vote"]), {"connected", "available", "visible", "locked", "round",
                                                   "title", "scheduled", "token", "hint"})
        self.assertEqual(state["song_vote"]["title"], "成都")
        self.assertNotIn("保密", str(state))
        self.assertNotIn(self.stage.history["comment"][0]["viewer"], str(state))
        self.say("成都")
        self.drain()
        self.assertEqual(self.overlays()[-1]["top"][0]["count"], 2)
        self.assertEqual(server.STATE["song_vote"], state["song_vote"])

    def test_five_character_display_limit_is_local_to_the_renderer(self):
        first, second = "一起去看流星雨", "一起去看流星的夜晚"
        self.catalog["0"]["title"] = first
        self.catalog["1"]["title"] = second
        server.STATE["setlist"] = ["0", "1"]
        server._push_setlist()
        self.command("show")
        for text in (first[:5], first, second, second):
            self.say(text)
        self.drain()
        self.assertEqual(self.top(), [(second, 2), (first, 1)])
        self.assertEqual(self.overlays()[-1]["top"], self.votes.board["top"])
        self.assertEqual(server.STATE["song_vote"]["title"], second)
        self.command("lock")
        self.command("schedule")
        self.assertEqual(server._queue[0], "1")

    def test_invalid_actions_empty_setlist_and_catalog_changes(self):
        self.command("show", token="old")
        self.command("reset")
        self.assertFalse(self.votes.visible)
        server.STATE["setlist"] = []
        server._push_setlist()
        self.command("show")
        self.assertFalse(self.votes.remote["available"])
        server.STATE["setlist"] = ["0"]
        server._push_setlist()
        self.command("show")
        self.command("lock")
        self.assertFalse(self.votes.locked)
        server.STATE["setlist"] = ["3"]
        server._push_setlist()
        self.say("成都")
        self.say("晴天")
        self.drain()
        self.assertEqual(self.top(), [("晴天", 1)])
        self.command("reset")
        self.say("成都")
        self.say("晴天")
        self.drain()
        self.assertEqual(self.top(), [("成都", 1)])

    def test_catalog_availability_before_stage_and_old_snapshot_after_edit(self):
        self.stage._receive(None)
        prior = server.STATE["song_vote"]
        self.assertFalse(prior["connected"])
        self.assertTrue(prior["available"])
        server.STATE["setlist"] = []
        server._push_setlist()
        self.assertEqual(server.STATE["song_vote"], dict(prior, available=False))
        server._publish_vote(prior, self.votes.board)
        self.assertFalse(server.STATE["song_vote"]["available"])
        server.STATE["setlist"] = ["0"]
        server._push_setlist()
        self.assertEqual(server.STATE["song_vote"], prior)

    def test_winner_is_confirmed_once_without_interrupting_current_song(self):
        self.command("show")
        self.say("晴天")
        self.command("schedule")
        self.assertEqual(server._queue, ["8"])
        self.command("lock")
        self.command("schedule", mid="3", title="成都")
        self.command("schedule")
        self.bump.assert_called_once_with("0")
        self.assertEqual(server._queue, ["0", "8"])
        self.assertEqual(server._now_mid, "singing")
        self.assertTrue(server.STATE["song_vote"]["scheduled"])
        self.assertFalse(any(c.args[0].startswith(("load ", "play", "pause")) for c in self.send.call_args_list))
        self.command("reset")
        self.assertEqual(server._queue, ["0", "8"])
        server.k_advance_paused()
        self.assertEqual(server._now_mid, "0")
        self.assertEqual(server._queue, ["8"])
        self.assertTrue(self.send.call_args.args[0].startswith("load "))

    def test_promote_existing_without_duplicate_and_idle_loads_paused(self):
        server._queue.extend(["3", "0"])
        self.command("show")
        self.say("成都")
        self.command("lock")
        self.command("schedule")
        self.assertEqual(server._queue, ["3", "8", "0"])
        self.bump.assert_not_called()
        server._now_mid = None
        server._queue.clear()
        self.command("reset")
        self.say("十年")
        self.command("lock")
        self.command("schedule")
        self.assertEqual(server._now_mid, "4")
        self.assertFalse(server._queue)
        self.assertNotIn("play", [c.args[0] for c in self.send.call_args_list])

    def test_deleted_winner_is_not_played(self):
        self.command("show")
        self.say("晴天")
        self.command("lock")
        self.catalog.pop("0")
        self.command("schedule")
        self.assertTrue(self.votes.remote["hint"])
        self.assertFalse(self.votes.scheduled)
        self.bump.assert_not_called()

    def test_position_is_the_only_vote_setting_saved_and_restart_replays_top(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "state.json"
        self.command("show")
        self.say("晴天")
        self.drain()
        frame = dict(playing=False, pos=0, dur=0, key=0, vocal=False, mid="", title="", artist="")
        proc = SimpleNamespace(stdout=["STATE " + json.dumps(dict(frame, song_vote_pos=p))
                                       for p in ([345, 156], None, [-3, 42], [False, 1])])
        with patch.multiple(server, PERSIST_PATH=str(path), _persist_ready=True, _player_proc=proc):
            server._player_reader(proc)
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["song_vote_pos"], [345, 156])
        self.assertNotIn("song_vote", saved)
        self.send.reset_mock()
        with patch("server._start_child"), patch("server.threading.Thread"), \
                patch("server._gift_delivery_exec"), patch("server._player_proc"), patch("builtins.print"):
            server.start_player()
        self.send.assert_any_call("song_vote_pos 345 156")
        self.assertEqual(self.overlays()[0]["top"], [{"title": "晴天", "count": 1}])
