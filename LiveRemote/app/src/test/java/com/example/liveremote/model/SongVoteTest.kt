package com.example.liveremote.model

import com.example.liveremote.model.VoteAction.*
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SongVoteTest {
    private val ready = SongVote(stageConnected = true, available = true, token = "AbC123")
    private val live = ready.copy(round = 1, visible = true, title = "晴天")

    private fun allowed(vote: SongVote, token: String = vote.token): Set<VoteAction> {
        val state = AppState(connected = true, songVote = vote)
        return VoteAction.entries.filter { state.canControlVote(it, token) }.toSet()
    }

    @Test fun readsControlFieldsWithoutCoercingInvalidValues() {
        val fields = mapOf("connected" to true, "available" to true, "visible" to true,
            "locked" to true, "round" to 1, "title" to "晴天", "scheduled" to true,
            "token" to "AbC123", "hint" to "测试提示")
        assertEquals(live.copy(locked = true, scheduled = true, hint = "测试提示"), SongVote.read(fields::get))
        val malformed = mapOf("token" to 42, "round" to -1, "visible" to "true", "title" to null)
        assertEquals(SongVote(), SongVote.read(malformed::get))
    }

    @Test fun oldServiceNetworkDropWrongModeAndStaleConfirmationBlockEveryCommand() {
        for (state in listOf(AppState(connected = true), AppState(songVote = live),
                AppState(connected = true, mode = Mode.PHONE, songVote = live))) {
            assertTrue(VoteAction.entries.none { state.canControlVote(it, live.token) })
        }
        assertTrue(allowed(live.copy(token = " ")).isEmpty())
        assertTrue(allowed(live.copy(round = 2, token = "new"), live.token).isEmpty())
    }

    @Test fun openingAndResetNeedStageConnectionAndSongsButExistingRoundSurvives() {
        assertEquals(setOf(SHOW), allowed(ready))
        for (offline in listOf(ready.copy(stageConnected = false), ready.copy(available = false))) {
            assertTrue(allowed(offline).isEmpty())
            val current = offline.copy(round = 1, visible = true, title = "晴天")
            assertEquals(setOf(HIDE, LOCK), allowed(current))
            assertEquals(setOf(SHOW), allowed(current.copy(visible = false)))
        }
    }

    @Test fun leaderMustBeVisibleAndLockedBeforeSchedulingOnce() {
        assertEquals(setOf(HIDE, RESET), allowed(live.copy(title = "")))
        assertEquals(setOf(HIDE, LOCK, RESET), allowed(live))
        val result = live.copy(locked = true)
        assertEquals(setOf(SHOW, RESET), allowed(result.copy(visible = false)))
        assertEquals(setOf(HIDE, RESET), allowed(result.copy(title = " ")))
        assertEquals(setOf(HIDE, SCHEDULE, RESET), allowed(result))
        assertEquals(setOf(HIDE, RESET), allowed(result.copy(scheduled = true)))
    }

    @Test fun queueSummaryExcludesCurrentSongAndTracksLaterChanges() {
        val loaded = AppState(connected = true, songVote = live.copy(locked = true, scheduled = true),
            hasSong = true, nowTitle = "晴天", playing = false)
        assertEquals("后续队列　暂无其他歌曲", loaded.voteQueueLine)
        val next = listOf(Song("2", "稻香", ""), Song("3", "后来", ""))
        assertEquals("后续队列　《稻香》 → 《后来》", loaded.copy(queue = next).voteQueueLine)
        assertEquals("后续队列　《后来》", loaded.copy(nowTitle = "稻香", queue = next.drop(1)).voteQueueLine)
    }
}
