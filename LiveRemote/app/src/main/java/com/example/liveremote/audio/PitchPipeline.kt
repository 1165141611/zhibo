package com.example.liveremote.audio

import kotlin.math.pow

/** 源帧读取:把 [pos, pos+n) 的交错立体声帧写到 dst(从 dstOff 帧起),越界部分补零。 */
fun interface FrameSource {
    fun read(pos: Long, n: Int, dst: FloatArray, dstOff: Int)
}

/**
 * 变调管线(拉模型):源 → WSOLA 拉伸 1/factor → 线性重采样 ×factor → 输出,音高 ×factor、时长不变(近似)。
 * `semi == 0` 直通拷贝源(与 PC 一致)。
 *
 * 与 PC 的"每轮推 4096 源帧、最多取 4096 输出"不同:这里按需拉——输出不够就再喂恰好一跳(analysisHop 帧,
 * 首跳 2560)。逐跳计算与 PC 完全相同,但余量有界(PC 的 rbuf 会随 int(512*speed) 截断误差无限增长)。
 *
 * **位置时钟**(修掉 PC 端"歌词超前漂移"):每代(reset)内
 *   每输出帧消耗源帧 `srcPerOut = factor × H / 512`(精确;H = analysisHop),
 *   第 0 个输出帧对应源帧 `srcOffset0 = H − 512`(左补零 1024 − 平均对齐 512 → 速度 1 时输出滞后源 512 帧),
 *   `srcFrame(o) = base + srcOffset0 + o × srcPerOut`。残差只有 WSOLA 对齐偏移 d−512 ∈ [−512, 512] 帧(≤11.6 ms);
 *   它随调式有恒定偏向(慢放 d 偏 1024、快放偏 0)但**有界、不随时间累积**——PC 端的 base+out 则会累积到 0.5 s。
 */
class PitchPipeline(val channels: Int = 2) {
    val wsola = Wsola(channels)
    val resampler = Resampler(channels)

    var semi = 0; private set
    var factor = 1.0; private set
    /** 本代起点源帧。 */
    var base = 0L; private set
    /** 下一次要喂给 WSOLA 的源帧位置。 */
    var srcPos = 0L; private set
    /** 本代已产出的输出帧数。 */
    var written = 0L; private set

    val analysisHop: Int get() = wsola.analysisHop
    val srcPerOut: Double get() = if (semi == 0) 1.0 else factor * analysisHop / wsola.synthesisHop
    val srcOffset0: Int get() = if (semi == 0) 0 else analysisHop - wsola.synthesisHop

    private val inTmp = FloatArray(wsola.inLen * channels)
    private val stretchTmp = FloatArray(wsola.synthesisHop * channels)

    /** 从源帧 [startFrame] 以 [semitones] 重新开始(seek/切调/切轨/换歌)。 */
    fun reset(startFrame: Long, semitones: Int) {
        semi = semitones
        factor = 2.0.pow(semi / 12.0)
        base = startFrame
        srcPos = startFrame
        written = 0
        wsola.clear()
        wsola.setSpeed(1.0 / factor)
        resampler.clear()
        resampler.factor = factor
    }

    /** 输出帧序号 o 对应的源帧(浮点)。 */
    fun srcFrame(o: Long): Double = base + srcOffset0 + o * srcPerOut

    /** 渲染恰好 [frames] 帧交错输出到 [dst](从 [dstOff] 帧起)。 */
    fun render(src: FrameSource, dst: FloatArray, dstOff: Int, frames: Int) {
        if (semi == 0) {
            src.read(srcPos, frames, dst, dstOff)
            srcPos += frames
            written += frames
            return
        }
        var done = 0
        while (done < frames) {
            done += resampler.produce(dst, dstOff + done, frames - done)
            if (done < frames) {
                val need = wsola.inputNeeded
                src.read(srcPos, need, inTmp, 0)
                srcPos += need
                wsola.push(inTmp, 0, need)
                val k = wsola.processFrame(stretchTmp, 0)
                resampler.pushStretched(stretchTmp, 0, k)
            }
        }
        written += frames
    }
}
