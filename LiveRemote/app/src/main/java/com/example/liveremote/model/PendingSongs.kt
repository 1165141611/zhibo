package com.example.liveremote.model

/** 一份送礼点歌。number 用于保持滚动位置，只有 id 能用于移除，补歌时 id 会更新。 */
data class PendingItem(
    val number: Long,
    val id: String,
    val name: String,
    val time: String,
    val songs: List<String>,
    val truncated: Boolean,
) {
    val titles: String get() = songs.joinToString(" · ", postfix = if (truncated) " …" else "")

    companion object {
        private val clock = Regex("(?:[01][0-9]|2[0-3]):[0-5][0-9]")

        fun read(field: (String) -> Any?, songs: List<*>): PendingItem? {
            val number = when (val n = field("number")) {
                is Int -> n.toLong()
                is Long -> n
                else -> return null
            }
            val id = pendingToken(field("id")) ?: return null
            val name = field("name") as? String ?: return null
            val time = field("time") as? String ?: return null
            val truncated = field("truncated") as? Boolean ?: return null
            if (number <= 0 || name.isBlank() || !clock.matches(time) || songs.isEmpty()) return null
            val titles = songs.map { if (it is String && it.isNotBlank()) it else return null }
            return PendingItem(number, id, name, time, titles, truncated)
        }
    }
}

private val tokenFormat = Regex("[0-9a-f]{32}")
internal fun pendingToken(raw: Any?) = (raw as? String)?.takeIf(tokenFormat::matches)

enum class PendingPhase { DISCONNECTED, LOADING, UNSUPPORTED, RETRY, READY }

/** 连接标识只在内存中使用，即使重连后清单令牌相同，也必须重新确认。 */
data class PendingRemoval(val session: Any, val item: PendingItem)

data class PendingSongs(
    val session: Any = Any(),
    val phase: PendingPhase = PendingPhase.DISCONNECTED,
    val items: List<PendingItem> = emptyList(),
    val removing: Set<String> = emptySet(),
) {
    fun contains(choice: PendingRemoval) = choice.session === session && items.any { it == choice.item }
    fun canRemove(choice: PendingRemoval) =
        phase == PendingPhase.READY && choice.item.id !in removing && contains(choice)
}
