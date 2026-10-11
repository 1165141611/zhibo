package com.example.liveremote.audio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs
import kotlin.math.pow

/** 对照 tools/gen_wsola_vectors.py 用 PC audiotsm 生成的向量(缺向量时跳过)。 */
object Vectors {
    fun bytes(name: String): ByteArray? =
        Vectors::class.java.getResourceAsStream("/wsola/$name")?.use { it.readBytes() }

    fun floats(name: String): FloatArray? = bytes(name)?.let { b ->
        val fb = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer()
        FloatArray(fb.remaining()).also { fb.get(it) }
    }

    fun ints(name: String): IntArray? = bytes(name)?.let { b ->
        val ib = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN).asIntBuffer()
        IntArray(ib.remaining()).also { ib.get(it) }
    }

    fun meta(name: String): Map<String, Int>? = bytes(name)?.let { b ->
        String(b).lines().filter { "=" in it }.associate { l -> l.substringBefore("=") to l.substringAfter("=").trim().toInt() }
    }

    val SEMIS = intArrayOf(1, -5, 12)
}

class WsolaTest {

    /** 按 PC 喂法(4096 块,窗满即处理)跑 Kotlin WSOLA,返回 (拉伸输出帧序列, 逐跳 delta)。 */
    private fun runWsola(input: FloatArray, semi: Int): Pair<FloatArray, IntArray> {
        val frames = input.size / 2
        val w = Wsola()
        w.setSpeed(1.0 / 2.0.pow(semi / 12.0))
        val out = FloatArray(frames * 4 * 2)
        val tmp = FloatArray(512 * 2)
        val deltas = ArrayList<Int>()
        var written = 0
        var pos = 0
        while (pos < frames) {
            val n = minOf(4096, frames - pos)
            var off = 0
            while (off < n) {
                off += w.push(input, pos + off, n - off)
                if (w.inputNeeded == 0) {
                    val k = w.processFrame(tmp, 0)
                    deltas.add(w.lastDeltas[0]); deltas.add(w.lastDeltas[1])
                    System.arraycopy(tmp, 0, out, written * 2, k * 2)
                    written += k
                }
            }
            pos += n
        }
        return out.copyOf(written * 2) to deltas.toIntArray()
    }

    @Test
    fun matchesAudiotsmHopByHop() {
        val input = Vectors.floats("in.f32")
        assumeTrue("向量缺失:先跑 tools/gen_wsola_vectors.py", input != null)
        for (semi in Vectors.SEMIS) {
            val ref = Vectors.floats("stretched_$semi.f32")!!
            val refDeltas = Vectors.ints("deltas_$semi.i32")!!
            val meta = Vectors.meta("meta_$semi.txt")!!
            val (got, deltas) = runWsola(input!!, semi)
            assertEquals("semi=$semi analysisHop", meta["H"], Wsola().apply { setSpeed(1.0 / 2.0.pow(semi / 12.0)) }.analysisHop)
            assertEquals("semi=$semi hops", refDeltas.size, deltas.size)
            var mismatches = 0
            for (i in refDeltas.indices) if (refDeltas[i] != deltas[i]) mismatches++
            assertEquals("semi=$semi delta mismatches", 0, mismatches)
            assertEquals("semi=$semi stretched length", ref.size, got.size)
            var maxDiff = 0f
            for (i in ref.indices) maxDiff = maxOf(maxDiff, abs(ref[i] - got[i]))
            assertTrue("semi=$semi maxDiff=$maxDiff", maxDiff < 1e-3f)
            // delta 恒在 [0,1024]:时钟公式 srcOffset0 = H-512 的误差有界(±512 帧 = ±11.6 ms,不随时间漂移)。
            // 注意均值并不≈512:每跳理想 delta = 上跳 delta + 512 - H,会被推到边界再按信号周期回跳,
            // 慢放(H<512)偏向 1024、快放偏向 0 —— 这是有界常偏,不是漂移。
            assertTrue(deltas.all { it in 0..1024 })
        }
    }

    /** 速度 1 时输出比源滞后恰 512 帧(左补 1024 零、首跳 delta=0、再跳过 512)。 */
    @Test
    fun impulseLagAtSpeedOne() {
        val frames = 20000
        val src = FloatArray(frames * 2)
        src[5000 * 2] = 1f; src[5000 * 2 + 1] = 1f
        val w = Wsola()
        w.setSpeed(1.0)
        val out = FloatArray(frames * 2)
        val tmp = FloatArray(512 * 2)
        var written = 0
        var pos = 0
        while (pos < frames) {
            pos += w.push(src, pos, frames - pos)
            if (w.inputNeeded == 0) {
                val k = w.processFrame(tmp, 0)
                System.arraycopy(tmp, 0, out, written * 2, k * 2)
                written += k
            }
        }
        var peak = -1; var pv = 0f
        for (i in 0 until written) if (out[i * 2] > pv) { pv = out[i * 2]; peak = i }
        assertEquals(5512, peak)
    }
}

class ResamplerTest {
    @Test
    fun matchesPcLinearInterpolation() {
        val input = Vectors.floats("in.f32")
        assumeTrue(input != null)
        for (semi in Vectors.SEMIS) {
            val stretched = Vectors.floats("stretched_$semi.f32")!!
            val ref = Vectors.floats("out_$semi.f32")!!
            val r = Resampler()
            r.factor = 2.0.pow(semi / 12.0)
            val out = FloatArray(stretched.size * 2 + 8192 * 2)   // 降调时输出比拉伸流长(×1/factor)
            var written = 0
            var pos = 0
            val frames = stretched.size / 2
            while (pos < frames) {                     // 按 512 帧喂,与 PC 的分块不同——线性插值与分块无关
                val n = minOf(512, frames - pos)
                r.pushStretched(stretched, pos, n)
                pos += n
                while (true) {
                    val k = r.produce(out, written, 1024)
                    if (k == 0) break
                    written += k
                }
            }
            val cmp = minOf(written, ref.size / 2)
            assertTrue("semi=$semi produced $written < ref ${ref.size / 2}", written >= ref.size / 2)
            var maxDiff = 0f
            for (i in 0 until cmp * 2) maxDiff = maxOf(maxDiff, abs(ref[i] - out[i]))
            assertTrue("semi=$semi maxDiff=$maxDiff", maxDiff < 1e-4f)
        }
    }
}

class PipelineTest {
    private class ArraySource(private val data: FloatArray) : FrameSource {
        val frames = data.size / 2
        override fun read(pos: Long, n: Int, dst: FloatArray, dstOff: Int) {
            for (i in 0 until n) {
                val p = pos + i
                val o = (dstOff + i) * 2
                if (p in 0 until frames) { dst[o] = data[(p * 2).toInt()]; dst[o + 1] = data[(p * 2).toInt() + 1] }
                else { dst[o] = 0f; dst[o + 1] = 0f }
            }
        }
    }

    @Test
    fun pullModelMatchesPushModel() {
        val input = Vectors.floats("in.f32")
        assumeTrue(input != null)
        for (semi in Vectors.SEMIS) {
            val ref = Vectors.floats("out_$semi.f32")!!
            val p = PitchPipeline()
            p.reset(0, semi)
            val src = ArraySource(input!!)
            val total = ref.size / 2
            val out = FloatArray((total + 1024) * 2)
            var done = 0
            while (done < total) {
                val n = minOf(1024, total - done)
                p.render(src, out, done, n)
                done += n
            }
            var maxDiff = 0f
            for (i in 0 until total * 2) maxDiff = maxOf(maxDiff, abs(ref[i] - out[i]))
            assertTrue("semi=$semi maxDiff=$maxDiff", maxDiff < 1e-3f)
            assertEquals(total.toLong(), p.written)
        }
    }

    @Test
    fun bypassAtZeroSemitones() {
        val data = FloatArray(10000 * 2) { it.toFloat() }
        val p = PitchPipeline()
        p.reset(100, 0)
        val out = FloatArray(50 * 2)
        p.render(ArraySource(data), out, 0, 50)
        assertEquals(data[200], out[0])
        assertEquals(1.0, p.srcPerOut, 0.0)
        assertEquals(0, p.srcOffset0)
        assertEquals(150.0, p.srcFrame(50), 0.0)
    }

    @Test
    fun clockConstants() {
        val p = PitchPipeline()
        p.reset(1000, 7)
        assertEquals(341, p.analysisHop)
        assertEquals(341 - 512, p.srcOffset0)
        assertEquals(2.0.pow(7 / 12.0) * 341 / 512, p.srcPerOut, 1e-12)
        assertEquals(1000 + (341 - 512) + 100 * p.srcPerOut, p.srcFrame(100), 1e-9)
    }
}
