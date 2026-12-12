package com.example.liveremote.ui.components

import com.example.liveremote.model.LyricLine
import com.example.liveremote.model.Note

internal class PitchTimeline(val notes: List<Note>) {
    private val latestEnd = LongArray(notes.size)
    private val sortedByStart: Boolean

    init {
        var end = Long.MIN_VALUE
        var previousStart = Int.MIN_VALUE
        var sorted = true
        for ((index, note) in notes.withIndex()) {
            end = maxOf(end, note.startMs.toLong() + note.durMs)
            latestEnd[index] = end
            sorted = sorted && note.startMs >= previousStart
            previousStart = note.startMs
        }
        sortedByStart = sorted
    }

    // 长音可能覆盖后面的短音。用前缀最晚结束时间查找，保留已滚到左边但尚未结束的音符。
    fun firstVisibleIndex(leftMs: Long, minWidthMs: Int): Int {
        if (!sortedByStart) return 0  // 旧曲库若有乱序，保留原绘制顺序，逐块判断可见性。
        return firstIndexWhere(notes.size) { index ->
            maxOf(latestEnd[index], notes[index].startMs.toLong() + minWidthMs) >= leftMs
        }
    }

    fun indexAfterStart(rightMs: Long): Int {
        if (!sortedByStart) return notes.size
        return firstIndexWhere(notes.size) { notes[it].startMs > rightMs }
    }

    fun isNearNote(posMs: Int): Boolean {
        val latestStart = posMs.toLong() + 200
        if (!sortedByStart) {
            return notes.any { it.startMs <= latestStart && it.startMs.toLong() + it.durMs > posMs }
        }
        val last = indexAfterStart(latestStart) - 1
        return last >= 0 && latestEnd[last] > posMs
    }
}

internal class LyricTimeline(lines: List<LyricLine>) {
    private val latestEnd = IntArray(lines.size)

    init {
        var end = Int.MIN_VALUE
        for ((index, line) in lines.withIndex()) {
            end = maxOf(end, line.endMs)
            latestEnd[index] = end
        }
    }

    // 即使歌词行互有重叠，仍取原顺序中第一条尚未结束的行。唱完后停在末行。
    fun lineIndexAt(posMs: Int): Int =
        firstIndexWhere(latestEnd.size) { latestEnd[it] > posMs }.coerceAtMost(latestEnd.lastIndex)
}

private inline fun firstIndexWhere(size: Int, predicate: (Int) -> Boolean): Int {
    var low = 0
    var high = size
    while (low < high) {
        val mid = low + (high - low) / 2
        if (predicate(mid)) high = mid else low = mid + 1
    }
    return low
}
