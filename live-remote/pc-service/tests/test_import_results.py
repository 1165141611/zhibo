"""在未映射的 Tk 根上验证导入列表。无外部设备、网络或曲库操作。"""
import concurrent.futures
import threading
import tkinter as tk
import unittest
from unittest.mock import Mock, patch
from tkinter import ttk

import desktop_theme as ui
from import_results import ImportPage


class ImportResultsTest(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        self.addCleanup(root.destroy)
        ui.install(root)
        self.preview, self.confirm = Mock(), Mock()
        self.page = ImportPage(root, online=False, preview=self.preview, confirm=self.confirm,
                               background=Mock())
        self.table = self.page.results
        self.songs = [
            dict(mid="A", title="星空", artist="乐队", mtime=2),
            dict(mid="B", title="Star", artist="歌手", mtime=5),
            dict(mid="C", title="旧曲", artist="歌手", mtime=3, in_library=True),
        ]
        self.table.append(self.songs)

    def test_online_import_loads_on_first_tab_selection_and_only_once(self):
        import server
        root = self.page.master
        pending = concurrent.futures.Future()
        background = Mock(return_value=pending)
        new_window = tk.Toplevel

        def hidden(parent):
            window = new_window(parent)
            window.withdraw()
            return window

        with patch("tkinter.Toplevel", hidden), patch.multiple(
                server, _ui_root=root, _scan_root=None, _ui_post=lambda fn: fn(),
                _schedule_dialog_focus=Mock(), _tk_win_close_guard=Mock(),
                _window_background=background):
            server._open_scan_window()
            window = server._scan_root
            self.addCleanup(window.destroy)
            nb = next(c for c in window.winfo_children() if isinstance(c, ttk.Notebook))
            root.update()
            background.assert_not_called()
            nb.select(1)
            root.update()
            online = nb.nametowidget(nb.tabs()[1]).winfo_children()[0]
            self.assertTrue(online.busy)
            nb.select(0)
            root.update()
            nb.select(1)
            root.update()
            background.assert_called_once()
            module = Mock()
            module.logged_in.return_value = False
            pending.set_result(module)
            root.after(140, root.quit)
            root.mainloop()
            self.assertFalse(online.busy)
            module.logged_in.assert_called_once()

    def test_keep_edits_and_hidden_checks_across_sort_and_filter(self):
        t = self.table
        t._toggle("0")
        t._edit = ("0", "title")
        t._entry.insert(0, "夜空")
        t.apply_filter("歌手", sort=True)
        self.assertEqual(t._tree.get_children(), ("1", "2"))
        t._select_all(True)
        self.assertEqual(t._checked, {"0", "1"})
        self.assertIn("隐藏 1 首", t._count.cget("text"))
        t._submit()
        self.confirm.assert_called_once_with([(self.songs[1], "Star", "歌手"), (self.songs[0], "夜空", "乐队")])
        t._select_all(False)
        self.assertEqual(t._checked, {"0"})
        t.apply_filter("STAR")
        self.assertEqual(t._tree.get_children(), ("1",))
        t.clear()
        t.append(self.songs)
        self.assertEqual(t._tree.get_children(), ("1",))
        self.assertFalse(t._checked)

    def test_lock_imported_and_retry_failed_only(self):
        t = self.table
        t._select_all(True)
        t.imported({"B"})
        for key in ("1", "2"):
            t._listen(key)
            t._toggle(key)
            t._start_edit(key, "title")
        self.preview.assert_not_called()
        self.assertIsNone(t._edit)
        t._submit()
        self.confirm.assert_called_once_with([(self.songs[0], "星空", "乐队")])

    def test_keep_drafts_and_hidden_selections_separate_by_device(self):
        t = self.table
        t.clear()
        t.switch_source(("pc", None))
        t.append(self.songs)
        t._toggle("0")
        t._edit = ("0", "title")
        t._entry.insert(0, "电脑草稿")
        t.apply_filter("Star")
        t.switch_source(("phone", None))
        t._submit()
        self.confirm.assert_not_called()
        self.assertEqual(t.counts(), (0, 0))
        self.assertEqual(str(t._accept.cget("state")), "disabled")
        t.switch_source(("phone", "one"))
        t.append([dict(mid="B", title="Star", phone={"serial": "one"}, needs_convert=False)])
        t._toggle("0")
        t.switch_source(("phone", "two"))
        self.assertFalse(t._checked)
        self.assertFalse(t._tree.get_children())
        t.switch_source(("pc", None))
        self.assertEqual(t._tree.get_children(), ("1",))
        t._submit()
        self.confirm.assert_called_once_with([(self.songs[0], "电脑草稿", "乐队")])
        t.switch_source(("phone", "one"))
        self.assertEqual(t._checked, {"0"})
        self.assertTrue(t._rows["0"].song["needs_convert"])

    def test_same_mid_is_locked_in_cached_sources_and_pending_batches(self):
        t = self.table
        t._toggle("0")
        t.switch_source("phone")
        t.append([dict(mid="A", title="手机候选")])
        t._toggle("0")
        t.imported({"A", "B"})
        t.append([dict(mid="B", title="迟到的结果")])
        self.assertEqual(t.counts(), (2, 0))
        self.assertFalse(t._checked)
        t.switch_source(None)
        self.assertEqual(t.counts(), (3, 0))
        self.assertFalse(t._checked)
        t._select_all(True)
        t._submit()
        self.confirm.assert_not_called()

    def test_batch_uses_one_editor_and_preserves_selection_during_scan(self):
        t = self.table
        before = t._tree.winfo_children()
        t.set_busy(True, scanning=True)
        t._toggle("1")
        t.append([dict(mid=str(i), title=f"测试 {i}") for i in range(500)])
        self.assertEqual(t._tree.winfo_children(), before)
        t._submit()
        self.confirm.assert_not_called()
        t.set_busy(False)
        t._submit()
        self.confirm.assert_called_once_with([(self.songs[1], "Star", "歌手")])

    def test_destroy_cancels_background_poll_and_login_wait(self):
        pending = concurrent.futures.Future()
        self.page._background.return_value = pending
        done = Mock()
        self.page.run("登录中", lambda post, stopped: None, done)
        stop = self.page._stop
        job = self.page._job
        self.page.destroy()
        self.assertTrue(stop.is_set())
        self.assertNotIn(job, self.page.tk.call("after", "info"))
        done.assert_not_called()


class ImportTransferTest(unittest.TestCase):
    def test_transfer_is_exclusive_across_windows_and_released_on_error(self):
        import server
        lock = threading.Lock()
        worker = Mock(side_effect=[ValueError("模拟下载失败"), "ok"])
        guarded = server._exclusive_transfer(worker)
        with patch.object(server, "_import_io_lock", lock):
            with lock, self.assertRaisesRegex(RuntimeError, "稍后重试"):
                guarded(None, None)
            worker.assert_not_called()
            with self.assertRaises(ValueError):
                guarded(None, None)
            self.assertFalse(lock.locked())
            self.assertEqual(guarded(None, None), "ok")
            self.assertFalse(lock.locked())
