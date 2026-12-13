import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import smtc


class QQSessionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(smtc, "_HINT", "qqmusic"))
        self.enterContext(patch.dict(smtc._last, pos=None, at=0.0, playing=False))
        self.browser = Mock(source_app_user_model_id="browser.exe")
        self.manager = Mock()
        self.manager.get_current_session.return_value = self.browser
        self.manager.get_sessions.return_value = [self.browser]
        self.qq = Mock(source_app_user_model_id="Tencent.QQMusic.exe")
        self.qq.get_timeline_properties.return_value = SimpleNamespace(
            position=timedelta(seconds=30), end_time=timedelta(seconds=90))
        self.qq.get_playback_info.return_value.playback_status = 4
        self.qq.try_get_media_properties_async = AsyncMock(
            return_value=SimpleNamespace(title="歌名", artist="歌手"))

    async def test_missing_qq_never_controls_or_reads_current_app(self):
        for action in ("play", "pause", "next", "prev", "toggle"):
            self.assertFalse(await smtc.control(self.manager, action))
        self.assertEqual(await smtc.snapshot(self.manager), {
            "bgm_title": "", "bgm_artist": "", "bgm_pos": 0,
            "bgm_dur": 0, "bgm_playing": False,
        })
        self.manager.get_current_session.assert_not_called()
        self.assertEqual(self.browser.method_calls, [])

    async def test_qq_control_respects_actual_result(self):
        self.manager.get_sessions.return_value = [self.browser, self.qq]
        self.qq.try_play_async = AsyncMock(return_value=True)
        self.qq.try_pause_async = AsyncMock(return_value=False)
        self.assertTrue(await smtc.control(self.manager, "play"))
        self.assertFalse(await smtc.control(self.manager, "pause"))
        self.qq.try_play_async.assert_awaited_once()
        self.qq.try_pause_async.assert_awaited_once()
        self.assertEqual(self.browser.method_calls, [])

    async def test_closed_qq_clears_old_playback_before_reopening(self):
        self.manager.get_sessions.return_value = [self.browser, self.qq]
        playing = await smtc.snapshot(self.manager)
        self.assertTrue(playing["bgm_playing"])
        self.assertEqual(playing["bgm_title"], "歌名")
        self.manager.get_sessions.return_value = [self.browser]
        self.assertFalse((await smtc.snapshot(self.manager))["bgm_playing"])
        self.manager.get_sessions.return_value = [self.qq]
        self.qq.get_playback_info.return_value.playback_status = 2
        self.assertFalse((await smtc.snapshot(self.manager))["bgm_playing"])

    async def test_enumeration_error_does_not_fall_back_to_current_app(self):
        self.manager.get_sessions.side_effect = OSError("SMTC unavailable")
        self.assertFalse(await smtc.control(self.manager, "next"))
        self.assertIsNone(await smtc.snapshot(self.manager))
        self.manager.get_current_session.assert_not_called()

    async def test_blank_hint_cannot_match_any_app(self):
        smtc.set_hint("  ")
        self.manager.get_sessions.return_value = [self.qq, self.browser]
        self.qq.try_play_async = AsyncMock(return_value=True)
        self.assertFalse(await smtc.control(self.manager, "play"))
        self.qq.try_play_async.assert_not_called()
