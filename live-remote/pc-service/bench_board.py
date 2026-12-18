"""单屏看板离线压测。使用隔离桌面的真实 Tk 画布、合成网页事件和内存图片。"""

import argparse
from collections import Counter
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
from queue import SimpleQueue
import tempfile
import threading
from time import perf_counter, process_time
import uuid

import psutil


def isolated_desktop():
    """只在本进程专用的 Windows 桌面上创建并映射测试窗口，失败就退出。"""
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    desk = user.CreateDesktopW("BoardBench" + uuid.uuid4().hex, None, None, 0, 0x1ff, None)
    if not desk or not user.SetThreadDesktop(desk):
        raise ctypes.WinError(ctypes.get_last_error())


BASE = "https://p3-webcast.douyinpic.com/static/"
GRADE, FANS, HEART, GIFT = [BASE + s + ".png" for s in ("grade", "fans", "emote", "gift")]
SONGS = [f"曲目{i:02d}" for i in range(60)]


def packet(i, gifts):
    """每十条第一条点歌。每组前两份礼物发累计连击，其余为独立高价礼物。"""
    group, slot = divmod(i, 10)
    index = slot - (10 - gifts)
    viewer = (group if slot == 0 or 0 <= index < 2 else i) % 2048 + 1
    if index == 2:
        viewer = (group + 1) % 2048 + 1  # 下组第一条评论由这位送礼观众发出。
    user = dict(id=str(viewer), nickname=f"听众{viewer}🎵", badges=[GRADE, FANS],
                payLevel=23, fansClub=dict(level=12), isAdmin=i % 23 == 0)
    event = dict(id=str(i + 1), user=user)
    if index < 0:
        text = "想听《" + SONGS[group % len(SONGS)] + "》" if not slot else f"今天唱得真好听 {i}"
        event.update(type="chat", content=text + "[比心]🎵", emotes=[dict(text="[比心]", image=HEART)])
    else:
        combo = index < 2
        event.update(type="gift", gift=dict(id="101" if combo else "102", image=GIFT,
                     name="测试花" if combo else "测试礼物", diamondCount=1 if combo else 99,
                     groupId=str(group+1) if combo else str(i+1),
                     count=index+1 if combo else 1, completed=index != 0 or gifts == 1))
    # 模拟不同 JSON 行解码出的独立字符串，避免队列中共用常量地址而低估内存。
    return json.loads(json.dumps(dict(event=event), ensure_ascii=False))


def summary(values):
    values = sorted(values)
    return {k: round(values[math.ceil(len(values)*p)-1]*1000, 2)
            for k, p in (("p50", .5), ("p95", .95), ("max", 1))}


def run(args):
    from desktop_dpi import enable_desktop_dpi_awareness
    enable_desktop_dpi_awareness()
    import tkinter as tk
    from PIL import Image
    from mate_art import ArtCache, asset_key
    from mate_dy_view import HostMessages
    from mate_feed import Feed, right_divider
    from mate_review import ReviewLog
    from mate_monitor import Monitor
    from mate_stage import StageControl
    from gift_fly import GiftFly
    from pending_songs import PendingSongs
    from song_vote import SongVote, VoteCommand, ballot

    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry("2560x1440+0+0")
    proc = psutil.Process()
    done, failed = threading.Event(), []
    draws, ticks, waits = [], [], Counter()
    total = args.burst or args.rate * args.seconds
    peak = 0
    drained = produced = None
    pending, to_draw = [], Counter()

    def fail(*exc):
        failed.append(exc[1])
        root.quit()

    root.report_callback_exception = fail

    class Board:
        closed = hide_online = False
        gift_display_threshold = 0
        painted = 0
        dy = True
        ready = {"comment", "gift"}
        online, error, song_vote = 1500, "", None
        width, h = 704, 1440
        preview_rect = (704, 0, 1856, 864)

        def __init__(self, events, art):
            self.root, self.events = root, events
            self.offset = dict.fromkeys(events, 0)
            self.panels = {k: tk.Canvas(root, highlightthickness=0) for k in events}
            self.panels["comment"].place(x=0, y=0, width=704, height=1440)
            split = right_divider(self.h)
            self.panels["gift"].place(x=1856, y=0, width=704, height=split)
            self.panels["request"].place(x=1856, y=split, width=704, height=self.h-split)
            self.panels["admin"].place(x=704, y=864, width=1152, height=576)
            self._later = root.after
            self.feed = Feed(self, art)

        def draw(self):
            start = perf_counter()
            Monitor.draw(self)
            root.update_idletasks()
            self.painted = stage.comments + stage.gifts
            end = perf_counter()
            draws.append(end - start)
            for at in pending:
                to_draw[int((end - at) * 1000)] += 1
            pending.clear()

        def close(self, event=None):
            self.closed = True
            self.feed.close()

    class Stage(StageControl):
        def _receive(self, item):
            if isinstance(item, dict) and "_queued" in item:
                at = item.pop("_queued")
                waits[int((perf_counter() - at) * 1000)] += 1
                pending.append(at)
            return super()._receive(item)

        def _drain(self):
            nonlocal drained, peak_private, sample_at
            start = perf_counter()
            if sample_at is not None and start >= sample_at:
                peak_private = max(peak_private, proc.memory_info().private)
                sample_at = start + .2
            super()._drain()
            ticks.append(perf_counter() - start)
            if done.is_set() and self._inbox.empty():
                drained = drained or perf_counter()
                if (not votes._dirty and not pending_songs._dirty and not pending
                        and board.painted == self.comments + self.gifts
                        and not (fly and (fly._pending or fly._waiting))):
                    root.quit()
                elif perf_counter() - drained > 3:
                    raise RuntimeError("排空后未刷新末帧")

    def no_download(*args):
        raise AssertionError("压测禁止网络下载")

    sample_at = None
    votes = SongVote(lambda *a: None, lambda *a: False)
    votes.catalog = ballot((str(i), name) for i, name in enumerate(SONGS))
    logs = Path(os.environ["LOCALAPPDATA"]) / "StageReview"
    fly_batches = Counter()

    def record_fly(command):
        if command == "gift_fly clear":
            return
        assert command.startswith("gift_fly ")
        batch = json.loads(command.removeprefix("gift_fly "))
        assert 0 < len(batch) <= 10
        assert all(set(item) == {"id", "count", "tier", "update", "name", "gift", "icon"}
                   for item in batch)
        fly_batches[len(batch)] += 1

    fly = GiftFly(record_fly, lambda *_: None)
    fly.set_enabled(args.fly)
    pending_songs = PendingSongs(lambda _: None)
    stage = Stage(root, lambda _: None, votes=votes, review_factory=lambda: ReviewLog(logs), fly=fly,
                  pending=pending_songs)
    stage._inbox = SimpleQueue()
    stage._stop = threading.Event()
    art = stage._art = ArtCache(root, None)
    art._request = no_download
    for url in (GRADE, FANS, HEART, GIFT):
        art._sources[asset_key(url)] = Image.new("RGBA", (40, 32), "#60d8cf")
    board = stage.board = Board(stage.history, art)

    def emit(row):
        nonlocal peak
        if row["kind"] == "gift":
            row["_fly_generation"] = fly.generation
        if not args.burst:
            row["_queued"] = perf_counter()
        stage._inbox.put(row)
        peak = max(peak, stage._inbox.qsize())

    host = HostMessages("123", emit, stage._inbox.put, update_images=True)
    host.accept(dict(status="connected"))
    stage._drain()
    stage._receive(VoteCommand("show", votes.remote["token"]))
    # 先预热字体和图片。更换匿名会话后再正式计数。
    for i in range(200):
        host.accept(packet(i, 4))
    while not stage._inbox.empty():
        stage._drain()
    # 收件队列清空不代表末帧已经画完。两种刷新策略都要在预热相同内容后才取内存基线。
    stage._drain()
    root.update()
    assert board.painted == 200 and all(board.feed.last[k][0] is v[0] for k, v in stage.history.items() if v)
    if not all(c.winfo_ismapped() for c in board.panels.values()):
        raise RuntimeError("测试画布未映射")
    for rows in stage.history.values():
        rows.clear()
    stage.comments = stage.gifts = 0
    stage.requests.clear()
    fly.connect(False)
    fly_batches.clear()
    warmup = set(logs.glob("*.log"))
    host = HostMessages("123", emit, stage._inbox.put, update_images=True)
    host.accept(dict(status="connected"))
    stage._drain()
    stage._receive(VoteCommand("show", votes.remote["token"]))
    stage._drain()
    peak = 0
    board.painted = 0
    draws.clear()
    ticks.clear()
    waits.clear()
    pending.clear()
    to_draw.clear()
    initial = proc.memory_info().private

    def produce():
        nonlocal produced
        try:
            for i in range(total):
                if not args.burst:
                    delay = start + i / args.rate - perf_counter()
                    if delay > 0 and stage._stop.wait(delay):
                        return
                host.accept(packet(i, args.gifts))
        except Exception as exc:
            failed.append(exc)
        finally:
            produced = perf_counter()
            done.set()

    if args.burst:
        produce()  # 瞬时积压只计排空时间，预填队列的生成与解码不计时。
    peak_private = queued = proc.memory_info().private
    stage._worker = threading.Thread(target=produce, daemon=True)
    cpu, start = process_time(), perf_counter()
    sample_at = start + .2
    if not args.burst:
        stage._worker.start()
    root.after(0, stage._poll)
    root.mainloop()
    elapsed = perf_counter() - start
    cpu = process_time() - cpu
    if failed:
        raise failed[0]
    final = proc.memory_info().private
    expected = total // 10 * args.gifts
    assert (stage.comments, stage.gifts) == (total - expected, expected)
    diamonds = sum(donor.total for donor in stage.requests._donors.values())
    assert diamonds == total // 10 * (min(args.gifts, 2) + 99 * max(0, args.gifts - 2))
    assert not stage._inbox.qsize()
    # 每 30720 组才重复同一观众和歌名的组合。
    counted = sum(-score[0] for score in votes._counts.values())
    assert counted == min(total // 10, 30720 * 3)
    assert not board.closed and board.song_vote == votes._snapshot()[1]
    rows = {k: len(v) for k, v in stage.history.items()}
    assert all(len(v) <= v.maxlen == 80 for v in stage.history.values())
    assert rows["comment"] == min(80, stage.comments)
    assert rows["gift"] == min(80, total // 10 * max(1, args.gifts - 1))
    if args.gifts >= 3:
        assert rows["request"] == min(80, total // 10 - 1)
        assert all(r["pay_level"] == 23 and r["club"]["level"] == 12 for r in stage.history["request"])
        if rows["request"]:
            assert stage.history["request"][0]["songs"] == [SONGS[1]]
        assert stage.history["request"].total == total // 10 - 1
        # 读取正常轮询发布的最后一版。强制发布会掩盖停止刷屏时红点丢掉末次更新的问题。
        ticket_list = json.loads(pending_songs.read(pending_songs.version))["items"]
        assert len(ticket_list) == total // 10 - 1
        assert all(x["number"] < y["number"] for x, y in zip(ticket_list, ticket_list[1:]))
        assert [r["number"] for r in stage.history["request"]] == [r["number"] for r in ticket_list[:80]]
        assert all(row["songs"] == [SONGS[i % len(SONGS)]] for i, row in enumerate(ticket_list, 1))
    admins = sum(i % 10 < 10 - args.gifts for i in range(0, total, 23))
    assert rows["admin"] == min(80, admins)
    assert stage.history["gift"][max(0, args.gifts - 2)]["count"] == min(args.gifts, 2)
    assert all(board.feed.last[k][0] is v[0] for k, v in stage.history.items() if v)
    items = sum(len(c.find_all()) for c in (*board.panels.values(), board.feed._vote_canvas))
    result = dict(n=total, rate=args.rate if not args.burst else "burst", gifts=stage.gifts,
                  comments=stage.comments, votes=counted, diamonds=diamonds, elapsed_s=round(elapsed, 3),
                  cpu_s=round(cpu, 3), draws=len(draws), draw_ms=summary(draws), tick_ms=summary(ticks),
                  peak_queue=peak, history=rows, canvas_items=items,
                  peak_delta_mib=round((max(initial, peak_private, final)-initial)/2**20, 2),
                  drain_s=round(drained-start, 3), final_delta_mib=round((final-initial)/2**20, 2))
    assert bool(fly_batches) == (args.fly and args.gifts >= 3)
    if args.fly:
        result.update(fly_batches=fly_batches.total(), fly_items=sum(n * k for n, k in fly_batches.items()))
    if args.burst:
        result["queued_mib"] = round((queued-initial)/2**20, 2)
    else:
        result["produce_s"] = round(produced-start, 3)
    for label, samples in (("wait", waits), ("batch_paint", to_draw)):
        if not samples:
            continue
        assert sum(samples.values()) == total
        acc = 0
        for ms, count in sorted(samples.items()):
            acc += count
            if acc >= total * .95:
                result[label + "_p95_ms"] = ms
                break
        result[label + "_max_ms"] = max(samples)
    stage.close()
    result["review_lines"] = sum(len(path.read_bytes().splitlines()) for path in set(logs.glob("*.log")) - warmup)
    assert result["review_lines"] == total // 10
    root.destroy()
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rate", type=int, default=500, help="每秒消息数，10 的倍数")
    parser.add_argument("--seconds", type=int, default=8)
    parser.add_argument("--burst", type=int, default=0, help="预填队列条数，指定时替代匀速输入")
    parser.add_argument("--gifts", type=int, default=4, choices=range(1, 10), help="每十条中的礼物数")
    parser.add_argument("--fly", action="store_true", help="启用送礼飘屏，校验本机消息批次，不启动播放器")
    args = parser.parse_args()
    if (args.rate < 10 or args.rate % 10 or args.seconds < 1 or args.burst % 10
            or not 0 <= args.burst <= 100000):
        parser.error("速率和突发条数须为 10 的倍数，持续至少 1 秒，单次突发最多 10 万条")
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    isolated_desktop()
    with tempfile.TemporaryDirectory(prefix="board-offline-") as tmp:
        os.environ["LOCALAPPDATA"] = os.environ["APPDATA"] = tmp
        run(args)
