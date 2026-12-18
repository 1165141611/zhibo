package com.example.liveremote.model

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GiftFlyTest {
    private val off = GiftFly(enabled = false, stageConnected = false, token = "first")
    private val ready = AppState(connected = true, giftFly = off)

    @Test fun readsOnlyControlFieldsAndRejectsIncompleteOrCoercedState() {
        val fields = mapOf("enabled" to false, "connected" to false, "token" to "first")
        assertEquals(off, GiftFly.read(fields::getValue))
        for (key in fields.keys) assertNull(GiftFly.read((fields - key)::get))
        for ((key, value) in listOf("enabled" to "false", "connected" to 1, "token" to false, "token" to " ")) {
            assertNull(GiftFly.read((fields + (key to value))::get))
        }
    }

    @Test fun independentOfStageConnectionPlayerMenuAndVoting() {
        for (connected in listOf(true, false)) {
            val fly = off.copy(stageConnected = connected)
            val state = ready.copy(giftFly = fly, playerVisible = false, giftsVisible = false)
            assertTrue(state.canSetGiftFly(true, fly.token))
            val enabled = state.copy(giftFly = fly.copy(enabled = true), giftsVisible = true,
                playerVisible = true, songVote = SongVote(visible = true))
            assertTrue(enabled.canSetGiftFly(false, fly.token))
        }
    }

    @Test fun disabledForOldServicePhoneModeAndReconnectionBeforeFirstFrame() {
        for (state in listOf(ready.copy(giftFly = null), ready.copy(mode = Mode.PHONE),
                ready.copy(connected = false), ready.copy(giftFly = off.copy(token = "")))) {
            assertFalse(state.canSetGiftFly(true, off.token))
            assertFalse(state.canSetGiftFly(true, ""))
        }
    }

    @Test fun commandMustChangeCurrentStateAndUseLatestToken() {
        assertFalse(ready.canSetGiftFly(false, off.token))
        val updated = ready.copy(giftFly = off.copy(enabled = true, token = "second"))
        assertFalse(updated.canSetGiftFly(true, off.token))
        assertFalse(updated.canSetGiftFly(false, off.token))
        assertFalse(updated.canSetGiftFly(true, "second"))
        assertTrue(updated.canSetGiftFly(false, "second"))
    }
}
