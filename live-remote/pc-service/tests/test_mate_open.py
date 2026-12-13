import unittest

from mate_open import OpenFeed


def callback(*items):
    return {"type": "event", "eventName": "OPEN_LIVE_DATA", "params": {"payload": list(items)}}


COMMENT = dict(msg_id="10", msg_type=2, msg_type_str="live_comment",
               nickname="听众", sec_open_id="viewer-A", content="想听《成都》谢谢")
GIFT = dict(msg_id="11", msg_type=3, msg_type_str="live_gift",
            nickname="听众", sec_open_id="viewer-A", sec_gift_id="gift-A", gift_num=3)


class OpenFeedTest(unittest.TestCase):
    def test_mixed_callback_and_replay(self):
        feed = OpenFeed({"gift-A": "小心心"})
        batch = callback(GIFT, {"msg_type_str": "live_like", "msg_id": "9"}, COMMENT, GIFT)
        gift, comment = feed.decode(batch)
        self.assertRegex(gift["viewer"], r"^[0-9a-f]{16}$")
        shared = dict(name="听众", viewer=gift["viewer"], snapshot=False, source="open")
        self.assertEqual(gift, dict(shared, kind="gift", text="小心心", count=3, song=""))
        self.assertEqual(comment, dict(shared, kind="comment", text=COMMENT["content"],
                                       count=0, song="成都"))
        self.assertEqual(feed.decode(batch), [])

    def test_identity_is_local_to_one_feed(self):
        feed = OpenFeed()
        a, b, missing = feed.decode(callback(GIFT, dict(COMMENT, sec_open_id="viewer-B"),
                                            dict(COMMENT, msg_id="12", sec_open_id=None)))
        self.assertEqual(a["text"], "礼物")
        self.assertNotEqual(a["viewer"], b["viewer"])
        self.assertEqual(missing["viewer"], "")
        self.assertNotEqual(a["viewer"], OpenFeed().decode(callback(GIFT))[0]["viewer"])

    def test_malformed_items_do_not_consume_ids(self):
        feed = OpenFeed()
        self.assertEqual(feed.decode(dict(callback(GIFT), eventName="OPEN_WIN_CLOSE")), [])
        self.assertEqual(feed.decode(dict(callback(GIFT), params=None)), [])
        self.assertEqual(feed.decode(callback(None, {}, dict(GIFT, gift_num=False),
                                              dict(COMMENT, content=None))), [])
        self.assertEqual(len(feed.decode(callback(GIFT, COMMENT))), 2)

    def test_replay_window_is_bounded(self):
        feed = OpenFeed()
        for i in range(4097):
            feed.decode(callback(dict(COMMENT, msg_id=str(i))))
        events = feed.decode(callback(dict(COMMENT, msg_id="4096"), dict(COMMENT, msg_id="0")))
        self.assertEqual(len(events), 1)
