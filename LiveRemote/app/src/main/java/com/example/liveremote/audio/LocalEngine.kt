package com.example.liveremote.audio

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTimestamp
import android.media.AudioTrack
import android.os.Process
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.io.File
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import kotlin.math.ceil

/**
 * 手机本地 K歌 音频引擎 —— 行为镜像 PC `karaoke-player/audio_engine.py`:
 * 载歌=暂停在 0、调归 0、伴奏;播/停;绝对 seek;切调=当前输出位置硬切重建(无交叉淡化);
 * 原唱/伴奏=同帧索引瞬切(夹到新轨长度);播完 → playing=false + [onEnded] 一次。
 *
 * 结构:一条生产者线程独占 [AudioTrack](MODE_STREAM、float、阻塞 write 自然限速,替代 PC 的 6×4096 队列);
 * 控制线程只在锁内改 `gen/base/semi/vocal/playing` 并唤醒生产者,生产者看到 gen 变化就 `pause+flush` 重建管线。
 *
 * 位置时钟(见 [PitchPipeline] 注释):`srcFrame(o) = base + srcOffset0 + o·srcPerOut`,o = 本代已被混音器
 * 消费的输出帧(playbackHeadPosition − headBase)− 输出延迟。延迟默认 50 ms,播放中用 getTimestamp 每秒校正。
 *
 * **音频焦点:本引擎不申请、不响应。** App 在开唱时主动抢 TRANSIENT 焦点让 QQ音乐 暂停,并故意忽略
 * 焦点丢失——伴奏绝不因别的 App 抢焦点而停。别"顺手修复"成响应焦点。
 */
class LocalEngine {

    private class ClockState(
        val gen: Long, val base: Long, val srcOffset0: Int, val srcPerOut: Double,
        @Volatile var headBase: Long, val activeFrames: Long,
    )

    private val lock = ReentrantLock()
    private val cond = lock.newCondition()

    // —— 锁内状态 ——
    private var acc: PcmTrack? = null
    private var voc: PcmTrack? = null
    private var useVocal = false
    private var semi = 0
    private var base = 0L
    private var gen = 0L
    private var playFlag = false
    private var running = true

    private val _playing = MutableStateFlow(false)
    val playing: StateFlow<Boolean> = _playing.asStateFlow()

    /** 播完回调(生产者线程调用,每首/每次播到尾只一次;调用方自行切主线程)。 */
    @Volatile var onEnded: (() -> Unit)? = null

    @Volatile private var clock = ClockState(-1, 0, 0, 1.0, 0, 0)
    @Volatile private var ackGen = -1L
    @Volatile private var written = 0L
    @Volatile private var latencyFrames = DEFAULT_LATENCY_MS * SR / 1000
    @Volatile private var track: AudioTrack? = null
    @Volatile private var gain = 1f
    @Volatile private var endedFlag = false     // 播完:位置钉在歌尾,直到下次 resetTo/load
    @Volatile var lastHopMs = 0.0; private set

    val loaded: Boolean get() = acc != null
    val durationMs: Int get() = acc?.durationMs ?: 0
    val key: Int get() = semi
    val vocal: Boolean get() = useVocal

    private val thread = Thread(::produceLoop, "LocalEngine-producer").apply { isDaemon = true; start() }

    // ───────────────────────── 控制 API ─────────────────────────

    /** 载歌:两轨都 mmap;暂停在 0、调归 0、伴奏。可在任意线程调(map 很快,不读内容)。 */
    fun load(accFile: File, vocalFile: File) {
        val a = PcmTrack.map(accFile)
        val v = try { PcmTrack.map(vocalFile) } catch (e: Exception) { Log.w(TAG, "vocal map failed: $e"); a }
        lock.withLock {
            acc = a; voc = v
            useVocal = false; semi = 0; playFlag = false
            _playing.value = false
            resetToLocked(0)
        }
    }

    fun play() = lock.withLock {
        if (acc == null) return
        if (currentSrcFrameLocked() >= activeFramesLocked()) resetToLocked(0)   // 播完再播 → 从头
        playFlag = true; _playing.value = true
        cond.signalAll()
    }

    fun pause() = lock.withLock {
        playFlag = false; _playing.value = false
        cond.signalAll()
    }

    fun togglePlay() { if (_playing.value) pause() else play() }

    fun seekTo(ms: Int) = lock.withLock {
        if (acc == null) return
        val f = (ms.toLong() * SR / 1000).coerceIn(0L, activeFramesLocked())
        resetToLocked(f)
    }

    fun seekDelta(deltaMs: Int) = seekTo(positionMs() + deltaMs)

    /** 绝对半音 [-12,12];当前**输出位置**硬切(同 PC `_reset_to(base+out)`)。 */
    fun setKey(semitones: Int) = lock.withLock {
        val s = semitones.coerceIn(-12, 12)
        if (s == semi) return
        val cur = currentSrcFrameLocked()
        semi = s
        resetToLocked(cur)
    }

    /** 原唱(true)/伴奏(false),同帧索引瞬切,夹到新轨长度。 */
    fun setVocal(on: Boolean) = lock.withLock {
        if (on == useVocal || acc == null) return
        val cur = currentSrcFrameLocked()
        useVocal = on
        resetToLocked(minOf(cur, activeFramesLocked()))
    }

    /** 0..1 线性增益(手机模式用系统音量,通常保持 1.0)。 */
    fun setGain(g: Float) {
        gain = g.coerceIn(0f, 1f)
        track?.setVolume(gain)
    }

    fun setLatencyMs(ms: Int) { latencyFrames = ms.coerceIn(0, 400) * SR / 1000 }
    val latencyMs: Int get() = latencyFrames * 1000 / SR

    /** 当前听感位置(ms)。代号未被生产者确认时返回 base(seek 立即跳)。 */
    fun positionMs(): Int {
        if (endedFlag) return durationMs
        val c = clock
        if (ackGen != c.gen || c.gen != gen) {
            return (base * 1000 / SR).toInt()
        }
        val heard = (headSinceReset(c) - latencyFrames).coerceIn(0L, written)
        val f = (c.base + c.srcOffset0 + heard * c.srcPerOut).coerceIn(0.0, c.activeFrames.toDouble())
        return (f * 1000 / SR).toInt()
    }

    fun release() {
        lock.withLock { running = false; playFlag = false; cond.signalAll() }
        thread.join(1000)
        track?.release(); track = null
    }

    // ───────────────────────── 内部 ─────────────────────────

    private fun activeFramesLocked(): Long = (if (useVocal) voc else acc)?.frames ?: 0L

    /** 未补偿延迟的当前源帧(切调/切轨的重启点;HAL 里那 ~50 ms 先播完,新流紧接其后)。 */
    private fun currentSrcFrameLocked(): Long {
        if (endedFlag) return activeFramesLocked()
        val c = clock
        if (ackGen != c.gen || c.gen != gen) return base
        val o = headSinceReset(c).coerceIn(0L, written)
        return (c.base + c.srcOffset0 + o * c.srcPerOut).toLong().coerceIn(0L, c.activeFrames)
    }

    private fun resetToLocked(frame: Long) {
        endedFlag = false
        base = frame
        gen++
        cond.signalAll()
    }

    private fun headRaw(): Long = (track?.playbackHeadPosition?.toLong() ?: 0L) and 0xFFFFFFFFL

    /** 本代内混音器已消费的输出帧。flush() 会把 head 归零(可能略晚于我们读 headBase),head<headBase 即自愈。 */
    private fun headSinceReset(c: ClockState): Long {
        val h = headRaw()
        if (h < c.headBase) c.headBase = 0
        return h - c.headBase
    }

    private fun newTrack(): AudioTrack {
        val minBuf = AudioTrack.getMinBufferSize(SR, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_FLOAT)
        val bufBytes = maxOf(4 * minBuf, MIN_BUF_FRAMES * 8)
        val t = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build(),
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
                    .setSampleRate(SR)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                    .build(),
            )
            .setBufferSizeInBytes(bufBytes)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_NONE)
            .build()
        t.setVolume(gain)
        Log.i(TAG, "AudioTrack buffer ${bufBytes / 8} frames (min ${minBuf / 8})")
        return t
    }

    private fun produceLoop() {
        Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO)
        val pipeline = PitchPipeline(2)
        val outBuf = FloatArray(SLICE * 2)
        val ts = AudioTimestamp()
        var t: AudioTrack? = null
        var localGen = -1L
        var trackPlaying = false
        var outTotal = 0L
        var endedGen = -1L
        var lastTsCheck = 0L
        var src: FrameSource? = null
        var drainStartNs = 0L          // 全部写出后开始等混音器排空的时刻;0=未在排空

        while (true) {
            // —— 快照 ——
            var g = 0L; var b = 0L; var s = 0; var pf = false; var active = 0L
            var cur: PcmTrack? = null
            lock.withLock {
                if (!running) return
                g = gen; b = base; s = semi; pf = playFlag
                cur = if (useVocal) voc else acc
                active = cur?.frames ?: 0L
                if (cur == null) { cond.await(200, TimeUnit.MILLISECONDS); return@withLock }
            }
            if (cur == null) continue

            if (t == null) { t = newTrack(); track = t }

            if (g != localGen) {
                if (trackPlaying) { t.pause(); trackPlaying = false } else t.pause()
                t.flush()
                val headBase = headRaw()
                pipeline.reset(b, s)
                src = cur
                outTotal = if (s == 0) maxOf(0L, active - b)
                else maxOf(0L, ceil((active - b - pipeline.srcOffset0) / pipeline.srcPerOut).toLong())
                written = 0
                clock = ClockState(g, b, pipeline.srcOffset0, pipeline.srcPerOut, headBase, active)
                ackGen = g
                localGen = g
                lastTsCheck = 0
                drainStartNs = 0
                Log.i(TAG, "gen=$g base=$b semi=$s vocal=${useVocal} active=$active outTotal=$outTotal headBase=$headBase")
            }

            if (!pf) {
                if (trackPlaying) { t.pause(); trackPlaying = false }
                lock.withLock { if (gen == localGen && !playFlag && running) cond.await(50, TimeUnit.MILLISECONDS) }
                continue
            }

            if (written >= outTotal) {
                // 已全部写出:等混音器消费完再宣告结束。尾巴只剩几帧时 head 可能永远追不上 written
                // (混音器不消费不足一个周期的数据),故按"剩余帧时长 + 600ms"兜底超时(2026-10-11 真机踩坑:
                // 歌尾瞬间切轨 → 新代 outTotal 只有几帧 → 死等,playing 卡 true 不触发 ended)。
                if (drainStartNs == 0L) drainStartNs = System.nanoTime()
                val heardFrames = headSinceReset(clock)
                val waitedMs = (System.nanoTime() - drainStartNs) / 1_000_000
                val budgetMs = (written - heardFrames).coerceAtLeast(0) * 1000 / SR + 600
                if (heardFrames >= written || outTotal == 0L || waitedMs > budgetMs) {
                    if (trackPlaying) { t.pause(); trackPlaying = false }
                    t.flush()
                    var fire = false
                    lock.withLock {
                        if (gen == localGen && endedGen != localGen) {
                            playFlag = false; _playing.value = false
                            endedGen = localGen
                            endedFlag = true
                            fire = true
                        }
                    }
                    if (fire) { Log.i(TAG, "ended gen=$localGen written=$written heard=$heardFrames waited=${waitedMs}ms"); onEnded?.invoke() }
                } else {
                    try { Thread.sleep(20) } catch (_: InterruptedException) {}
                }
                continue
            }

            if (!trackPlaying) { t.play(); trackPlaying = true }

            val n = minOf(SLICE.toLong(), outTotal - written).toInt()
            val t0 = System.nanoTime()
            pipeline.render(src!!, outBuf, 0, n)
            lastHopMs = (System.nanoTime() - t0) / 1e6
            val r = t.write(outBuf, 0, n * 2, AudioTrack.WRITE_BLOCKING)
            if (r < 0) {
                Log.w(TAG, "write error $r → recreate track")
                try { t.release() } catch (_: Exception) {}
                t = null; track = null; trackPlaying = false
                lock.withLock { resetToLocked(currentSrcFrameLocked()) }
                continue
            }
            written += n

            // 每秒用时间戳校正输出延迟(head − 已呈现帧)
            val now = System.nanoTime()
            if (now - lastTsCheck > 1_000_000_000L) {
                lastTsCheck = now
                if (t.getTimestamp(ts)) {
                    val presented = ts.framePosition + (now - ts.nanoTime) * SR / 1e9
                    val lat = headRaw() - presented
                    if (lat >= 0 && lat <= 400 * SR / 1000) {
                        latencyFrames = (latencyFrames * 0.7 + lat * 0.3).toInt()
                    }
                }
            }
        }
    }

    companion object {
        private const val TAG = "LocalEngine"
        const val SR = PcmTrack.SAMPLE_RATE
        const val SLICE = 1024                     // 每次写 1024 帧 ≈ 23 ms,控制延迟上限
        const val MIN_BUF_FRAMES = 13230           // 300 ms
        const val DEFAULT_LATENCY_MS = 130       // vivo V2408A 实测 getTimestamp 延迟 130–147 ms(2026-10-11),播放中每秒 EMA 校正
    }
}
