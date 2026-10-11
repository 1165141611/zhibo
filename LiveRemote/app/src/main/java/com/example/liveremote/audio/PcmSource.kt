package com.example.liveremote.audio

import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteOrder
import java.nio.MappedByteBuffer
import java.nio.ShortBuffer
import java.nio.channels.FileChannel

/**
 * 一条明文 PCM 轨(s16le 立体声交错 44100,曲库同步时已由 pc-service 解掉 XOR)。
 * 用 **mmap** 读:40–80 MB 的文件不进 Java 堆,按页按需载入、可被系统回收;顺序播放只碰 ~176 KB/s。
 * 两轨(伴奏/原唱)载歌时都 map 好,切轨只是换引用。
 *
 * [read] 越界(pos<0 或 ≥ frames)补零,方便管线在歌尾继续拉空帧把输出排干。
 */
class PcmTrack private constructor(private val buf: MappedByteBuffer, val frames: Long) : FrameSource {

    private val samples: ShortBuffer = buf.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()

    override fun read(pos: Long, n: Int, dst: FloatArray, dstOff: Int) {
        var o = dstOff * 2
        if (n <= 0) return
        val end = pos + n
        val s = maxOf(pos, 0L)
        val e = minOf(end, frames)
        // 前导越界
        var i = pos
        while (i < s && i < end) { dst[o] = 0f; dst[o + 1] = 0f; o += 2; i++ }
        if (e > s) {
            val cnt = ((e - s) * 2).toInt()
            val sb = samples.duplicate()
            sb.position((s * 2).toInt())
            var j = 0
            while (j < cnt) {
                dst[o] = sb.get() * INV
                dst[o + 1] = sb.get() * INV
                o += 2; j += 2
            }
            i = e
        }
        while (i < end) { dst[o] = 0f; dst[o + 1] = 0f; o += 2; i++ }
    }

    val durationMs: Int get() = (frames * 1000 / SAMPLE_RATE).toInt()

    companion object {
        const val SAMPLE_RATE = 44100
        private const val INV = 1f / 32768f

        /** 映射整个文件(只读)。文件可能被曲库同步覆盖,所以每次载歌都重新 map,不缓存。 */
        fun map(file: File): PcmTrack {
            RandomAccessFile(file, "r").use { raf ->
                val ch = raf.channel
                val size = ch.size() / 4 * 4           // 整帧
                val mb = ch.map(FileChannel.MapMode.READ_ONLY, 0, size)
                return PcmTrack(mb, size / 4)
            }
        }
    }
}
