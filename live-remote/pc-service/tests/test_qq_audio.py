"""仅使用模拟会话，禁止触及系统播放设备。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import qq_audio
import server


class QQAudioTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(server.STATE, bgm_vol=None, bgm_playing=True))
        self.enterContext(patch.multiple(server, _fading=False, _bgm_desired=None,
                                         _bgm_switch_again=False, _bgm_smtc_mute_until=0,
                                         _qq_route="A", _qq_vol_target=None, _qq_vol_running=False))
        self.enterContext(patch.object(server, "_broadcast"))
        self.enterContext(patch.object(server, "_smtc_send"))

    def test_selected_output_never_falls_back_or_opens_recording_devices(self):
        enumerator = self.enterContext(patch.object(qq_audio.AudioUtilities, "GetDeviceEnumerator"))
        enum = enumerator.return_value.EnumAudioEndpoints
        enum.return_value.GetCount.return_value = 3
        enum.return_value.Item.side_effect = lambda i: ("耳机", "A", "a")[i]
        with patch.object(qq_audio, "_name", side_effect=lambda d: d):
            self.assertEqual(qq_audio.selected_devices("耳机"), ["耳机"])
            enum.assert_called_with(0, 1)
            self.assertEqual(qq_audio.selected_devices("A"), [])
            self.assertEqual(qq_audio.selected_devices("离线"), [])
        with patch.object(qq_audio, "_name", side_effect=["耳机", OSError(), "音箱"]):
            self.assertEqual(qq_audio.selected_devices("耳机"), ["耳机"])

    def test_volume_route_checks_owner_and_survives_lost_session(self):
        controls = [Mock(), Mock(), Mock()]
        for index, ctl in enumerate(controls):
            ctl.QueryInterface.return_value.GetProcessId.return_value = index + 1
            ctl.GetState.return_value = 0 if index == 1 else 1
        manager = Mock()
        sessions = manager.GetSessionEnumerator.return_value
        sessions.GetCount.return_value = 4
        sessions.GetSession.side_effect = [OSError(), *controls]
        with patch.object(qq_audio, "selected_devices", return_value=[Mock()]), \
                patch.object(qq_audio, "cast", return_value=manager):
            volumes = qq_audio.session_volumes("", lambda pid: pid != 1)
        self.assertEqual(volumes, [controls[2].QueryInterface.return_value])

    def test_only_changed_mutes_restored_even_on_error(self):
        user_muted, audible = Mock(), Mock()
        user_muted.GetMute.return_value = True
        audible.GetMute.return_value = False
        with patch.object(server, "_qq_vols_cached", return_value=[user_muted, audible]), \
                patch.object(server, "_get_qq_volume_impl", return_value=100), \
                patch.object(server, "_set_qq_volume_impl", side_effect=RuntimeError), \
                self.assertRaises(RuntimeError):
            server._guard_bgm_command("play", 0)
        user_muted.SetMute.assert_not_called()
        self.assertEqual(audible.SetMute.call_args_list, [call(True, None), call(False, None)])

    def test_pid_reuse_is_checked_on_each_enumeration(self):
        def enumerate_twice(route, owner):
            return [owner(123), owner(123)]

        with patch.object(server, "_ensure_com"), patch.object(server, "_qq_running", return_value=True), \
                patch.object(server, "_is_qq_pid", side_effect=[True, False]) as check, \
                patch.object(qq_audio, "session_volumes", side_effect=enumerate_twice):
            self.assertEqual(server._resolve_qq_sessions(), [True, True])
            self.assertEqual(server._resolve_qq_sessions(), [False, False])
            self.assertEqual(check.call_count, 2)

    def test_exit_waits_for_temporary_mute_to_be_restored(self):
        muted, quitting, restored = threading.Event(), threading.Event(), threading.Event()
        volume = Mock()
        volume.GetMute.return_value = False
        volume.SetMute.side_effect = lambda flag, _: (muted if flag else restored).set()

        def read(resolve):
            self.assertTrue(quitting.wait(3))
            return 100

        with ThreadPoolExecutor(max_workers=1) as executor, \
                patch.multiple(server, _quitting=quitting, _pycaw_exec=executor, _fading=True), \
                patch.object(server, "_qq_vols_cached", return_value=[volume]), \
                patch.object(server, "_get_qq_volume_impl", side_effect=read), \
                patch.object(server, "_set_qq_volume_impl"):
            job = executor.submit(server._guard_bgm_command, "play", 0)
            self.assertTrue(muted.wait(3))
            server._finish_audio_before_exit()
            self.assertTrue(restored.is_set())
            job.result()
            server._guard_bgm_command("play", 0)
            self.assertEqual(volume.SetMute.call_args_list, [call(True, None), call(False, None)])

    def test_ping_ignores_faded_pause_but_reads_explicit_zero_while_playing(self):
        executor = Mock()
        executor.submit.side_effect = lambda work: work()
        with patch.multiple(server, _pycaw_exec=executor, _qq_vol_set_at=0), \
                patch.object(server, "current_settings", return_value=SimpleNamespace(qq="A")), \
                patch.object(server, "_threadsafe_broadcast"), \
                patch.object(server, "_get_qq_volume_impl", return_value=0) as read:
            server.STATE.update(bgm_vol=46, bgm_playing=False)
            server._handle_cmd({"cmd": "ping"})
            read.assert_not_called()
            self.assertEqual(server.STATE["bgm_vol"], 46)
            server.STATE["bgm_playing"] = True
            server._handle_cmd({"cmd": "ping"})
            self.assertEqual(server.STATE["bgm_vol"], 0)

    def test_zero_and_first_pause(self):
        with patch.object(server, "_get_qq_volume_impl", return_value=37), \
                patch.object(server, "_qq_vols_cached", return_value=[]), \
                patch.object(server, "_set_qq_volume_impl") as write, patch("server.time.sleep"):
            server._bgm_fade_impl(False)
            write.assert_called_with(0)
            self.assertEqual(server.STATE["bgm_vol"], 37)
            server._bgm_fade_impl(True)
            write.assert_called_with(37)
            server.STATE["bgm_vol"] = 0
            write.reset_mock()
            server._bgm_fade_impl(True)
            self.assertTrue(all(c == call(0) for c in write.call_args_list))

    def test_pause_restores_only_original_inactive_session_at_zero(self):
        paused, playing, changed, silent, expired, lost = sessions = [Mock() for _ in range(6)]
        for v in sessions:
            v.GetMasterVolume.side_effect = [0.37, 0.0]
            v.QueryInterface.return_value.GetState.return_value = 0
        paused.QueryInterface.return_value.GetState.side_effect = [1, 0]
        playing.QueryInterface.return_value.GetState.return_value = 1
        changed.GetMasterVolume.side_effect = [0.37, 0.52]
        silent.GetMasterVolume.side_effect = [0.0]
        expired.QueryInterface.return_value.GetState.return_value = 2
        lost.QueryInterface.side_effect = OSError()
        server.STATE["bgm_vol"] = 37
        with patch.object(server, "_qq_vols_cached", return_value=sessions), \
                patch.object(server, "_set_qq_volume_impl"), patch("server.time.sleep"):
            server._bgm_fade_impl(False)
        paused.SetMasterVolume.assert_called_once_with(0.37, None)
        for other in sessions[1:]:
            other.SetMasterVolume.assert_not_called()

    def test_queued_volume_follows_route_without_writing_old_target(self):
        def switch():
            server._qq_route = "B"
        with patch.object(server, "current_settings", return_value=SimpleNamespace(qq="B")), \
                patch.object(server, "_apply_qq_route", side_effect=switch), \
                patch.object(server, "_set_qq_volume_impl") as write:
            server._qq_vol_target = ("A", 55)
            server._qq_vol_pump()
            write.assert_not_called()
            server._qq_vol_target = ("B", 12)
            server._qq_vol_pump()
            write.assert_called_once_with(12)
            self.assertEqual(server._qq_route, "B")

    def test_pause_during_switch_and_latest_volume_win(self):
        async def run(fn):
            if not switch.called:
                await server._bgm_apply(False)
                server.STATE["bgm_vol"] = 11
            return fn()

        with patch.object(server, "_run_pycaw", run), \
                patch.object(server, "_bgm_switch_impl", return_value=42) as switch, \
                patch.object(server, "_bgm_fade_impl", return_value=42) as fade:
            asyncio.run(server._bgm_switch("next"))
            switch.assert_called_once_with("next")
            fade.assert_called_once_with(False)
            self.assertEqual(server.STATE["bgm_vol"], 11)
            self.assertFalse(server._fading)
