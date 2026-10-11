package com.example.liveremote.audio

import kotlin.math.ceil

/**
 * 连续线性插值重采样(比率 [factor]),逐行移植 PC `audio_engine.py` 生产者里的向量化插值:
 * 守卫 `avail-1 > rpos`、`n = min(max, ceil((avail-1-rpos)/factor))`、`rp = rpos + factor*i` 网格、
 * `drop = int(rpos)`。`rpos` 每输出一帧恰好前进 factor,因此"已输出 o 帧 ⇔ 已消耗 o×factor 个拉伸帧",
 * 本地引擎的位置时钟靠这条精确关系。
 *
 * 内部 FIFO 存 WSOLA 拉伸后的交错样本;拉模型下余量永远 ≤ 一跳(512)+ 插值所需 1 帧,容量 2048 足够。
 */
class Resampler(val channels: Int = 2, capacityFrames: Int = 2048) {
    var factor: Double = 1.0
    private val buf = FloatArray(capacityFrames * channels)
    private var avail = 0        // 帧
    private var rpos = 0.0       // 小数读游标(帧)

    fun clear() { avail = 0; rpos = 0.0 }

    /** 追加拉伸后的交错帧。 */
    fun pushStretched(src: FloatArray, off: Int, frames: Int) {
        if (frames <= 0) return
        require((avail + frames) * channels <= buf.size) { "resampler overflow" }
        System.arraycopy(src, off * channels, buf, avail * channels, frames * channels)
        avail += frames
    }

    /** 尽量产出 ≤ maxFrames 帧到 dst(从 dstOff 帧起),返回实际帧数;返回 0 表示需要再喂一跳。 */
    fun produce(dst: FloatArray, dstOff: Int, maxFrames: Int): Int {
        var n = 0
        if (avail - 1 > rpos) n = minOf(maxFrames, ceil((avail - 1 - rpos) / factor).toInt())
        if (n <= 0) return 0
        val ch = channels
        val f = factor
        for (i in 0 until n) {
            val rp = rpos + f * i
            val idx = rp.toInt()
            val frac = (rp - idx).toFloat()
            val a = idx * ch
            val o = (dstOff + i) * ch
            for (c in 0 until ch) {
                dst[o + c] = buf[a + c] * (1f - frac) + buf[a + ch + c] * frac
            }
        }
        rpos += f * n
        val drop = rpos.toInt()
        if (drop > 0) {
            System.arraycopy(buf, drop * ch, buf, 0, (avail - drop) * ch)
            avail -= drop
            rpos -= drop
        }
        return n
    }
}
