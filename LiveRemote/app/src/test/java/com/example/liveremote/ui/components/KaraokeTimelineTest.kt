package com.example.liveremote.ui.components

import com.example.liveremote.model.LyricLine
import com.example.liveremote.model.Note
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class KaraokeTimelineTest {
    @Test
    fun pitchWindowKeepsOverlappingAndMinimumWidthNotes() {
        val notes = listOf(
            Note(100, 500, 0.3f),
            Note(200, 30, 0.4f),
            Note(560, 0, 0.5f),
            Note(620, 30, 0.6f),
            Note(900, 60, 0.7f),
        )
        val timeline = PitchTimeline(notes)

        assertEquals(0, timeline.firstVisibleIndex(580, minWidthMs = 50))
        assertEquals(2, timeline.firstVisibleIndex(605, minWidthMs = 50))
        assertEquals(3, timeline.indexAfterStart(619))
        assertEquals(4, timeline.indexAfterStart(620))
        assertEquals(notes.size, timeline.firstVisibleIndex(1_000, minWidthMs = 50))
    }

    @Test
    fun nearNoteMatchesOriginalTimingIncludingOverlapAndSeek() {
        val notes = listOf(Note(300, 800, 0.2f), Note(500, 20, 0.7f), Note(1_500, 100, 0.8f))
        val positions = listOf(0, 99, 100, 519, 1_599, 1_600, 520, 1_099, 1_100, 1_299, 1_300)
        val timeline = PitchTimeline(notes)

        for (pos in positions) {
            assertEquals(notes.any { pos in (it.startMs - 200) until (it.startMs + it.durMs) }, timeline.isNearNote(pos))
        }
        assertFalse(PitchTimeline(emptyList()).isNearNote(300))
    }

    @Test
    fun legacyUnsortedNotesRetainTheirDrawOrder() {
        val notes = listOf(Note(900, 100, 0.5f), Note(100, 50, 0.7f))
        val timeline = PitchTimeline(notes)

        assertEquals(notes, timeline.notes)
        assertEquals(0, timeline.firstVisibleIndex(700, minWidthMs = 50))
        assertEquals(notes.size, timeline.indexAfterStart(800))
        assertTrue(timeline.isNearNote(125))
        assertFalse(timeline.isNearNote(400))
    }

    @Test
    fun lyricLookupKeepsFirstUnfinishedLineEvenWhenEndTimesOverlap() {
        val lines = listOf(
            LyricLine(200, 1_500, emptyList()),
            LyricLine(850, 950, emptyList()),
            LyricLine(1_600, 1_900, emptyList()),
        )
        val timeline = LyricTimeline(lines)

        for (pos in listOf(0, 950, 1_499, 1_500, 1_899, 1_900, 2_500, 650)) {
            val expected = lines.indexOfFirst { pos < it.endMs }.takeIf { it >= 0 } ?: lines.lastIndex
            assertEquals(expected, timeline.lineIndexAt(pos))
        }
        assertEquals(-1, LyricTimeline(emptyList()).lineIndexAt(0))
    }
}
