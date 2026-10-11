package com.example.liveremote.bgm

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Log

/**
 * 手机直播模式的 BGM 直控(第二步):经系统媒体会话直接控制本机 QQ音乐(有方向 play/pause、上/下一首、读歌名与播放态)。
 * 为什么需要它:实测 QQ音乐 对 `AUDIOFOCUS_LOSS_TRANSIENT` 不理会(2026-10-11 vivo V2408A,焦点栈显示已通知、会话仍 PLAYING),
 * 单靠音频焦点联动不起效,与 PC 端"媒体键不可靠 → 改 SMTC 会话有方向控制"是同一个思路。
 * 前提:用户授「通知使用权」给 [BgmSessionListener];未授权时 [available]=false,UI 给授权入口。
 */
class BgmMediaControl(private val ctx: Context, private val onChanged: () -> Unit) {

    private val msm = ctx.getSystemService(Context.MEDIA_SESSION_SERVICE) as MediaSessionManager
    private val component = ComponentName(ctx, BgmSessionListener::class.java)
    private val main = Handler(Looper.getMainLooper())
    private var controller: MediaController? = null
    private var listening = false

    /** 已授权且找到了目标音乐 App 的会话。 */
    val available: Boolean get() = granted && controller != null
    val playing: Boolean get() = controller?.playbackState?.state == PlaybackState.STATE_PLAYING
    val title: String get() = controller?.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE) ?: ""
    val artist: String get() = controller?.metadata?.getString(MediaMetadata.METADATA_KEY_ARTIST) ?: ""
    val packageName: String get() = controller?.packageName ?: ""

    /** 通知使用权是否已授。 */
    val granted: Boolean get() {
        val flat = Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners") ?: return false
        return flat.split(':').any { ComponentName.unflattenFromString(it) == component }
    }

    private val sessionsListener = MediaSessionManager.OnActiveSessionsChangedListener { list -> pick(list) }
    private val cb = object : MediaController.Callback() {
        override fun onPlaybackStateChanged(state: PlaybackState?) { onChanged() }
        override fun onMetadataChanged(metadata: MediaMetadata?) { onChanged() }
        override fun onSessionDestroyed() { controller = null; refresh() }
    }

    /** 开始监听会话变化并解析一次;未授权时安静返回(后续授权后再调即可)。 */
    fun start() {
        if (!granted) { onChanged(); return }
        try {
            if (!listening) {
                msm.addOnActiveSessionsChangedListener(sessionsListener, component, main)
                listening = true
            }
            refresh()
        } catch (e: SecurityException) {
            Log.w(TAG, "no notification-listener permission: $e")
            onChanged()
        }
    }

    fun stop() {
        if (listening) { try { msm.removeOnActiveSessionsChangedListener(sessionsListener) } catch (_: Exception) {} ; listening = false }
        controller?.unregisterCallback(cb)
        controller = null
    }

    fun refresh() {
        if (!granted) return
        try { pick(msm.getActiveSessions(component)) } catch (e: SecurityException) { Log.w(TAG, "getActiveSessions: $e") }
    }

    private fun pick(list: List<MediaController>?) {
        val l = list ?: emptyList()
        // 优先配置里的音乐 App;都没有就取第一个有播放态的会话(用别的播放器放 BGM 也能联动)
        val target = MUSIC_PACKAGES.firstNotNullOfOrNull { pkg -> l.firstOrNull { it.packageName == pkg } }
            ?: l.firstOrNull { it.playbackState != null && it.packageName != ctx.packageName }
        if (target?.sessionToken != controller?.sessionToken) {
            controller?.unregisterCallback(cb)
            controller = target
            target?.registerCallback(cb, main)
            Log.i(TAG, "session → ${target?.packageName}")
        }
        onChanged()
    }

    /** 若正在播则暂停,返回是否由我们暂停(供停唱后恢复)。 */
    fun pauseIfPlaying(): Boolean {
        val c = controller ?: return false
        if (c.playbackState?.state != PlaybackState.STATE_PLAYING) return false
        c.transportControls.pause(); return true
    }
    fun play() { controller?.transportControls?.play() }
    fun pause() { controller?.transportControls?.pause() }
    fun next() { controller?.transportControls?.skipToNext() }
    fun prev() { controller?.transportControls?.skipToPrevious() }

    /** 打开系统「通知使用权」设置页。 */
    fun openPermissionSettings() {
        val i = Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try { ctx.startActivity(i) } catch (e: Exception) { Log.w(TAG, "open settings failed: $e") }
    }

    companion object {
        private const val TAG = "BgmMediaControl"
        /** 优先识别的音乐 App(QQ音乐 优先,其余备选)。 */
        val MUSIC_PACKAGES = listOf("com.tencent.qqmusic", "com.netease.cloudmusic", "com.kugou.android", "cn.kuwo.player")
    }
}
