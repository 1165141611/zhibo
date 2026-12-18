package com.example.liveremote.model

/** 只同步开关和场控连接状态。礼物内容及飘屏门槛留在电脑。 */
data class GiftFly(val enabled: Boolean, val stageConnected: Boolean, val token: String) {
    companion object {
        fun read(field: (String) -> Any?): GiftFly? {
            val enabled = field("enabled") as? Boolean ?: return null
            val connected = field("connected") as? Boolean ?: return null
            val token = field("token") as? String ?: return null
            return if (token.isBlank()) null else GiftFly(enabled, connected, token)
        }
    }
}

/** 允许进房前预开。明确发送目标状态，防止旧界面或重复点击反转最新设置。 */
fun AppState.canSetGiftFly(enabled: Boolean, token: String): Boolean {
    val fly = giftFly ?: return false
    return !isPhone && connected && token.isNotBlank() && token == fly.token && enabled != fly.enabled
}
