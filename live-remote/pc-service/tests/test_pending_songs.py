"""合成点歌、排队移除及安卓按版本拉取。只在进程内调用 ASGI，不启动服务或硬件。"""

import asyncio
import json
from queue import SimpleQueue
import unittest
from unittest.mock import Mock, patch

import server
from mate_stage import StageControl
from pending_songs import PendingSongs, RemovePending
from song_vote import SongVote, ballot
from state_broadcast import StateBroadcaster


def gift(viewer, price=21, **fields):
    return dict(kind="gift", viewer=viewer, text="合成礼物", name="未公开昵称", count=1,
                unit_price=price, gift_id="301", source="dy-bot", snapshot=False) | fields


def comment(viewer, title, **fields):
    return dict(kind="comment", viewer=viewer, text="我想听" + title, name="同名",
                source="dy-bot", snapshot=False) | fields


async def get_pending(version):
    scope = dict(type="http", method="GET", path="/pending-songs", root_path="",
                 headers=[] if version is None else [(b"x-pending-version", version.encode())],
                 query_string=b"", http_version="1.1", scheme="http")
    frames = []

    async def send(message):
        frames.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    await server.app(scope, receive, send)
    return frames[0]["status"], dict(frames[0]["headers"]), b"".join(m["body"] for m in frames[1:])


class PendingTest(unittest.TestCase):
    def setUp(self):
        self.now = 50.
        self.enterContext(patch("pending_songs.monotonic", lambda: self.now))
        self.pending = PendingSongs(server._publish_pending)
        self.enterContext(patch.multiple(server, _pending_songs=self.pending,
                                         _broadcast=Mock(), _threadsafe_broadcast=Mock()))
        self.enterContext(patch.dict(server.STATE, pending_version=self.pending.version))
        votes = SongVote(Mock(), Mock())
        votes.catalog = ballot(enumerate(("成都", "理想", "晴天", "小幸运")))
        self.stage = StageControl(Mock(), Mock(), votes=votes, pending=self.pending)
        self.addCleanup(self.stage.close)
        self.rows = self.stage.requests.rows
        self.inbox = self.pending.inbox = self.stage._inbox = SimpleQueue()
        self.stage._receive("connected")

    def send(self, *items, delta=.2):
        self.now += delta
        for item in items:
            self.inbox.put(item)
        while not self.inbox.empty():
            self.stage._drain()

    def mobile(self):
        version = server.STATE["pending_version"]
        data = json.loads(self.pending.read(version))
        self.assertEqual(data["version"], version)
        return data["items"]

    def remove(self, ticket):
        server._handle_cmd({"cmd": "pending_remove", "id": ticket["id"]})
        self.stage._drain()

    def test_time_order_is_qualification_not_comment_time_or_last_edit(self):
        self.send(gift("a"), gift("b"), gift("c"), comment("c", "理想"), comment("a", "成都"))
        a, c = self.mobile()
        self.assertEqual([a["number"], c["number"]], [1, 3])
        self.send(comment("b", "晴天"), comment("a", "小幸运"))
        edited, b, unchanged = self.mobile()
        self.assertEqual(unchanged, c)
        self.assertEqual(b["number"], 2)
        self.assertNotEqual(a["id"], edited["id"])
        self.assertEqual(edited["songs"], ["成都", "小幸运"])
        self.assertEqual([e["number"] for e in self.rows], [1, 2, 3])
        self.remove(a)
        self.assertEqual(self.rows.total, 3)
        self.remove(b)
        self.assertEqual(self.mobile(), [edited, c])
        self.assertEqual([r["number"] for r in self.rows], [1, 3])
        self.remove(b)
        self.assertEqual(self.rows.total, 2)
        self.assertEqual((self.stage.comments, self.stage.gifts), (4, 3))

    def test_remove_old_ticket_preserves_new_ticket_same_account_and_other_same_name(self):
        self.send(gift("a"), comment("a", "晴天"), gift("b"), comment("b", "成都"),
                  gift("a"), comment("a", "理想"))
        first, other, latest = self.mobile()
        self.remove(first)
        self.send(comment("a", "成都"))
        self.assertEqual(self.mobile()[0], other)
        self.assertEqual(self.mobile()[1]["songs"], ["理想", "成都"])
        self.assertEqual(self.rows[-1]["donor"].total, 42)
        self.assertNotEqual(self.mobile()[1]["id"], latest["id"])

    def test_remove_closes_merged_row_until_new_qualifying_gift(self):
        self.send(gift("a", 7, count=2, _gift_at=1), comment("a", "晴天"))
        self.assertFalse(self.mobile())
        self.send(gift("a", 7, _gift_at=2), comment("a", "成都"))
        self.remove(self.mobile()[0])
        self.send(gift("a", 7, _gift_at=3), comment("a", "理想"), gift("a", 13), comment("a", "晴天"))
        self.assertEqual(self.mobile(), [])
        self.send(gift("a"), comment("a", "小幸运"))
        self.assertEqual(self.mobile()[0]["songs"], ["小幸运"])
        self.assertEqual(self.rows[0]["donor"].total, 62)

    def test_queued_edit_beats_remove_and_earlier_confirmation_cannot_remove_next_room(self):
        self.send(gift("a"), comment("a", "成都"))
        first, = self.mobile()
        self.inbox.put(comment("a", "理想"))
        self.remove(first)
        edited, = self.mobile()
        self.assertEqual(edited["songs"], ["成都", "理想"])
        self.send("disconnected", "connected", "close_board")
        self.assertEqual(self.mobile(), [edited])
        self.inbox.put("reset")
        self.inbox.put("connected")
        self.inbox.put(gift("a"))
        self.inbox.put(comment("a", "成都"))
        self.remove(edited)
        new, = self.mobile()
        self.assertEqual(new["number"], first["number"])
        self.assertNotEqual(first["id"], new["id"])
        self.send(None)
        self.assertEqual(self.mobile(), [])
        self.assertIsNone(self.pending.inbox)

    def test_bad_ids_rejected_and_rendered_truncation_invalidates_old_dialog(self):
        self.send(gift("a"), comment("a", "成都"), comment("a", "理想"))
        before, = self.mobile()
        for value in (None, True, 1, "", [], {}, "x"*32, before["id"] + "0"):
            self.assertFalse(self.pending.submit(value))
        self.assertTrue(self.inbox.empty())
        self.rows[0]["truncated"] = True
        self.rows[0]["songs"].pop()
        self.remove(before)
        after, = self.mobile()
        self.assertEqual(after["songs"], ["成都"])
        self.assertTrue(after["truncated"])
        self.assertNotEqual(after["id"], before["id"])

    def test_mobile_sees_overflow_and_removal_refills_same_board_without_new_chat(self):
        for i in range(83):
            self.send(gift(str(i)), comment(str(i), "成都"))
        self.assertEqual(len(self.rows), 80)
        self.assertEqual(self.rows.total, 83)
        rows = self.mobile()
        self.assertEqual(len(rows), 83)
        self.stage.board = Mock(closed=False, offset={"request": 0})
        self.remove(rows[0])
        self.stage.board.draw.assert_called_once()
        self.assertEqual([r["number"] for r in self.rows], list(range(2, 82)))
        self.assertEqual(self.rows.total, 82)
        self.remove(rows[-1])
        self.assertEqual(self.mobile(), rows[1:-1])
        self.assertEqual(self.rows[-1]["number"], 81)

    def test_api_no_store_and_only_opaque_version_in_remote_state(self):
        original = self.pending.version
        self.send(gift("private-id"), comment("private-id", "成都", badges=["private-badge"],
                                             name="张三🧑‍🎤甲乙丙", is_admin=True))
        for bad in (original, "", None):
            status, headers, body = asyncio.run(get_pending(bad))
            self.assertEqual((status, body), (409, b""))
            self.assertEqual(headers[b"cache-control"], b"no-store")
        code, headers, body = asyncio.run(get_pending(self.pending.version))
        self.assertEqual(code, 200)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        item, = json.loads(body)["items"]
        self.assertEqual(set(item), {"number", "name", "id", "songs", "truncated", "time"})
        self.assertRegex(item["time"], r"^\d\d:\d\d$")
        self.assertRegex(item["id"], r"^[a-f0-9]{32}$")
        self.assertEqual(item["name"], "张三🧑‍🎤甲乙")
        state = json.loads(StateBroadcaster._encode(server.STATE))
        self.assertEqual(state["pending_version"], self.pending.version)
        self.assertNotIn(item["id"], str(state))
        for private in ("private-id", "private-badge", "我想听", "合成礼物", "张三🧑‍🎤甲乙丙"):
            self.assertNotIn(private, body.decode())
            self.assertNotIn(private, str(state))

    def test_short_read_grace_never_grants_stale_removal_and_ends_on_clear(self):
        self.send(gift("a"), comment("a", "成都"))
        version = self.pending.version
        before = self.pending.read(version)
        ticket, = self.mobile()
        self.send(comment("a", "理想"))
        self.assertEqual(self.pending.read(version), before)
        self.assertFalse(self.pending.submit(ticket["id"]))
        self.now += 1.1
        self.assertIsNone(self.pending.read(version))
        version = self.pending.version
        self.send(gift("b"), comment("b", "晴天"))
        self.remove(self.mobile()[0])
        self.assertIsNone(self.pending.read(version))
        version = self.pending.version
        self.send(comment("b", "小幸运"))
        self.send("reset")
        self.assertIsNone(self.pending.read(version))

    def test_flood_publishes_latest_immutable_snapshot_after_quiet_and_no_idle_traffic(self):
        self.send(gift("a"), comment("a", "成都"))
        version = self.pending.version
        self.send(comment("a", "理想"), comment("a", "晴天"), delta=.01)
        self.assertEqual(self.pending.version, version)
        self.assertEqual(self.mobile()[0]["songs"], ["成都"])
        self.now += .2
        self.stage._drain()
        self.assertEqual(self.mobile()[0]["songs"], ["成都", "理想", "晴天"])
        version = self.pending.version
        self.send(comment("a", "不听成都"), gift("b"), comment("c", "成都"))
        self.assertEqual(self.pending.version, version)
        self.assertFalse(self.stage.board)
        self.remove(self.mobile()[0])
        self.assertFalse(self.rows)
        self.assertFalse(self.mobile())
