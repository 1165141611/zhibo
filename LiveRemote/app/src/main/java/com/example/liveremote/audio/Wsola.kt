package com.example.liveremote.audio

import kotlin.math.PI
import kotlin.math.cos

/**
 * 流式 WSOLA 时间拉伸 —— 逐跳等价移植 Python `audiotsm.wsola`(PC 播放器 `audio_engine.py` 所用):
 * `frame_length=1024, synthesis_hop=512, tolerance=512`,周期 Hann 合成窗、无分析窗,
 * `analysis_hop = int(512 * speed)`(保留 Python 截断语义,保证与 PC 端音色/长度完全一致)。
 *
 * 状态跨块保持(整首歌一个实例连续喂),这是 PC 端踩坑后定下的决策:分块独立处理会跑调/机械声。
 * `clear()` = audiotsm `clear()`:清空 + **左补 1024 个零**(delta_before + 半帧),并跳过输出的前半帧。
 *
 * 用法(拉模型):`while (inputNeeded > 0) push(...)`;输入满后 `processFrame()` 产出 0 或 512 帧。
 * audiotsm 的 CBuffer/NormalizeBuffer 环形缓冲在这里换成线性数组 + arraycopy 平移,
 * 每跳只在"输入窗填满"时处理一次、输出恰 512 帧,与原实现逐跳同值(浮点舍入除外)。
 * 纯 Kotlin、无 Android 依赖,可在 JVM 单测里对照 audiotsm 生成的向量。
 */
class Wsola(
    val channels: Int = 2,
    val frameLength: Int = 1024,
    val synthesisHop: Int = 512,
    val tolerance: Int = 512,
) {
    private val deltaBefore = tolerance
    private val deltaAfter = tolerance + synthesisHop
    /** 分析窗总长(含前后余量)= 2560。 */
    val inLen = frameLength + deltaBefore + deltaAfter
    private val searchLen = inLen - synthesisHop          // np.correlate 的 a 段长度 = 2048
    private val nLags = searchLen - frameLength + 1        // delta ∈ [0, 1024]

    var analysisHop: Int = synthesisHop
        private set

    /** 上一跳每声道选中的 delta(单测对照 audiotsm 的 argmax 用)。 */
    val lastDeltas = IntArray(channels)

    private val window = FloatArray(frameLength) { 0.5f * (1f - cos(2.0 * PI * it / frameLength).toFloat()) }
    private val windowD = DoubleArray(frameLength) { 0.5 * (1.0 - cos(2.0 * PI * it / frameLength)) }
    private val inBuf = Array(channels) { FloatArray(inLen) }     // 平面(每声道一条)
    private var inFill = 0
    private val natProg = Array(channels) { DoubleArray(frameLength) }
    private val outAcc = Array(channels) { FloatArray(frameLength) }
    private val normAcc = DoubleArray(frameLength)
    private var first = true
    private var skipOutput = 0

    init { clear() }

    /** 设定速度(speed = 1/factor);`analysis_hop = int(512*speed)`。 */
    fun setSpeed(speed: Double) {
        val h = (synthesisHop * speed).toInt()
        require(h in 1..frameLength) { "analysisHop $h out of range" }
        analysisHop = h
    }

    /** 清空并左补半帧零(audiotsm.clear 语义);换歌/seek/切调后必须调用。 */
    fun clear() {
        for (k in 0 until channels) {
            inBuf[k].fill(0f); outAcc[k].fill(0f); natProg[k].fill(0.0)
        }
        normAcc.fill(0.0)
        inFill = deltaBefore + frameLength / 2       // 1024 个零
        skipOutput = frameLength / 2                  // 512
        first = true
    }

    /** 还需多少帧输入才能处理下一跳。 */
    val inputNeeded: Int get() = inLen - inFill

    /** 喂交错立体声源帧(最多取 [inputNeeded] 帧),返回实际取走帧数。 */
    fun push(src: FloatArray, srcOff: Int, frames: Int): Int {
        val n = minOf(frames, inputNeeded)
        if (n <= 0) return 0
        val base = srcOff * channels
        for (k in 0 until channels) {
            val dst = inBuf[k]
            var j = base + k
            var i = inFill
            val end = inFill + n
            while (i < end) { dst[i] = src[j]; j += channels; i++ }
        }
        inFill += n
        return n
    }

    /**
     * 处理一跳(要求 inputNeeded == 0)。写入交错输出到 [dst] 从 [dstOff] 帧起,返回写入帧数(0 或 synthesisHop)。
     * 对应 audiotsm `_process_frame` + `convert_frame` + 跳过前半帧。
     */
    fun processFrame(dst: FloatArray, dstOff: Int): Int {
        check(inputNeeded == 0) { "input window not full" }
        val l = frameLength
        for (k in 0 until channels) {
            val a = inBuf[k]
            val v = natProg[k]
            val d = if (first) 0 else bestDelta(a, v)
            lastDeltas[k] = d
            // 合成帧 = a[d, d+L) × 窗,叠加到输出累加器
            val acc = outAcc[k]
            for (i in 0 until l) acc[i] += a[d + i] * window[i]
            // 自然推进 = a[d+S, d+S+L)(不加窗),下一跳做相关的参照
            val off = d + synthesisHop
            for (i in 0 until l) v[i] = a[off + i].toDouble()
        }
        first = false
        for (i in 0 until l) normAcc[i] += windowD[i]
        // 归一化即将输出的前 S 帧
        val s = synthesisHop
        for (i in 0 until s) {
            var n = normAcc[i]
            if (n < EPSILON) n = 1.0
            val inv = (1.0 / n).toFloat()
            for (k in 0 until channels) outAcc[k][i] *= inv
        }
        var written = 0
        if (skipOutput > 0) {
            skipOutput -= s
        } else {
            val base = dstOff * channels
            for (k in 0 until channels) {
                val acc = outAcc[k]
                var j = base + k
                for (i in 0 until s) { dst[j] = acc[i]; j += channels }
            }
            written = s
        }
        // 平移累加器:弃掉前 S,尾部补零
        for (k in 0 until channels) {
            val acc = outAcc[k]
            System.arraycopy(acc, s, acc, 0, l - s)
            acc.fill(0f, l - s, l)
        }
        System.arraycopy(normAcc, s, normAcc, 0, l - s)
        normAcc.fill(0.0, l - s, l)
        // 消费输入 analysisHop 帧
        val h = analysisHop
        for (k in 0 until channels) {
            val b = inBuf[k]
            System.arraycopy(b, h, b, 0, inLen - h)
        }
        inFill -= h
        return written
    }

    /** argmax_d Σ_i a[d+i]·v[i],d ∈ [0, nLags);double 累加、首个最大值(= np.argmax)。 */
    private fun bestDelta(a: FloatArray, v: DoubleArray): Int {
        val l = frameLength
        var best = Double.NEGATIVE_INFINITY
        var bestD = 0
        for (d in 0 until nLags) {
            var s0 = 0.0; var s1 = 0.0; var s2 = 0.0; var s3 = 0.0
            var i = 0
            val lim = l - 3
            while (i < lim) {
                s0 += a[d + i] * v[i]
                s1 += a[d + i + 1] * v[i + 1]
                s2 += a[d + i + 2] * v[i + 2]
                s3 += a[d + i + 3] * v[i + 3]
                i += 4
            }
            while (i < l) { s0 += a[d + i] * v[i]; i++ }
            val sum = (s0 + s1) + (s2 + s3)
            if (sum > best) { best = sum; bestD = d }
        }
        return bestD
    }

    companion object {
        const val EPSILON = 0.0001
    }
}
