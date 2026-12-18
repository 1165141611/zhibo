"""送礼飘屏的合成推送、遥控和绿幕管道回归。只使用临时偏好与模拟设备。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import server
from gift_fly import GiftFly
from mate_art import asset_key
from mate_dy_view import HostMessages
from mate_events import board_history
from mate_monitor import record_event
from state_broadcast import StateBroadcaster


ICON = "https://p3-webcast.douyinpic.com/static/gift-test.png"


class FlyFlow(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        for module in ("gift_fly", "mate_dy_view", "mate_dy_events", "mate_monitor"):
            self.enterContext(patch(module + ".monotonic", lambda: self.now))
        self.commands = []
        self.fly = GiftFly(self.commands.append, Mock())
        self.fly.connect(True)
        self.fly.set_enabled(True)
        self.commands.clear()
        self.history = board_history(dy=True)
        self.host = HostMessages("123", self.receive, Mock(), update_images=True)
        self.seq = 0

    def receive(self, item, generation=None):
        added = item["count"]
        record_event(self.history, item, gift_display_threshold=9999)
        self.fly.gift(self.history["gift"][0], added=added, threshold=20,
                      generation=self.fly.generation if generation is None else generation)

    def emit(self, count, *, unit=1, group="", viewer="1234", completed=True, mid=None):
        self.seq += 1
        gift = dict(id="99", name="测试花", count=count, diamondCount=unit,
                    groupId=group, completed=completed, image=ICON)
        self.host.accept(dict(event=dict(id=mid or str(self.seq), type="gift", gift=gift,
                                         user=dict(id=viewer, nickname="合成观众"))))

    def batch(self):
        self.fly.flush()
        self.assertEqual(len(self.commands), 1)
        command = self.commands.pop()
        self.assertTrue(command.startswith("gift_fly "))
        return json.loads(command.removeprefix("gift_fly "))

    def test_first_icon_wait_is_per_combo_and_latest_count_enters_once(self):
        art = Mock()
        art.fly_icon.return_value = None
        self.emit(21, group="a", completed=False)
        self.fly.flush(art)
        self.assertFalse(self.commands)
        self.now += .2
        self.emit(40, group="a", completed=False)
        self.fly.gift(dict(name="其他", text="已就绪", unit_price=500, source="dy-bot", gift_image="ready"),
                      added=1, threshold=20, generation=self.fly.generation)
        art.fly_icon.side_effect = lambda url: "a"*32 if url == "ready" else None
        self.fly.flush(art)
        item, = json.loads(self.commands.pop().removeprefix("gift_fly "))
        self.assertEqual(item["gift"], "已就绪")
        self.now += .2
        self.emit(60, group="a")
        art.fly_icon.side_effect = lambda url: asset_key(url)
        self.fly.flush(art)
        item, = json.loads(self.commands.pop().removeprefix("gift_fly "))
        self.assertEqual((item["icon"], item["count"], item["update"]), (asset_key(ICON), 60, False))
        self.assertFalse(self.fly._pending)
        self.assertFalse(self.fly._waiting)

    def test_waiting_entrance_uses_count_and_tier_from_same_qualifying_event(self):
        art = Mock()
        art.fly_icon.side_effect = [None, asset_key(ICON)]
        row = dict(name="甲", text="测试花", unit_price=1, source="dy-bot", gift_image=ICON)
        self.fly.gift(row, added=21, threshold=20, generation=self.fly.generation)
        self.fly.flush(art)
        self.now += .1
        self.fly.gift(row, added=81, threshold=200, generation=self.fly.generation)
        self.fly.flush(art)
        item, = json.loads(self.commands.pop().removeprefix("gift_fly "))
        self.assertEqual((item["count"], item["tier"], item["update"]), (21, 0, False))
        self.now += .1
        self.fly.gift(row, added=99, threshold=200, generation=self.fly.generation)
        updated, = self.batch()
        self.assertEqual((updated["count"], updated["tier"], updated["update"]), (201, 1, True))

    def test_full_cold_batch_leaves_space_for_new_ready_gifts(self):
        art = Mock()
        art.fly_icon.side_effect = lambda key: None if key == ICON else "a" * 32
        row = dict(name="甲", text="慢图", unit_price=21, source="dy-bot", gift_image=ICON)
        for i in range(20):
            self.fly.gift(row.copy(), added=1, threshold=20, generation=self.fly.generation)
            if i == 9:
                self.fly.flush(art)
                self.now += .1
        self.fly.flush(art)
        self.assertEqual(len(self.fly._waiting), 10)
        self.assertFalse(self.commands)
        self.now += .1
        self.fly.gift(dict(row, text="快图", gift_image="ready"), added=1, threshold=20,
                      generation=self.fly.generation)
        self.fly.flush(art)
        ready, = json.loads(self.commands.pop().removeprefix("gift_fly "))
        self.assertEqual(ready["gift"], "快图")
        self.now += .1
        art.fly_icon.side_effect = lambda key: "a" * 32
        self.fly.flush(art)
        items = json.loads(self.commands.pop().removeprefix("gift_fly "))
        self.assertEqual([i["id"] for i in items], list(range(1, 11)))
        self.assertFalse(self.fly._waiting)

    def test_image_wait_timeout_and_disconnect_drop_stale_entries(self):
        art = Mock()
        art.fly_icon.return_value = None
        self.emit(30, group="a")
        self.fly.flush(art)
        self.now += 8.1
        self.fly.flush(art)
        item, = json.loads(self.commands.pop().removeprefix("gift_fly "))
        self.assertEqual(item["icon"], "")
        self.emit(25, group="b")
        self.now += .1
        self.fly.flush(art)
        self.fly.connect(False)
        self.now += 10
        self.fly.flush(art)
        self.assertEqual(self.commands, ["gift_fly clear"])

    def test_waiting_entrance_cannot_replay_after_sustained_priority_traffic(self):
        art = Mock()
        art.fly_icon.return_value = None
        self.emit(25, group="a", completed=False)
        self.fly.flush(art)
        art.fly_icon.return_value = asset_key(ICON)
        for i in range(8):
            self.now += 1
            self.emit(26 + i, group="a", completed=False)
            for j in range(10):
                self.emit(1, unit=1000, group=f"premium-{i}-{j}")
            self.fly.flush(art)
            batch = json.loads(self.commands.pop().removeprefix("gift_fly "))
            self.assertEqual([item["tier"] for item in batch], [2] * 10)
        self.now += .2
        self.fly.flush(art)
        self.assertFalse(self.commands)
        self.assertFalse(self.fly._waiting)
        # 上一候选过期后，新的增量仍可重新等图，不能沿用已经失效的截止时刻。
        self.now += .2
        art.fly_icon.return_value = None
        self.emit(40, group="a")
        self.fly.flush(art)
        self.assertFalse(self.commands)
        self.assertTrue(self.fly._waiting)

    def test_low_price_merges_even_when_hidden_and_animates_only_above_threshold(self):
        self.emit(10, group="a")
        self.now += 3
        self.emit(10, group="b")
        self.fly.flush()
        self.assertFalse(self.commands)
        self.emit(1, group="c")
        first, = self.batch()
        self.assertEqual((first["count"], first["tier"], first["update"]), (21, 0, False))
        self.now += .03
        self.emit(14, group="d")
        self.fly.flush()
        self.assertFalse(self.commands)
        self.now += .06
        self.emit(31, group="e")
        latest, = self.batch()
        # 同一条只在入场时发图，计数更新不能触发重新取图或重复发送内存缩略图。
        self.assertEqual(latest, dict(first, count=66, update=True, icon=""))
        self.assertEqual([r["count"] for r in self.history["gift"]], [66])
        self.now += 3.01
        self.emit(21, group="f")
        other, = self.batch()
        self.assertNotEqual(first["id"], other["id"])
        self.assertFalse(other["update"])
        self.assertEqual(other["count"], 21)

    def test_expensive_combo_uses_positive_deltas_despite_reordering_and_other_viewers(self):
        self.emit(2, unit=10, group="a", completed=False)
        self.fly.flush()
        self.assertFalse(self.commands)
        self.emit(3, unit=10, group="a", completed=False)
        start, = self.batch()
        self.assertEqual(start["count"], 3)
        self.now += .1
        self.emit(3, unit=10, group="a", completed=False)
        self.emit(2, unit=10, group="a", completed=False)
        self.emit(10, unit=10, group="a", viewer="5678")
        self.emit(100, unit=10, group="a", mid="finish")
        self.emit(100, unit=10, group="a", mid="finish")
        finish, other = self.batch()
        self.assertEqual(finish, dict(start, count=100, tier=2, update=True, icon=""))
        self.assertEqual((other["count"], other["tier"], other["update"]), (10, 1, False))
        self.assertNotEqual(start["id"], other["id"])
        # 单价超过看板的低价合并范围，右上仍保留四行。
        self.assertEqual([r["count"] for r in self.history["gift"]], [97, 10, 1, 2])

    def test_delayed_combo_frame_keeps_its_run_when_newer_low_price_row_merges(self):
        self.emit(10, group="a", completed=False)
        self.emit(1, viewer="other", group="b")
        self.emit(1, group="c", completed=False)
        self.emit(21, group="a")
        # 看板按相邻礼物合并，连击 A 的新增 11 件仍须让原连击跨过飘屏门槛。
        self.assertEqual([r["count"] for r in self.history["gift"]], [12, 1, 10])
        first, = self.batch()
        self.assertEqual(first["count"], 21)
        self.now += .1
        self.emit(22, group="c")
        second, = self.batch()
        self.assertEqual(second["count"], 22)
        self.assertNotEqual(first["id"], second["id"])

    def test_close_drops_pending_and_reopen_counts_only_new_increments_on_same_row(self):
        self.emit(21)
        old_generation = self.fly.generation
        self.fly.set_enabled(False)
        self.emit(50)
        self.fly.set_enabled(True)
        delayed = dict(source="dy-bot", kind="gift", gift_id="99", text="测试花", snapshot=False,
                       viewer=self.history["gift"][0]["viewer"], count=99, unit_price=1)
        self.receive(delayed, old_generation)
        self.emit(20)
        self.fly.flush()
        self.assertEqual(self.commands, ["gift_fly clear"])
        self.commands.clear()
        self.emit(1)
        fresh, = self.batch()
        self.assertEqual((fresh["count"], fresh["update"]), (21, False))
        self.assertEqual([r["count"] for r in self.history["gift"]], [191])

    def test_new_increment_after_full_pipe_gets_an_entrance(self):
        self.emit(1, unit=100, group="a", completed=False)
        with patch.object(self.fly, "_send", return_value=False):
            self.fly.flush()
        self.now += .1
        self.emit(10, unit=100, group="a")
        row, = self.batch()
        self.assertEqual((row["count"], row["tier"], row["update"]), (10, 2, False))

    def test_disconnect_clears_pending_and_does_not_replay_on_reconnect(self):
        self.emit(1, unit=100, group="a", completed=False)
        before, = self.batch()
        self.emit(2, unit=100, group="a", completed=False)
        self.fly.connect(False)
        self.emit(3, unit=100, group="a", completed=False)
        self.fly.connect(True)
        self.now += .2
        self.fly.flush()
        self.assertEqual(self.commands, ["gift_fly clear"])
        self.commands.clear()
        self.emit(4, unit=100, group="a")
        after, = self.batch()
        self.assertNotEqual(before["id"], after["id"])
        self.assertEqual((after["count"], after["update"]), (1, False))

    def test_disabled_sources_invalid_increments_and_unknown_price(self):
        row = dict(source="dy-bot", text="测试花", unit_price=100)
        for invalid in (dict(snapshot=True), dict(source="ocr"), dict(unit_price=None), dict(unit_price=0)):
            self.fly.gift(row | invalid, added=1, threshold=20, generation=self.fly.generation)
        for added in (True, 0, -1, 1.5):
            self.fly.gift(row.copy(), added=added, threshold=0, generation=self.fly.generation)
        self.fly.flush()
        self.assertFalse(self.commands)
        self.fly.gift(dict(row, unit_price=None), added=1, threshold=0, generation=self.fly.generation)
        self.assertEqual(self.batch()[0]["tier"], 0)

    def test_bounded_combo_index_and_pending_batch_prioritize_large_gifts(self):
        for number in range(4200):
            self.emit(1, unit=21, group=str(number + 1))
        self.emit(1, unit=100, group="medium")
        self.emit(1, unit=1000, group="large")
        self.assertLessEqual(len(self.fly._combos), 4096)
        self.assertLessEqual(len(self.fly._pending), 10)
        items = self.batch()
        self.assertEqual([r["tier"] for r in items], [2, 1] + [0] * 8)
        self.assertEqual(len({r["id"] for r in items}), 10)
        self.now += 1
        self.fly.flush()
        self.assertFalse(self.commands)


class FlyPipe(unittest.TestCase):
    def test_switch_or_room_change_invalidates_batches_already_in_pipe_queue(self):
        with (patch.object(server, "_player_io_exec") as io, patch.object(server, "_player_write") as write,
              patch.object(server, "_fly_writes", server.threading.BoundedSemaphore(2)),
              patch.dict(server.STATE, gift_fly={"token": "previous"})):
            self.assertTrue(server._player_send("gift_fly []"))
            server.STATE["gift_fly"] = {"token": "current"}
            self.assertTrue(server._player_send("gift_fly clear"))
            self.assertTrue(server._player_send("gift_fly [{}]"))
            for invocation in io.submit.call_args_list:
                task, *args = invocation.args
                task(*args)
            self.assertEqual([item.args[0] for item in write.call_args_list],
                             ["gift_fly clear", "gift_fly [{}]"])
            self.assertTrue(server._fly_writes.acquire(blocking=False))
            self.assertTrue(server._fly_writes.acquire(blocking=False))

    def test_slow_pipe_drops_old_batches_but_never_blocks_controls(self):
        queued = []
        with (patch.object(server, "_player_io_exec") as io, patch.object(server, "_player_write") as write,
              patch.object(server, "time") as clock, patch.object(server, "_fly_writes", server.threading.BoundedSemaphore(2))):
            clock.monotonic.return_value = 10
            io.submit.side_effect = lambda *task: queued.append(task)
            for _ in range(100):
                server._player_send("gift_fly []")
            for cmd in ("pause", "gift_fly clear", "gift_fly demo pair"):
                server._player_send(cmd)
            self.assertEqual(len(queued), 5)
            clock.monotonic.return_value = 13
            for task, *args in queued:
                task(*args)
            self.assertEqual([c.args[0] for c in write.call_args_list],
                             ["pause", "gift_fly clear", "gift_fly demo pair"])
            self.assertTrue(server._player_send("gift_fly []"))
            task, *args = queued[-1]
            task(*args)
            write.assert_called_with("gift_fly []")


class FlyRemote(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "state.json"
        self.send = Mock()
        self.fly = GiftFly(self.send, server._publish_fly)
        self.tasks = []
        self.enterContext(patch.multiple(
            server, _gift_fly=self.fly, _ui_post=self.tasks.append, _desktop_panel=Mock(),
            _broadcast=Mock(), _threadsafe_broadcast=Mock(), _player_send=self.send,
            PERSIST_PATH=str(self.path), _persist_ready=True, _desktop_preferences={},
            _fly_pos=None, _song_vote_pos=None, current_settings=Mock(), studio_win=Mock(),
            _midi=Mock(snapshot=Mock(return_value=dict(mute_state={})))))
        self.enterContext(patch.dict(server.STATE, gift_fly=self.fly.remote))
        self.enterContext(patch("gift_fly.monotonic", return_value=100.))

    def test_mobile_can_preset_without_room_or_panel_then_desktop_can_switch_off(self):
        self.assertFalse(self.fly.enabled)
        self.assertFalse(self.fly.connected)
        with patch.object(server, "_desktop_panel", None):
            server._handle_cmd(dict(cmd="gift_fly", enabled=True, token=self.fly.remote["token"]))
            self.assertFalse(self.fly.enabled)
            self.tasks.pop()()
        self.assertTrue(server.STATE["gift_fly"]["enabled"])
        self.assertTrue(json.loads(self.path.read_bytes())["gift_fly_enabled"])
        with patch.object(server, "_save_persist") as save:
            self.fly.connect(True)
            self.assertTrue(server.STATE["gift_fly"]["connected"])
            save.assert_not_called()
        server._desktop_panel.sync_gift_fly.reset_mock()
        self.fly.set_enabled(False)
        server._desktop_panel.sync_gift_fly.assert_called_once()
        self.assertFalse(server.STATE["gift_fly"]["enabled"])
        self.assertFalse(json.loads(self.path.read_bytes())["gift_fly_enabled"])
        self.send.assert_called_with("gift_fly clear")

    def test_invalid_commands_and_old_tokens_rejected_before_and_after_ui_dispatch(self):
        token = self.fly.remote["token"]
        for value in ("true", 1, None, {}, []):
            server._handle_cmd(dict(cmd="gift_fly", enabled=value, token=token))
        for invalid in ("old", None, True, [token]):
            server._handle_cmd(dict(cmd="gift_fly", enabled=True, token=invalid))
        self.assertFalse(self.tasks)
        self.assertFalse(self.path.exists())
        command = dict(cmd="gift_fly", enabled=True, token=token)
        server._handle_cmd(command)
        self.fly.set_enabled(True)
        self.fly.set_enabled(False)
        self.tasks.pop()()
        self.assertFalse(self.fly.enabled)
        server._handle_cmd(command)
        self.assertFalse(self.tasks)
        server._handle_cmd(dict(command, token=self.fly.remote["token"]))
        self.fly.connect(True)
        self.tasks.pop()()
        self.assertFalse(self.fly.enabled)

    def test_only_three_remote_fields_and_no_event_or_token_in_preferences(self):
        self.fly.connect(True)
        self.fly.set_enabled(True)
        self.send.reset_mock()
        server._threadsafe_broadcast.reset_mock()
        gift = dict(source="dy-bot", name="昵称\n测试\u2028", viewer="匿名标识", text="礼物\r测试",
                    gift_image=ICON, unit_price=88, _fly_combo="私有组号")
        self.fly.gift(gift, added=1, threshold=20, generation=self.fly.generation)
        self.fly.flush()
        self.send.assert_called_once()
        payload = self.send.call_args.args[0]
        self.assertEqual(len(payload.splitlines()), 1)
        item, = json.loads(payload.removeprefix("gift_fly "))
        self.assertEqual(set(item), {"id", "name", "gift", "icon", "tier", "update", "count"})
        self.assertEqual((item["name"], item["gift"], item["icon"]), ("昵称测试", "礼物测试", asset_key(ICON)))
        self.assertNotIn(ICON, payload)
        server._threadsafe_broadcast.assert_not_called()
        state = json.loads(StateBroadcaster._encode(server.STATE))
        self.assertEqual(state["gift_fly"], self.fly.remote)
        self.assertEqual(set(state["gift_fly"]), {"enabled", "connected", "token"})
        self.assertFalse(any(key.startswith("fly_") for key in state))
        server._save_persist()
        saved = json.loads(self.path.read_bytes())
        self.assertNotIn("gift_fly", saved)
        self.assertNotIn(self.fly.remote["token"], str(saved))
        for value in ("昵称", "礼物测试", "匿名标识", "私有组号", ICON, item["icon"]):
            self.assertNotIn(value, str(saved))
            self.assertNotIn(value, str(state))

    def test_position_style_and_enabled_restore_without_connection_or_animation(self):
        server._fly_pos = [380, 450]
        server.STATE.update(fly_scale=.83, fly_duration=6., fly_name_color="#abcdef")
        self.fly.connect(True)
        self.fly.set_enabled(True)
        saved = json.loads(self.path.read_bytes())
        self.send.reset_mock()
        with patch.object(server, "_gift_fly", GiftFly(self.send, server._publish_fly)), patch("builtins.print"):
            server._fly_pos = None
            server.STATE.update(fly_scale=1., fly_duration=3., fly_name_color="#000000")
            server._restore_persist()
            self.assertTrue(server.STATE["gift_fly"]["enabled"])
            self.assertFalse(server.STATE["gift_fly"]["connected"])
            self.assertNotEqual(server.STATE["gift_fly"]["token"], self.fly.remote["token"])
            self.assertEqual(server._fly_pos, [380, 450])
            for key in ("fly_scale", "fly_duration", "fly_name_color"):
                self.assertEqual(server.STATE[key], saved[key])
            self.path.write_text(json.dumps(dict(saved, gift_fly_enabled=1, fly_pos=[True, 1])), encoding="utf-8")
            server._restore_persist()
            self.assertFalse(server.STATE["gift_fly"]["enabled"])
            self.assertIsNone(server._fly_pos)
        self.send.assert_not_called()
