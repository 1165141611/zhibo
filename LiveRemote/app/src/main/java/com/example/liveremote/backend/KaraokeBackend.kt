package com.example.liveremote.backend

import com.example.liveremote.model.AppState
import com.example.liveremote.model.Song
import com.example.liveremote.model.SongLyrics
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * K歌后端抽象:UI/ViewModel 只认这套接口。
 * - [RemoteBackend]:电脑直播模式,WS 连 pc-service 遥控 PC 播放器(原有逻辑整体搬入)。
 * - [LocalBackend]:手机直播模式,本机 LocalEngine 播伴奏 + 本地队列/曲库/歌词。
 *
 * PC 专有指令(声卡场景、窗口显隐、QQ音乐 传输/音量、连接管理)**不进接口**,ViewModel 用
 * `(backend as? RemoteBackend)?.xxx()` 转发,手机模式下相应 UI 直接隐藏。
 */
interface KaraokeBackend {
    val state: StateFlow<AppState>
    val library: StateFlow<List<Song>>
    val lyrics: StateFlow<SongLyrics?>
    val toast: SharedFlow<String>

    fun start()
    fun stop()
    fun refreshLibrary()

    // 队列
    fun enqueue(song: Song): Boolean
    fun removeAt(idx: Int)
    fun playNext()
    fun clearQueue()
    fun moveInQueue(from: Int, to: Int)
    fun moveTop(idx: Int) = moveInQueue(idx, 0)

    // 播放
    fun playPause()
    fun keyDelta(delta: Int)
    fun toggleVocal()
    fun seekDelta(deltaMs: Int)

    /** 当前播放位置(ms)。PC:state.posMs(WS 回推);PHONE:引擎时钟,帧循环里每帧调。 */
    fun positionMs(): Int
}
