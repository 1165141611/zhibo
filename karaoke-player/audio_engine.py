# -*- coding: utf-8 -*-
"""实时音频引擎:后台生产者线程做变调,喂环形队列;sounddevice 回调只取。
- 升降调:改 semitones 即秒切(延迟≈队列深度~0.2s)
- 变调核心:连续 WSOLA 拉伸后重采样
- semitones=0 时直通原始音频(最干净)
- 时钟:heard_frame = base + 已输出帧数 - 设备缓冲延迟(与所听内容对齐)
- 设备缓冲给足 ~120ms:回调是 Python 函数会被 GUI 抢 GIL 拖延,缓冲薄了会欠载吱吱声
"""
import threading
import queue
import time

import numpy as np
from audiotsm import wsola
from audiotsm.io.array import ArrayReader, ArrayWriter

from audio_output import LEGACY_OUTPUT, open_output

SR = 44100
FEED = 4096       # 每次喂给管线的 source 样本数


def _source_buffer(samples):
    """保留整轨 PCM16。历史调用者传入的归一化浮点数组仍按 float32 使用。"""
    data = np.asarray(samples)
    return np.ascontiguousarray(data, None if data.dtype == np.int16 else np.float32)


class AudioEngine:
    def __init__(self, buffer: np.ndarray, device=None, start_stream=True, output_name=""):
        self.source = _source_buffer(buffer)
        self.semitones = 0
        self.playing = False
        self.ended = False  # 仅在输出队列自然耗尽时置位，暂停或定位到尾部不算结束
        self.xruns = 0
        self._vol_pct = 100       # 音量档位 0..100(=手机媒体音量%);换歌不重置
        self._gain = 1.0          # 实际增益 = 感知曲线(_vol_pct);回调用它,float 赋值原子免锁

        self._lock = threading.Lock()
        self._feed = threading.Condition(self._lock)
        self._q = queue.Queue(maxsize=6)
        self._pending = np.zeros((0, 2), np.float32)   # 消费者未用完的余量(仅回调线程访问)
        self._pending_gen = 0
        self._base = 0            # 当前播放段起始 source 帧(时钟基准)
        self._seek_floor = 0      # 新定位前没有可补偿的缓冲，显示位置不能倒退
        self._out = 0             # 自 base 起已输出帧数
        self._prod_pos = 0        # 生产者下一个要提交的 source 帧
        self._gen = 0             # 代数,seek/换源时+1 使旧数据作废
        self._run = True

        self.stream = None
        self._route = None
        self._fixed_output = False
        self._last_callback = 0.0
        self._lat_frames = 0      # 设备缓冲延迟(帧),current_ms 用于显示时钟补偿
        if start_stream:
            self.prepare_output(output_name, device)

        self._producer = threading.Thread(target=self._produce, daemon=True)
        self._producer.start()

    def output_active(self):
        try:
            return bool(self.stream and self.stream.active and
                        time.monotonic() - self._last_callback < 2.0)
        except Exception:
            return False

    def prepare_output(self, output_name, device=None):
        """仅在换歌前由同一工作线程调用。固定输出可复用，默认输出每次按系统重选。"""
        route = (output_name, device)
        if self._fixed_output and self._route == route and self.output_active():
            return
        if self._route is not None:
            self._close_output()
            # PortAudio 的设备表在初始化时缓存。本子进程独占一个流，关闭后才可刷新。
            import sounddevice as sd
            if sd._initialized:
                sd._terminate()
            sd._initialize()

        # 即使打开失败也标记为已枚举，下次重试才能看见重新接入的设备。
        self._route = route
        # 实测约 180ms 缓冲抵御 GUI 首帧 GIL 抢占，时钟用 _lat_frames 补偿。
        self.stream, name = open_output(self._cb, output_name, device=device,
                                        samplerate=SR, blocksize=1024, latency=0.16)
        self._last_callback = time.monotonic()
        self._lat_frames = int(self.stream.latency * SR)
        self._fixed_output = (device is not None or bool(output_name) or
                              (output_name is None and name.casefold() == LEGACY_OUTPUT.casefold()))
        print("音频输出 →", name, "| 延迟 %.0fms" % (self.stream.latency * 1000), flush=True)

    # ---------------------------------------------------- 生产者(连续流式 WSOLA 管线)
    def _produce(self):
        tsm = wsola(channels=2, speed=1.0)
        rbuf = np.zeros((2, 0), np.float32)   # WSOLA 拉伸后、待重采样的余量
        rpos = 0.0                            # 重采样读位置(rbuf 内)
        local_gen = -1
        cur_speed = None
        while True:
            with self._lock:
                # 暂停、播完或队列已满时完全休眠。恢复播放、定位或回调取走块时唤醒。
                while self._run and (not self.playing or self._prod_pos >= len(self.source)
                                     or self._q.full()):
                    self._feed.wait()
                if not self._run:
                    return
                src = self.source
                pos = self._prod_pos
                semi = self.semitones
                gen = self._gen
            if gen != local_gen:              # seek/换源/切调:清空管线,从新位置重建
                tsm.clear()
                rbuf = np.zeros((2, 0), np.float32)
                rpos = 0.0
                local_gen = gen
                cur_speed = None
            factor = 2.0 ** (semi / 12.0)
            speed = 1.0 / factor
            if cur_speed != speed:
                tsm.set_speed(speed)
                cur_speed = speed
            end = min(pos + FEED, len(src))
            block = src[pos:end]
            pcm16 = block.dtype == np.int16
            if pcm16:
                block = np.multiply(block, 1.0 / 32768, dtype=np.float32)
            B = end - pos

            if semi == 0:
                commit = block if pcm16 else block.copy()
            else:
                # 连续喂入 WSOLA(维护状态),收集拉伸输出
                reader = ArrayReader(np.ascontiguousarray(block.T))
                writer = ArrayWriter(channels=2)
                finished = False
                while not (finished and reader.empty):
                    tsm.read_from(reader)
                    _, finished = tsm.write_to(writer)
                stretched = writer.data
                if stretched.shape[1]:
                    rbuf = np.concatenate([rbuf, stretched], axis=1)
                # 连续重采样(比率 factor)→ 最多产出 B 个样本。
                # 向量化线性插值(原来是逐样本 Python 循环,4096 样本要跑几千轮解释器,
                # 是变调时生产者的最大 CPU 头;向量化后余量大增,更抗别的进程挤压)。
                avail = rbuf.shape[1]
                n = 0
                if avail - 1 > rpos:
                    n = min(B, int(np.ceil((avail - 1 - rpos) / factor)))
                if n:
                    rp = rpos + factor * np.arange(n)   # 别叫 pos:会覆盖上面的源位置变量
                    idx = rp.astype(np.int64)
                    frac = (rp - idx).astype(np.float32)
                    commit = np.ascontiguousarray(
                        (rbuf[:, idx] * (1 - frac) + rbuf[:, idx + 1] * frac).T,
                        np.float32)
                    rpos += factor * n
                else:
                    commit = np.zeros((0, 2), np.float32)
                drop = int(rpos)
                if drop:
                    rbuf = rbuf[:, drop:]
                    rpos -= drop

            del src, block  # 待机期间不通过局部变量保留已卸载的整首 PCM。
            with self._lock:
                if gen == self._gen:
                    self._prod_pos = pos + B          # 已消费的 source
                    if len(commit):
                        try:
                            self._q.put((gen, commit), timeout=0.1)
                        except queue.Full:
                            pass

    # ---------------------------------------------------- 消费者(回调)
    def _cb(self, outdata, frames, time_info, status):
        self._last_callback = time.monotonic()
        if status:
            self.xruns += 1
        with self._lock:
            if not self.playing:
                outdata.fill(0)
                return
            gen = self._gen
            # 丢弃过期 pending
            if self._pending_gen != gen:
                self._pending = np.zeros((0, 2), np.float32)
                self._pending_gen = gen
            buf = self._pending
            # 跨变调块时直接写到设备缓冲，避免拼接余量及为增益分配临时数组。
            gain = self._gain
            take = 0
            while take < frames:
                if not len(buf):
                    try:
                        g, chunk = self._q.get_nowait()
                    except queue.Empty:
                        break
                    self._feed.notify()
                    if g != gen:
                        continue
                    buf = chunk
                n = min(frames - take, len(buf))
                dest = outdata[take:take + n]
                if gain == 1.0:
                    dest[:] = buf[:n]
                else:
                    np.multiply(buf[:n], gain, out=dest)
                take += n
                buf = buf[n:]
            if take < frames:
                outdata[take:] = 0
            self._pending = buf
            self._out += take
            # 结束判断
            if take == 0 and self._prod_pos >= len(self.source) and self._q.empty():
                self.ended = True
                self.playing = False

    # ---------------------------------------------------- 控制接口
    def set_semitones(self, n):
        with self._lock:
            if int(n) == self.semitones:
                return
            self.semitones = int(n)
            # 在当前所听位置刷新队列+重启管线,让新调快速生效
            self._reset_to(min(self._base + self._out, len(self.source)))

    def toggle(self):
        with self._lock:
            if self.ended or self._base + self._out >= len(self.source):
                self._reset_to(0)
            self.playing = not self.playing
            self._feed.notify()

    def set_playing(self, playing):
        """绝对设置播放/暂停(供 IPC play/pause)。"""
        with self._lock:
            if playing and (self.ended or self._base + self._out >= len(self.source)):
                self._reset_to(0)
            self.playing = bool(playing)
            self._feed.notify()

    def is_playing(self):
        return self.playing

    @staticmethod
    def _gain_for(pct):
        """档位%→增益:**感知(平方)曲线**。人耳近对数,线性映射时低档位仍显大(最小档~7%
        线性=-23dB还听得清);平方让低端更快衰减、控制更细(~7%→0.5%≈-46dB,50%→25%,
        100%→原样)。0=静音。"""
        p = max(0, min(100, int(pct))) / 100.0
        return p * p

    def set_volume(self, pct):
        """设输出音量档位(0-100)。经感知曲线得增益;float 赋值原子,无需锁;回调下一块即生效。"""
        self._vol_pct = max(0, min(100, int(pct)))
        self._gain = self._gain_for(self._vol_pct)

    @property
    def volume_pct(self):
        return self._vol_pct     # 报回档位(0-100),非增益——STATE/手机同步用的是档位

    def seek_ms(self, delta_ms):
        with self._lock:
            cur = self._heard_frame()
            tgt = int(np.clip(cur + delta_ms * SR / 1000, 0, len(self.source)))
            self._reset_to(tgt, seek=True)

    def seek_to_ms(self, ms):
        """绝对定位(供 IPC seek)。"""
        with self._lock:
            tgt = int(np.clip(ms * SR / 1000, 0, len(self.source)))
            self._reset_to(tgt, seek=True)

    def load(self, source):
        """载入新歌:换源、归位到 0、清调、暂停。"""
        with self._lock:
            self.source = _source_buffer(source)
            self.semitones = 0
            self.playing = False
            self._reset_to(0)

    def duration_ms(self):
        return len(self.source) / SR * 1000

    def swap_buffer(self, new_buf):
        with self._lock:
            cur = self._base + self._out
            self.source = _source_buffer(new_buf)
            self._reset_to(min(cur, len(self.source)))

    def _reset_to(self, frame, *, seek=False):
        """锁内调用:跳到 source 帧,清队列/pending,时钟归位。"""
        self._gen += 1
        self.ended = False
        self._base = frame
        # 切调和切原唱只刷新管线，保留最近的定位下限。换歌、重播归零。
        self._seek_floor = frame if seek else min(self._seek_floor, frame)
        self._out = 0
        self._prod_pos = frame
        self._pending = np.zeros((0, 2), np.float32)
        self._pending_gen = self._gen
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        self._feed.notify()

    def _heard_frame(self):
        """锁内调用。相对定位和界面时钟都从实际听到的位置计算。"""
        return max(self._seek_floor, self._base + self._out - self._lat_frames)

    def current_ms(self):
        """所听位置(ms):已提交给声卡的帧数减去设备缓冲延迟,与耳朵对齐
        (缓冲加大到 ~120ms 后不补偿的话,歌词高亮会明显提前于人声)。"""
        with self._lock:
            return self._heard_frame() / SR * 1000

    def _close_output(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.abort()
            finally:
                stream.close()

    def close(self):
        with self._lock:
            self._run = False
            self._feed.notify()
        self._close_output()
