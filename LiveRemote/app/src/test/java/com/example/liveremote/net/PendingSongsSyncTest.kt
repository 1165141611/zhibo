package com.example.liveremote.net

import com.example.liveremote.model.PendingItem
import com.example.liveremote.model.PendingPhase
import com.example.liveremote.model.PendingRemoval
import com.example.liveremote.model.pendingToken
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PendingSongsSyncTest {
    private val v1 = "a".repeat(32)
    private val v2 = "b".repeat(32)
    private val v3 = "c".repeat(32)
    private fun row(n: Long) = PendingItem(n, n.toString(16).padStart(32, '0'), "小雨", "00:02", listOf("成都"), false)
    private val sent = mutableListOf<String>()
    private val notices = mutableListOf<String>()
    private var writable = true
    private fun CoroutineScope.sync(fetch: suspend (String, String) -> PendingReply) =
        PendingSongsSync(this, fetch, { writable && sent.add(it) }, { notices.add(it) })

    @Test fun strictFieldsAndDuplicateSongs() {
        val item = row(3)
        val fields = mapOf("number" to 3, "name" to item.name, "time" to item.time, "id" to item.id, "truncated" to false)
        assertEquals(item, PendingItem.read(fields::get, listOf("成都")))
        val songs = listOf("成都", "理想", "成都")
        assertEquals("成都 · 理想 · 成都 …", PendingItem.read((fields + ("truncated" to true))::get, songs)?.titles)
        val longList = List(64) { "曲目 $it" }
        assertEquals(longList, PendingItem.read(fields::get, longList)?.songs)
        for (key in fields.keys) assertNull(PendingItem.read((fields - key)::get, songs))
        for (bad in listOf("time" to "24:01", "id" to "1", "number" to 0, "name" to " ", "truncated" to "true")) {
            assertNull(PendingItem.read((fields + bad)::get, songs))
        }
        for (bad in listOf(emptyList(), listOf(""), listOf("成都", null), listOf(2))) {
            assertNull(PendingItem.read(fields::get, bad))
        }
        for (bad in listOf(null, v1.uppercase(), v1.drop(1), v1 + "0", 42)) assertNull(pendingToken(bad))
    }

    @Test fun versionDedupFullListAndOrderFromServer() = runBlocking {
        val rows = (1L..126L).map { row(it * 3) }.reversed()
        var calls = 0
        val sync = sync { _, version ->
            calls++
            PendingReply.Snapshot(version, if (version == v1) rows else emptyList())
        }
        val session = sync.start("pc")
        repeat(500) { sync.announce(session, v1) }
        yield()
        assertEquals(rows, sync.state.value.items)
        sync.announce(session, v1)
        yield()
        assertEquals(1, calls)
        sync.announce(session, v2)
        yield()
        assertEquals(0, sync.state.value.items.size)
        assertEquals(2, calls)
    }

    @Test fun staleVersionWaitsForNewSignalAndNetworkFailureRetries() = runBlocking {
        var calls = 0
        val sync = sync { _, version ->
            when (++calls) {
                1 -> PendingReply.Outdated
                2 -> PendingReply.Failed
                else -> PendingReply.Snapshot(version, listOf(row(1)))
            }
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.announce(session, v1)
        yield()
        assertEquals(1, calls)
        sync.announce(session, v2)
        yield()
        assertEquals(PendingPhase.RETRY, sync.state.value.phase)
        withTimeout(3000) { sync.state.first { it.phase == PendingPhase.READY } }
        assertEquals(3, calls)
    }

    @Test fun failureWhenVersionChangesStillBacksOffThenRequestsNewestVersion() = runBlocking {
        val calls = mutableListOf<String>()
        val failed = CompletableDeferred<PendingReply>()
        val sync = sync { _, version ->
            calls += version
            if (version == v1) failed.await() else PendingReply.Snapshot(version, listOf(row(2)))
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.announce(session, v2)
        failed.complete(PendingReply.Failed)
        yield()
        assertEquals(PendingPhase.RETRY, sync.state.value.phase)
        sync.announce(session, v3)
        yield()
        assertEquals(listOf(v1), calls)
        withTimeout(3000) { sync.state.first { it.phase == PendingPhase.READY } }
        assertEquals(listOf(v1, v3), calls)
    }

    @Test fun conflictWithNewerVersionInHandDoesNotRetryTheObsoleteRequest() = runBlocking {
        val calls = mutableListOf<String>()
        val slow = CompletableDeferred<PendingReply>()
        val sync = sync { _, version ->
            calls += version
            if (version == v1) slow.await() else PendingReply.Snapshot(version, listOf(row(2)))
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.announce(session, v2)
        slow.complete(PendingReply.Outdated)
        yield()
        assertEquals(PendingPhase.READY, sync.state.value.phase)
        assertEquals(listOf(v1, v2), calls)
    }

    @Test fun switchedHostAndLateResponsesCannotOverwriteOrRemove() = runBlocking {
        val slow = CompletableDeferred<PendingReply>()
        val sync = sync { host, version ->
            if (host == "old") withContext(NonCancellable) { slow.await() }
            else PendingReply.Snapshot(version, listOf(row(4)))
        }
        val old = sync.start("old")
        sync.announce(old, v1)
        yield()
        val new = sync.start("new")
        sync.announce(new, v1)
        yield()
        slow.complete(PendingReply.Snapshot(v1, listOf(row(1))))
        yield()
        sync.stop(old)
        sync.announce(old, null)
        sync.remove(PendingRemoval(old, row(4)))
        assertTrue(sent.isEmpty())
        assertEquals(listOf(row(4)), sync.state.value.items)
        sync.stop()
        assertTrue(sync.state.value.items.isEmpty())
        assertEquals(PendingPhase.DISCONNECTED, sync.state.value.phase)
    }

    @Test fun changingSongsInvalidatesOldConfirmationButUnrelatedRowsDoNot() = runBlocking {
        val updated = row(1).copy(id = v3, songs = listOf("成都", "理想"))
        val sync = sync { _, version ->
            PendingReply.Snapshot(version, if (version == v1) listOf(row(1), row(2)) else listOf(updated, row(2)))
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        val old = PendingRemoval(session, row(1))
        val unaffected = PendingRemoval(session, row(2))
        sync.announce(session, v2)
        sync.remove(old)
        yield()
        sync.remove(old)
        assertTrue(sent.isEmpty())
        assertEquals(2, notices.size)
        assertFalse(sync.state.value.contains(old))
        assertTrue(sync.state.value.canRemove(unaffected))
        assertEquals(2, sync.state.value.items.size)
    }

    @Test fun deletionWaitsForSnapshotDoesNotDoubleSendOrRetryOnFailure() = runBlocking {
        val sync = sync { _, version ->
            PendingReply.Snapshot(version, if (version == v1) listOf(row(1), row(2)) else listOf(row(2)))
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        val choice = PendingRemoval(session, row(1))
        writable = false
        sync.remove(choice)
        assertTrue(sync.state.value.canRemove(choice))
        writable = true
        sync.remove(choice)
        sync.remove(choice)
        assertEquals(listOf(row(1).id), sent)
        assertEquals(2, sync.state.value.items.size)
        assertFalse(sync.state.value.canRemove(choice))
        sync.announce(session, v2)
        yield()
        assertEquals(listOf(row(2)), sync.state.value.items)
        assertTrue(sync.state.value.removing.isEmpty())
    }

    @Test fun oldServerMissingVersionAndReconnectClearData() = runBlocking {
        var calls = 0
        val sync = sync { _, version -> calls++; PendingReply.Snapshot(version, listOf(row(1))) }
        val session = sync.start("pc")
        sync.announce(session, null)
        yield()
        assertEquals(PendingPhase.UNSUPPORTED, sync.state.value.phase)
        assertEquals(0, calls)
        sync.announce(session, v1)
        yield()
        val choice = PendingRemoval(session, row(1))
        val next = sync.start("pc")
        sync.announce(next, v1)
        yield()
        assertFalse(sync.state.value.canRemove(choice))
        assertEquals(2, calls)
        sync.announce(next, "")
        assertTrue(sync.state.value.items.isEmpty())
    }

    @Test fun slowSnapshotsProgressAndSkipIntermediateVersionsWithoutFlashing() = runBlocking {
        val calls = mutableListOf<String>()
        val first = CompletableDeferred<PendingReply>()
        val last = CompletableDeferred<PendingReply>()
        val sync = sync { _, version ->
            calls += version
            if (version == v1) first.await() else last.await()
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        for (n in 1..100) sync.announce(session, n.toString(16).padStart(32, '0'))
        sync.announce(session, v3)
        yield()
        assertEquals(listOf(v1), calls)
        first.complete(PendingReply.Snapshot(v1, listOf(row(1))))
        yield()
        assertEquals(listOf(v1, v3), calls)
        assertEquals(PendingPhase.READY, sync.state.value.phase)
        assertEquals(listOf(row(1)), sync.state.value.items)
        // 确认时有更新在途。只要该清单未变，核验新版后发送一次。
        sync.remove(PendingRemoval(session, row(1)))
        assertTrue(sent.isEmpty())
        last.complete(PendingReply.Snapshot(v3, listOf(row(1), row(2))))
        yield()
        assertEquals(listOf(row(1).id), sent)
        assertEquals(2, sync.state.value.items.size)
        sync.stop()
    }

    @Test fun confirmationWaitsForAtLeastTheVersionKnownAtClick() = runBlocking {
        val slow = CompletableDeferred<PendingReply>()
        val latest = CompletableDeferred<PendingReply>()
        val sync = sync { _, version ->
            when (version) {
                v1 -> PendingReply.Snapshot(v1, listOf(row(1)))
                v2 -> slow.await()
                else -> latest.await()
            }
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.announce(session, v2)
        yield()
        sync.announce(session, v3)
        sync.remove(PendingRemoval(session, row(1)))
        slow.complete(PendingReply.Snapshot(v2, listOf(row(1))))
        yield()
        assertTrue(sent.isEmpty())
        latest.complete(PendingReply.Snapshot(v3, listOf(row(1).copy(id = v2, songs = listOf("成都", "理想")))))
        yield()
        assertTrue(sent.isEmpty())
        assertTrue(sync.state.value.removing.isEmpty())
        assertTrue(notices.single().contains("未移除"))
    }

    @Test fun editAlreadyQueuedOnComputerBeatsSentRemovalWithoutRetargeting() = runBlocking {
        val original = row(1)
        val updated = original.copy(id = v3, songs = listOf("成都", "理想"))
        val sync = sync { _, version ->
            PendingReply.Snapshot(version, if (version == v1) listOf(original) else listOf(updated))
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.remove(PendingRemoval(session, original))
        assertEquals(listOf(original.id), sent)
        sync.announce(session, v2)
        yield()
        assertEquals(listOf(updated), sync.state.value.items)
        assertTrue(sync.state.value.removing.isEmpty())
        assertTrue(notices.single().contains("请核对"))
        sync.announce(session, v3)
        yield()
        assertEquals(1, notices.size)
        assertEquals(listOf(original.id), sent)
    }

    @Test fun removalThenNumberReusedInNewRoomCannotInheritPreviousConfirmation() = runBlocking {
        val original = row(1)
        val otherRoom = original.copy(id = v3, name = "海风", songs = listOf("晴天"))
        val sync = sync { _, version ->
            PendingReply.Snapshot(version, when (version) {
                v1 -> listOf(original)
                v2 -> emptyList()
                else -> listOf(otherRoom)
            })
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.remove(PendingRemoval(session, original))
        sync.announce(session, v2)
        yield()
        assertTrue(sync.state.value.items.isEmpty())
        sync.announce(session, v3)
        yield()
        assertTrue(notices.isEmpty())
        assertTrue(sync.state.value.canRemove(PendingRemoval(session, otherRoom)))
        assertEquals(listOf(original.id), sent)
    }

    @Test fun roomSwitchWithoutEmptyFrameUsesNeutralNoticeAndLeavesNewIdAlone() = runBlocking {
        val original = row(1)
        val otherRoom = original.copy(id = v3, name = "海风", songs = listOf("晴天"))
        val sync = sync { _, version ->
            PendingReply.Snapshot(version, if (version == v1) listOf(original) else listOf(otherRoom))
        }
        val session = sync.start("pc")
        sync.announce(session, v1)
        yield()
        sync.remove(PendingRemoval(session, original))
        sync.announce(session, v2)
        yield()
        assertEquals("待唱清单已变化，请核对后再移除", notices.single())
        assertTrue(sync.state.value.canRemove(PendingRemoval(session, otherRoom)))
        assertEquals(listOf(original.id), sent)
    }

    @Test fun duplicateKeysAndMismatchedVersionsAreNeverActionable() = runBlocking {
        val sync = sync { _, version -> when (version) {
            v1 -> PendingReply.Snapshot(v1, listOf(row(1), row(2).copy(id = row(1).id)))
            v2 -> PendingReply.Snapshot(v2, listOf(row(1), row(2).copy(number = 1)))
            else -> PendingReply.Snapshot(v2, listOf(row(1)))
        } }
        val session = sync.start("pc")
        for (version in listOf(v1, v2, v3)) {
            sync.announce(session, version)
            yield()
            assertEquals(PendingPhase.RETRY, sync.state.value.phase)
            assertTrue(sync.state.value.items.isEmpty())
        }
        sync.stop()
    }
}
