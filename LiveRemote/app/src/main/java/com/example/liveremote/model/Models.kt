package com.example.liveremote.model

/** 一首歌(曲库项 / 队列项 / 正在唱)。dur 为格式化时长字符串,曲库项才有。 */
data class Song(
    val mid: String,
    val title: String,
    val artist: String,
    val dur: String = "",
    val plays: Int = 0,      // 点歌次数(pc-service 记录);点歌列表默认按它倒序
)

/** 直播模式:PC=遥控电脑播放器(原有);PHONE=手机本机播放伴奏(2026-10 新增,曲库先从电脑同步)。 */
enum class Mode { PC, PHONE }

/** App 全局状态。PC 模式由 pc-service 的 WS `state` 消息归约;手机模式由本地引擎/队列产生。字段映射见 UI_SPEC.md 第四节。 */
data class AppState(
    val mode: Mode = Mode.PC,
    val connected: Boolean = false,   // PC:WS 已连;PHONE:恒 true(无链路可断,横幅/状态点零改动)
    // —— 正在唱 ——
    val hasSong: Boolean = false,
    val nowMid: String = "",
    val nowTitle: String = "",
    val nowArtist: String = "",
    val playing: Boolean = false,
    val posMs: Int = 0,
    val durMs: Int = 0,
    val key: Int = 0,              // 半音,[-12,12]
    val vocal: Boolean = false,    // true=原唱, false=伴奏
    val kVol: Int = 100,           // 伴奏音量 0-100(手机音量键同步)
    // —— 队列 ——
    val queue: List<Song> = emptyList(),
    val songVote: SongVote? = null,  // 旧版电脑服务和手机直播模式没有评论点歌榜
    val giftFly: GiftFly? = null,    // 绿幕送礼动画的开关，和静态礼物菜单各自独立
    // —— 声卡场景 ——
    val scene: Int = 0,            // 1..5(1聊天/2湿唱/3干唱/4喇叭/5闭麦),0=未知
    val studioMode: String = "midi",
    val studioConnected: Boolean? = null, // 等待电脑首个状态包时禁用操作
    val studioPending: Boolean = false,
    val studioError: String = "",
    val studioOpenChannels: List<Int>? = null, // 1..4，空列表表示四路静音，null 表示未提供
    // —— QQ音乐 BGM ——
    val bgmPlaying: Boolean = true,
    val bgmVol: Int = 50,
    val bgmTitle: String = "",
    val bgmArtist: String = "",
    val bgmPos: Int = 0,           // 秒
    val bgmDur: Int = 0,           // 秒
    val bgmSession: Boolean = false, // 手机模式:已授通知使用权且找到本机音乐 App 会话(可直控)
    val bgmGranted: Boolean = false, // 手机模式:通知使用权已授
    val bgmAppVolume: Boolean = false, // 手机模式:本机支持分应用音量(vivo),BGM 面板显示音量滑块
    val irAvailable: Boolean = false,  // 手机模式:有红外发射器 → 遥控页显示声卡红外面板
    // —— 窗口 ——
    val studioVisible: Boolean = true,
    val playerVisible: Boolean = false,
    val pitchVisible: Boolean = true,   // 音准线显隐(遥控页开关,后端缓存)
    val setlistVisible: Boolean = true, // 顶端滚动歌单显隐(遥控页开关,后端缓存)
    val giftsVisible: Boolean = true,   // 礼物菜单显隐(遥控页开关,后端缓存)
    val libCount: Int = 0,
) {
    val keyLabel: String get() = when {
        key == 0 -> "原调"
        key > 0 -> "+$key"
        else -> "$key"
    }
    val sourceLabel: String get() = if (vocal) "原唱" else "伴奏"
    val isPhone: Boolean get() = mode == Mode.PHONE
    /** 能力标志:声卡场景/遥控页/BGM 传输控制(上下首·音量)都只在 PC 模式有。 */
    val hasScenes: Boolean get() = !isPhone
    val canSwitchScene: Boolean get() = hasScenes && connected && studioConnected == true
    val studioMultiOpen: Boolean get() = (studioOpenChannels?.size ?: 0) > 1 && !studioPending && studioProblem.isBlank()
    val studioProblem: String get() = when {
        !connected -> "未连接电脑"
        studioConnected == null -> "正在获取声卡状态…"
        studioError.isNotBlank() -> studioError
        !studioConnected && studioMode == "vst3" -> "VST3 未连接，请检查电脑端插件设置"
        !studioConnected -> "MIDI 未连接，请检查电脑端发送端口"
        else -> ""
    }
    val hasRemoteTab: Boolean get() = !isPhone || irAvailable
    val hasBgmTransport: Boolean get() = !isPhone || bgmSession
    /** BGM 只读展示行:`歌名 - 歌手  0:43 / 4:27`。 */
    val bgmNowLine: String get() {
        val name = listOf(bgmTitle, bgmArtist).filter { it.isNotBlank() }.joinToString(" - ")
        val t = if (bgmDur > 0) "  ${fmt(bgmPos)} / ${fmt(bgmDur)}" else ""
        return if (name.isBlank() && t.isBlank()) "未在播放" else name + t
    }
}

/** 秒 → m:ss */
fun fmt(sec: Int): String {
    val s = sec.coerceAtLeast(0)
    return "${s / 60}:${(s % 60).toString().padStart(2, '0')}"
}

/** 毫秒 → m:ss */
fun fmtMs(ms: Int): String = fmt(ms / 1000)
