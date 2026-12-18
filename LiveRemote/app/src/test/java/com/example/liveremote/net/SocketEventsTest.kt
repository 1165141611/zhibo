package com.example.liveremote.net

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Test

/** 在回调入队与执行之间切换连接，不需要真实网络或 Android 主线程。 */
class SocketEventsTest {
    @Test fun switchingComputerRejectsQueuedFramesLateDecodesAndOldFailures() = runBlocking {
        val events = SocketEvents(this)
        val old = Any()
        val current = Any()
        val seen = mutableListOf<String>()
        events.activate(old)
        events.dispatch(old) { seen.add("old open") }
        events.dispatch(old) { seen.add("old gift_fly") }
        events.activate(current)
        events.dispatch(current) { seen.add("connected") }
        events.dispatch(old) { seen.add("late pending_version") }
        events.dispatch(old) { seen.add("old failure") }
        events.dispatch(current) { seen.add("new gift_fly") }
        yield()
        assertEquals(listOf("connected", "new gift_fly"), seen)
    }

    @Test fun terminalSignalInvalidatesTailAndManualConnectCancelsAutomaticRetry() = runBlocking {
        val events = SocketEvents(this)
        val old = Any()
        val replacement = Any()
        val seen = mutableListOf<String>()
        events.activate(old)
        events.dispatch(old) {
            events.retry { seen.add("retry") }
            seen.add("closed")
        }
        events.dispatch(old) { seen.add("late frame") }
        events.dispatch(old) { seen.add("duplicate failure") }
        yield()
        events.activate(replacement)
        events.dispatch(replacement) { seen.add("replacement") }
        yield()
        assertEquals(listOf("closed", "replacement"), seen)
    }

    @Test fun stoppedSessionCannotScheduleReconnectOrPublishState() = runBlocking {
        val events = SocketEvents(this)
        val old = Any()
        var invoked = 0
        events.activate(old)
        events.dispatch(old) { invoked++ }
        events.activate(null)
        events.dispatch(old) { invoked++ }
        yield()
        assertEquals(0, invoked)
    }
}
