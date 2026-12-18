import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mate_dy_events import DyEvents
from mate_web import listen_file


def message(**fields):
    event = dict(id="msg-a", type="chat", content="想听《成都》",
                 user={"nickname": "听众", "id": 9007199254740992})
    event.update(fields)
    return dict(kind="event", source="dy-live-companion",
                room={"url": "https://live.douyin.com/123?test=1"}, event=event)


class DyEventsTest(unittest.TestCase):
    def setUp(self):
        self.feed = DyEvents("123")

    def test_song_and_gift_same_viewer(self):
        chat = self.feed.decode(message())
        gift = self.feed.decode(message(id="msg-b", type="gift", gift=dict(name="小心心", count=2),
                                        user=dict(nickname="听众", id="9007199254740992")))
        self.assertRegex(chat["viewer"], r"^[0-9a-f]{16}$")
        shared = dict(name="听众", viewer=chat["viewer"], snapshot=False, source="dy-bot")
        self.assertEqual(chat, dict(shared, kind="comment", text="想听《成都》", count=0, song="成都"))
        self.assertEqual(gift, dict(shared, kind="gift", text="小心心", count=2, song=""))
        other = self.feed.decode(message(id="msg-c", user=dict(nickname="听众", id=9007199254740993)))
        self.assertNotEqual(other["viewer"], chat["viewer"])
        self.assertNotEqual(DyEvents("123").decode(message())["viewer"], chat["viewer"])
        self.assertEqual(self.feed.decode(message(id="msg-d", user=dict(nickname="听众")))["viewer"], "")

    def test_only_expected_room_and_source(self):
        for room in ("", "123/", "１２３", "all"):
            with self.assertRaises(ValueError):
                DyEvents(room)
        for item in (dict(message(), source="other"), dict(message(), kind="status"),
                     dict(message(), room=dict(url="https://live.douyin.com/1234")),
                     dict(message(), room=dict(url="https://other.example/123")),
                     dict(message(), room=None), message(type="like"), message(id=None)):
            self.assertIsNone(self.feed.decode(item))
        self.assertIsNotNone(self.feed.decode(message()))
        self.assertIsNone(self.feed.decode(message()))

    def test_admin_flag_is_per_comment_and_requires_boolean(self):
        user = dict(id="123", nickname="管理员")
        row = self.feed.decode(message(user=dict(user, isAdmin=True)))
        self.assertIs(row["is_admin"], True)
        self.assertEqual(row["song"], "成都")
        for i, flag in enumerate((False, "true", 1, None)):
            row = self.feed.decode(message(id=f"c{i}", user=dict(user, isAdmin=flag), content="管"))
            self.assertNotIn("is_admin", row)
        for kind in ("like", "follow", "gift"):
            row = self.feed.decode(message(id=kind, type=kind, user=dict(user, isAdmin=True),
                                           like=dict(count=1), gift=dict(name="花", count=1)))
            self.assertNotIn("is_admin", row)

    def test_admin_badge_matches_only_validated_badge_assets(self):
        badge = "https://p3-webcast.douyinpic.com/badge-test.png"
        grade = "https://p3-webcast.douyinpic.com/grade.png"
        key = "8efbf8dbdaea61bd88f5986e0f2a7a2a"
        with patch("mate_art.asset_key", side_effect=lambda url: key if url == badge else "other"):
            row = self.feed.decode(message(user=dict(badges=[grade, badge])))
            self.assertIs(row["is_admin"], True)
            self.assertEqual(row["badges"], [grade, badge])
            ordinary = self.feed.decode(message(id="b", user=dict(badges=[grade], payIcon=badge)))
            self.assertNotIn("is_admin", ordinary)
        for i, invalid in enumerate(("cached:" + key, "https://example.invalid/badge.png", key)):
            with patch("mate_art.asset_key") as lookup:
                row = self.feed.decode(message(id=f"i{i}", user=dict(badges=[invalid])))
                lookup.assert_not_called()
                self.assertNotIn("is_admin", row)

    def test_repeated_images_are_validated_per_session_and_keep_new_signatures(self):
        from mate_art import asset_key, image_url
        base = "https://p3-webcast.douyinpic.com/badge.png?s="
        with patch("mate_art.asset_key", wraps=asset_key) as keys, patch("mate_art.image_url", wraps=image_url) as check:
            first = self.feed.decode(message(user=dict(badges=[base + "1"])))
            before = check.call_count
            second = self.feed.decode(message(id="b", user=dict(badges=[base + "1", {}, []])))
            self.assertIs(first["badges"][0], second["badges"][0])
            self.assertEqual(check.call_count, before)
            self.assertEqual(keys.call_count, 1)
            other = self.feed.decode(message(id="c", user=dict(badges=[base + "2"])))
            self.assertEqual(other["badges"], [base + "2"])
            DyEvents("123").decode(message(user=dict(badges=[base + "1"])))
            self.assertEqual(keys.call_count, 3)
        for i in range(520):
            self.feed.decode(message(id=str(i + 1), user=dict(badges=[base + str(i)])))
        self.assertEqual(len(self.feed._images), 512)
        self.assertEqual(self.feed._is_admin_badge.cache_info().currsize, 128)
        self.assertNotIn(base + "1", self.feed._images)

    def test_shared_key_and_invalid_ids(self):
        key = b"x" * 32
        front = DyEvents("123", key=key)
        second = DyEvents("123", key=key)
        delivered = front.decode(message())["viewer"]
        self.assertEqual(delivered, second.viewer_id("9007199254740992"))
        self.assertNotEqual(delivered, self.feed.viewer_id(9007199254740992))
        for value in (None, True, 0, -1, 3.5, {}, "0", "-1", "", "    ", "a b",
                      "NULL", "undefined", "Anonymous", "\udc00"):
            self.assertEqual(front.viewer_id(value), "")
        for bad_key in (b"", b"x" * 33, "bad"):
            with self.assertRaises(ValueError):
                DyEvents("123", key=bad_key)

    def test_broken_payload_does_not_consume_id(self):
        for bad in (None, b"\xff", [], message(content="\ud800"),
                    message(user=dict(nickname="\udc00")), message(id=" \t")):
            self.assertIsNone(self.feed.decode(bad))
        self.assertEqual(self.feed.decode(message())["song"], "成都")

    def gift(self, mid, total, completed, uid=1, gid="7", group=None):
        return self.feed.decode(message(id=mid, type="gift", user=dict(id=uid),
                                        gift=dict(id=gid, name="花", count=total, completed=completed,
                                                  groupId=group)))

    def test_combo_groups_survive_missing_out_of_order_and_duplicate_ends(self):
        a, b = str(2**60), str(2**60 + 1)
        self.assertEqual(self.gift("a1", 1, False, group=a)["count"], 1)
        self.assertEqual(self.gift("b1", 1, False, group=b)["count"], 1)
        self.assertIsNone(self.gift("b2", 1, True, group=b))
        self.assertIsNone(self.gift("b3", 1, True, group=b))
        result = self.gift("a3", 3, True, group=a)
        self.assertEqual(result["count"], 2)
        self.assertNotIn(a, json.dumps(result))
        self.assertIsNone(self.gift("a2", 2, False, group=a))
        self.assertIsNone(self.gift("a4", 3, True, group=a))
        self.assertEqual(self.gift("c1", 1, True, uid=2, group=a)["count"], 1)
        self.assertEqual(self.gift("d1", 1, True, group="0")["count"], 1)
        self.assertEqual(self.gift("d2", 1, True, group="0")["count"], 1)

    def test_combo_and_independent_gifts(self):
        self.assertEqual(self.gift("a", 1, False)["count"], 1)
        self.assertEqual(self.gift("b", 3, False)["count"], 2)
        self.assertIsNone(self.gift("c", 3, True))
        self.assertIsNone(self.gift("c", 3, True))
        self.assertEqual(self.gift("d", 1, True)["count"], 1)
        self.assertEqual(self.gift("e", 1, True)["count"], 1)

    def test_unit_price_from_push_then_exact_catalog_id_and_name(self):
        catalog = [
            dict(id=1, name="花", diamond=1, icon_url="https://p3.douyinpic.com/gift1.png"),
            dict(id=2, name="花", diamond=999, icon_url="https://p3.douyinpic.com/gift2.png"),
            dict(id=3, name="花", diamond=0),
            dict(id=4, name="别的礼物", diamond=3),
        ]
        with patch("mate_gifts.catalog_rows", return_value=catalog) as fetch:
            low = self.gift("a", 5, True, gid="1")
            high = self.gift("b", 1, True, gid="2")
            self.assertEqual((low["unit_price"], high["unit_price"]), (1, 999))
            self.assertEqual(low["gift_image"], catalog[0]["icon_url"])
            self.assertEqual(high["gift_id"], "2")
            for index, gid in enumerate(("3", "4", "5", None)):
                self.assertNotIn("unit_price", self.gift("c" + str(index), 1, True, gid=gid))
            fetch.assert_called_once()
        for price in (0, 8, 9, 30000):
            gift = dict(id="2", name="花", count=3, diamondCount=price)
            item = self.feed.decode(message(id=f"direct{price}", type="gift", gift=gift))
            self.assertEqual(item["unit_price"], price)
        for bad in (-1, 0.1, False, "1", None, 2**40):
            gift = dict(name="花", count=1, diamondCount=bad)
            item = self.feed.decode(message(id=f"invalid{bad}", type="gift", gift=gift))
            self.assertNotIn("unit_price", item)

    def test_fan_gifts_restore_names_icons_and_distinct_prices_by_id(self):
        catalog = [dict(id=gid, name="点亮粉丝团", diamond=price,
                        icon_url=f"https://p3.douyinpic.com/{gid}.png")
                   for gid, price in ((6937, 1), (6938, 9), (6939, 99))]
        with patch("mate_gifts.catalog_rows", return_value=catalog) as read:
            for row, fields in zip(catalog, (dict(name="礼物"), {}, dict(name="  "))):
                gid = str(row["id"])
                gift = dict(id=gid, count=1, groupId="7", completed=False, **fields)
                item = self.feed.decode(message(id=gid, type="gift", gift=gift))
                self.assertEqual((item["text"], item["gift_id"], item["count"]), ("点亮粉丝团", gid, 1))
                self.assertEqual((item["gift_image"], item["unit_price"]), (row["icon_url"], row["diamond"]))
                end = dict(gift, name="点亮粉丝团", completed=True)
                self.assertIsNone(self.feed.decode(message(id=gid + "end", type="gift", gift=end)))
            direct = dict(id=6937, name="礼物", count=1, diamondCount=0,
                          image="https://p3.douyinpic.com/push.png")
            item = self.feed.decode(message(id="direct", type="gift", gift=direct))
            self.assertEqual((item["text"], item["gift_image"], item["unit_price"]),
                             ("点亮粉丝团", direct["image"], 0))
            read.assert_called_once()

    def test_unknown_or_ambiguous_gift_never_inherits_fan_gift_metadata(self):
        row = dict(id=6937, name="点亮粉丝团", diamond=1, icon_url="https://p3.douyinpic.com/fan.png")
        catalog = [row, dict(row, id=222), dict(row, id=222, diamond=9)]
        with patch("mate_gifts.catalog_rows", return_value=catalog):
            for idx, (gid, name) in enumerate(((None, "点亮粉丝团"), (999, "礼物"), (999, "点亮粉丝团"),
                                               (6937, "粉丝团灯牌"), (222, "礼物"))):
                gift = dict(id=gid, name=name, count=1)
                item = self.feed.decode(message(id=f"gift{idx}", type="gift", gift=gift))
                self.assertEqual(item["text"], name)
                self.assertNotIn("gift_image", item)
                self.assertNotIn("unit_price", item)

    def test_combo_isolation_and_timeout(self):
        with patch("mate_dy_events.monotonic", return_value=100) as clock:
            self.assertEqual(self.gift("a", 2, False)["count"], 2)
            self.assertEqual(self.gift("b", 2, True, uid=2)["count"], 2)
            self.assertEqual(self.gift("c", 2, True, gid="8")["count"], 2)
            self.assertEqual(self.gift("d", 5, True)["count"], 3)
            self.assertEqual(self.gift("e", 1, False)["count"], 1)
            clock.return_value += 7
            self.assertEqual(self.gift("f", 3, True)["count"], 3)

    def test_no_combo_inference_without_viewer_or_flag(self):
        self.assertEqual(self.gift("a", 1, False, uid=None)["count"], 1)
        self.assertEqual(self.gift("b", 2, True, uid=None)["count"], 2)
        for mid in ("c", "d"):
            old = self.feed.decode(message(id=mid, type="gift", gift=dict(name="花", count=2)))
            self.assertEqual(old["count"], 2)

    def test_no_inferred_activity_or_invalid_likes(self):
        for count in (-1, True, "1", 0.5, 2**63):
            self.assertIsNone(self.feed.decode(message(type="like", like=dict(count=count))))
        self.assertIsNone(self.feed.decode(message(type="like", like=dict(total=500), user={})))
        self.assertIsNone(self.feed.decode(message(type="follow", user={})))
        self.assertIsNone(self.feed.decode(message(type="share")))
        self.assertEqual(self.feed.decode(message(content="为主播点赞"))["kind"], "comment")

    def test_no_inferred_gifts(self):
        for count in (None, 0, -1, "2", 1.5, True, 2**31, 10**400):
            self.assertIsNone(self.feed.decode(message(type="gift", gift=dict(name="花", count=count))))
        self.assertEqual(self.feed.decode(message(content="送出了 花 ×2"))["kind"], "comment")

    def test_bad_gift_count_does_not_consume_message_or_combo(self):
        with patch("mate_gifts.catalog_rows", return_value=[]):
            self.assertIsNone(self.gift("bad", 2**31, False, group="1"))
            self.assertEqual(self.gift("bad", 2, False, group="1")["count"], 2)
            self.assertEqual(self.gift("ok", 3, True, group="1")["count"], 1)
            self.assertEqual(self.gift("max", 2**31-1, True, group="2")["count"], 2**31-1)

    def test_bounded_history(self):
        for i in range(1, 4098):
            self.feed.decode(message(id=i))
        self.assertIsNone(self.feed.decode(message(id="4097")))
        self.assertIsNotNone(self.feed.decode(message(id="1")))

    def test_same_nickname_does_not_supply_or_override_id(self):
        gift = self.feed.decode(message(id="g", type="gift", gift=dict(name="花", count=1)))
        for uid in (0, None, "另一个ID", "anonymous"):
            chat = self.feed.decode(message(id=f"c-{uid}", user=dict(id=uid, nickname="听众")))
            self.assertEqual(chat["name"], gift["name"])
            self.assertNotEqual(chat["viewer"], gift["viewer"])
        chat = self.feed.decode(message(id="matched"))
        self.assertEqual(chat["viewer"], gift["viewer"])

    def test_stream_with_history_and_partial_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            old = json.dumps(message(id="old")).encode()
            fresh = json.dumps(message(id="new"), ensure_ascii=False).encode()
            path.write_bytes(old + b"\n" + old[:45])
            chunks = [old[45:] + b"\n{}\n" + fresh[:40], fresh[40:] + b"\n" + fresh + b"\n"]
            seen = []
            def append(_):
                if chunks:
                    with path.open("ab") as stream:
                        stream.write(chunks.pop(0))

            with patch("mate_web.time.sleep", side_effect=append) as tick:
                listen_file(seen.append, lambda *_: None, lambda: tick.call_count >= 4, "123", path)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0]["song"], "成都")
