package com.example.liveremote.net

import com.example.liveremote.model.PendingItem
import com.example.liveremote.model.PendingPhase
import com.example.liveremote.model.PendingRemoval
import com.example.liveremote.model.PendingSongs
import com.example.liveremote.model.pendingToken
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

internal sealed interface PendingReply {
    data class Snapshot(val version: String, val items: List<PendingItem>) : PendingReply
    data object Outdated : PendingReply
    data object Failed : PendingReply
}

/** 列表与播放时钟分流，避免同版状态帧反复请求，或被播放器的乐观更新覆盖。 */
internal class PendingSongsSync(
    private val scope: CoroutineScope,
    private val fetch: suspend (String, String) -> PendingReply,
    private val send: (String) -> Boolean,
    private val notify: (String) -> Unit,
) {
    private val current = MutableStateFlow(PendingSongs())
    val state = current.asStateFlow()
    private var host = ""
    private data class Target(val version: String, val revision: Long)
    private var target: Target? = null
    private var displayed: Target? = null
    private var request: Job? = null
    private class Confirmation(val choice: PendingRemoval, val timer: Job, var verifyAt: Long?)
    private val confirmations = mutableMapOf<String, Confirmation>()

    @Synchronized
    fun start(host: String): Any {
        stop()
        this.host = host
        current.value = PendingSongs(phase = PendingPhase.LOADING)
        return current.value.session
    }

    @Synchronized
    fun stop(session: Any? = null) {
        if (session != null && session !== current.value.session) return
        reset(PendingSongs())
        host = ""
    }

    private fun reset(state: PendingSongs) {
        request?.cancel()
        request = null
        target = null
        displayed = null
        confirmations.values.forEach { it.timer.cancel() }
        confirmations.clear()
        current.value = state
    }

    @Synchronized
    fun announce(session: Any, rawVersion: Any?) {
        val old = current.value
        if (old.session !== session || host.isEmpty()) return
        val version = pendingToken(rawVersion)
        if (version == null) {
            if (old.phase != PendingPhase.UNSUPPORTED) {
                reset(PendingSongs(session, PendingPhase.UNSUPPORTED))
            }
            return
        }
        if (target?.version == version) return
        val first = Target(version, (target?.revision ?: 0) + 1)
        target = first
        // 始终只保留一个在途请求和一个最新目标。连续补歌时不能反复取消慢请求，
        // 也不要在两次正常更新之间反复切换加载提示或禁用整列按钮。
        if (request != null) return
        if (displayed == null) current.value = old.copy(phase = PendingPhase.LOADING)
        val source = host
        request = scope.launch(start = CoroutineStart.LAZY) {
            var query = first
            var backoff = 600L
            while (true) {
                val reply = fetch(source, query.version)
                val next = accept(session, query, reply) ?: break
                if (query == next) {
                    delay(backoff)
                    backoff = (backoff * 2).coerceAtMost(8000L)
                    // 等待时可能已经收到更多补歌，跳过过期版本。
                    query = target ?: break
                } else {
                    backoff = 600L
                    query = next
                }
            }
        }
        request?.start()
    }

    /** 409 表示电脑已有新版，等待 WS 通知。网络故障或损坏的响应才按退避间隔重试。 */
    @Synchronized
    private fun accept(session: Any, query: Target, reply: PendingReply): Target? {
        val old = current.value
        val latest = target ?: return null
        if (session !== old.session) return null
        if (reply is PendingReply.Snapshot && reply.version == query.version) {
            val ids = HashSet<String>()
            val numbers = HashSet<Long>()
            if (reply.items.all { ids.add(it.id) && numbers.add(it.number) }) {
                displayed = query
                val snapshot = old.copy(phase = PendingPhase.READY, items = reply.items)
                reconcile(snapshot, query, ids, numbers)
                current.value = snapshot.copy(removing = confirmations.keys.toSet())
            }
        }
        if (displayed == query || reply == PendingReply.Outdated) {
            if (query != latest) return latest
            request = null
            return null
        }
        // 即使失败期间电脑又发了新版，仍需退避，不能让推送频率变成失败重试频率。
        current.value = old.copy(phase = PendingPhase.RETRY)
        return query
    }

    private fun reconcile(snapshot: PendingSongs, query: Target, ids: Set<String>, numbers: Set<Long>) {
        val entries = confirmations.iterator()
        while (entries.hasNext()) {
            val (id, confirmation) = entries.next()
            val revision = confirmation.verifyAt
            when {
                id !in ids -> {
                    // 发送后的补歌可能先于移除到达电脑。同序号的新令牌也可能来自切房，
                    // 只提醒核对，绝不把旧确认转给新令牌。
                    if (revision != null) notify("待唱清单已变化，本次未移除")
                    else if (confirmation.choice.item.number in numbers) notify("待唱清单已变化，请核对后再移除")
                }
                revision == null || query.revision < revision -> continue
                !snapshot.contains(confirmation.choice) -> notify("待唱清单已变化，本次未移除")
                !send(id) -> notify("移除未发送，请检查电脑连接")
                else -> {
                    confirmation.verifyAt = null
                    continue
                }
            }
            confirmation.timer.cancel()
            entries.remove()
        }
    }

    @Synchronized
    fun remove(choice: PendingRemoval) {
        val old = current.value
        val id = choice.item.id
        val latest = target
        when {
            !old.canRemove(choice) || latest == null -> notify("待唱清单已变化，请重新确认")
            displayed == latest && !send(id) -> notify("移除未发送，请检查电脑连接")
            else -> {
                // 确认时恰好有新版未到，等至少覆盖此版本的快照核验原令牌，不能拿旧内容直接移除。
                val verifyAt = if (displayed != latest) latest.revision else null
                // 只禁用该条按钮，份数与列表完全以电脑返回的快照为准。不自动重发删除。
                current.value = old.copy(removing = old.removing + id)
                val timer = scope.launch {
                    delay(5000)
                    synchronized(this@PendingSongsSync) {
                        val latest = current.value
                        if (choice.session === latest.session && id in latest.removing) {
                            val waiting = confirmations.remove(id)?.verifyAt != null
                            current.value = latest.copy(removing = latest.removing - id)
                            notify(if (waiting) "同步超时，移除未发送" else "电脑尚未确认移除，请核对待唱清单")
                        }
                    }
                }
                confirmations[id] = Confirmation(choice, timer, verifyAt)
            }
        }
    }
}
