package com.example.liveremote.model

/** 电脑回传的点歌榜控制状态。手机不接收评论、观众身份或票数。 */
data class SongVote(
    val stageConnected: Boolean = false,
    val available: Boolean = false,
    val visible: Boolean = false,
    val locked: Boolean = false,
    val round: Int = 0,
    val title: String = "",
    val scheduled: Boolean = false,
    val token: String = "",
    val hint: String = "",
) {
    companion object {
        fun read(field: (String) -> Any?) = SongVote(
            stageConnected = field("connected") == true,
            available = field("available") == true,
            visible = field("visible") == true,
            locked = field("locked") == true,
            round = (field("round") as? Int)?.coerceAtLeast(0) ?: 0,
            title = field("title") as? String ?: "",
            scheduled = field("scheduled") == true,
            token = field("token") as? String ?: "",
            hint = field("hint") as? String ?: "",
        )
    }
}

enum class VoteAction { SHOW, HIDE, LOCK, RESET, SCHEDULE }

/** 空闲时选中的歌直接成为当前曲。后续顺序始终取实际队列，不用榜首推断。 */
val AppState.voteQueueLine: String
    get() {
        val next = queue.joinToString(" → ", limit = 3, truncated = "…") { "《${it.title}》" }
        return "后续队列　" + next.ifEmpty { "暂无其他歌曲" }
    }

/** 按钮和发包共用同一套判断。只对当前看到的那一轮操作，避免旧确认框清掉新票。 */
fun AppState.canControlVote(action: VoteAction, token: String): Boolean {
    val vote = songVote ?: return false
    if (isPhone || !connected || token.isBlank() || vote.token != token) return false
    val started = vote.round > 0
    val canStart = vote.stageConnected && vote.available
    val hasLeader = started && vote.visible && vote.title.isNotBlank()
    return when (action) {
        VoteAction.SHOW -> !vote.visible && (started || canStart)
        VoteAction.HIDE -> vote.visible
        VoteAction.LOCK -> hasLeader && !vote.locked
        VoteAction.RESET -> started && canStart
        VoteAction.SCHEDULE -> hasLeader && vote.locked && !vote.scheduled
    }
}
