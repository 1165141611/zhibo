package com.example.liveremote.backend

import android.app.Application
import android.content.Context
import android.content.SharedPreferences
import android.media.AudioManager
import com.example.liveremote.model.AppState
import com.example.liveremote.model.GiftFly
import com.example.liveremote.model.Mode
import com.example.liveremote.model.PendingRemoval
import com.example.liveremote.model.Song
import com.example.liveremote.model.SongLyrics
import com.example.liveremote.model.SongVote
import com.example.liveremote.model.VoteAction
import com.example.liveremote.model.canControlVote
import com.example.liveremote.model.canSetGiftFly
import com.example.liveremote.net.RemoteClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * 电脑直播模式后端:原 RemoteViewModel 的主体原样搬入——WS 客户端、`state` 归约、乐观锁窗、
 * 音量同步、歌词拉取、全部 K歌/场景/BGM/窗口指令。BGM 联动的边沿检测留在 ViewModel
 * (两种模式共用),这里只提供有方向的 [bgmPause]/[bgmPlay]。
 */
class RemoteBackend(
    private val app: Application,
    private val prefs: SharedPreferences,
    private val scope: CoroutineScope,
    private val onStateReduced: (AppState) -> Unit,
) : KaraokeBackend {

    private val _state = MutableStateFlow(AppState(mode = Mode.PC))
    override val state = _state.asStateFlow()

    private val _library = MutableStateFlow<List<Song>>(emptyList())
    override val library = _library.asStateFlow()

    private val _toast = MutableSharedFlow<String>(extraBufferCapacity = 4)
    override val toast = _toast.asSharedFlow()

    private val _lyrics = MutableStateFlow<SongLyrics?>(null)
    override val lyrics = _lyrics.asStateFlow()

    val savedIp: String get() = prefs.getString("ip", "") ?: ""

    private var lastLyricMid = ""

    // 乐观更新抑制窗:本地刚改过 调/音源/进度 后,在这段时间内忽略服务端对该字段的回推,
    // 等播放器把新值上报上来再放行。否则"点击瞬间变了→下一帧 500ms 回推旧值→又变回来"的闪动。
    private var keyLockUntil = 0L
    private var vocalLockUntil = 0L
    private var seekLockUntil = 0L
    private var playLockUntil = 0L
    private var volLockUntil = 0L
    private var bgmPlayingLockUntil = 0L   // BGM 播放态乐观锁:发指令后短暂以本地为准,不被服务端回推冲刷
    private val OPT_LOCK_MS = 1200L
    private val BGM_LOCK_MS = 2500L        // BGM 渐变比 K歌 playpause 慢,锁久一点(覆盖服务端渐变+落地)
    private fun now() = System.currentTimeMillis()

    // 刚连上(含断线重连)时,以**后端**的演唱音量为准:把手机媒体音量设成后端值(后端有持久缓存)。
    // 之后音量键/换歌才回到"手机音量 → 后端"的正常方向。
    private var volPullPending = false
    private var skipVolPushOnce = false

    private val client = RemoteClient(
        scope = scope, notify = ::toast,
        onState = { j -> reduce(j) },
        onConn = { ok ->
            clearRemoteStatus(connected = ok)
            if (ok) { volPullPending = true; refreshLibrary() }
        },
    )
    val pending = client.pending
    fun removePending(choice: PendingRemoval) = client.removePending(choice)

    override fun start() { if (savedIp.isNotBlank()) connect(savedIp) }
    override fun stop() { client.disconnect() }

    // ───────────────────────── 连接 ─────────────────────────
    private fun clearRemoteStatus(connected: Boolean) {
        val old = _state.value
        _state.value = old.copy(connected = connected, scene = 0,
            songVote = old.songVote?.let { SongVote() }, // 断线立即清除旧轮次和令牌，保留禁用的操作区
            giftFly = old.giftFly?.copy(stageConnected = false, token = ""),
            studioConnected = null, studioPending = false, studioError = "", studioOpenChannels = null)
    }

    fun connect(host: String) {
        prefs.edit().putString("ip", host).apply()
        clearRemoteStatus(connected = false)
        client.connect(host)
    }

    fun disconnect() = client.disconnect()

    fun currentHost(): String = client.currentHost().ifEmpty { savedIp }

    override fun refreshLibrary() {
        scope.launch(Dispatchers.IO) {
            client.fetchLibrary()?.let { list ->
                // 默认按点歌次数倒序(常点的浮到最前),同次数按歌名升序
                val sorted = list.sortedWith(compareByDescending<Song> { it.plays }.thenBy { it.title })
                withContext(Dispatchers.Main) { _library.value = sorted }
            }
        }
    }

    private fun toast(msg: String) { _toast.tryEmit(msg) }

    // ───────────────────────── 状态归约 ─────────────────────────
    private fun reduce(j: JSONObject) {
        // 连接后的第一帧状态:先把后端演唱音量同步到手机媒体音量(方向:后端 → 手机),
        // 并跳过本帧可能触发的"换歌 push"(否则手机音量档位粗,会把后端精确值覆盖成近似值)。
        if (volPullPending && j.has("k_vol")) {
            volPullPending = false
            skipVolPushOnce = true
            applyBackendVolToPhone(j.optInt("k_vol", 100))
        }
        val now = j.optJSONObject("now")
        val hasSong = now != null
        val queueArr = j.optJSONArray("queue")
        val queue = if (queueArr == null) emptyList() else
            (0 until queueArr.length()).map {
                val s = queueArr.getJSONObject(it)
                Song(s.optString("mid"), s.optString("title"), s.optString("artist"))
            }
        val old = _state.value
        // 旧服务没有 studio_* 字段，仍可通过 MIDI 切换场景。
        val vst3 = j.optString("studio_mode") == "vst3"
        val studioMode = if (vst3) "vst3" else "midi"
        val studioConnected = j.opt("studio_connected") == true || (!vst3 && !j.has("studio_connected"))
        // 四路静音状态必须完整。旧版或缺项时沿用 scene，不把未知通道当成已开启。
        val muted = if (vst3 && studioConnected) j.optJSONArray("studio_muted") else null
        val openChannels = muted?.takeIf { m -> m.length() == 4 && (0..3).all { m.opt(it) is Boolean } }
            ?.let { m -> (1..4).filter { !m.getBoolean(it - 1) } }
        val ns = old.copy(
            mode = Mode.PC,
            hasSong = hasSong,
            nowMid = now?.optString("mid") ?: j.optString("k_mid", ""),
            nowTitle = now?.optString("title") ?: j.optString("k_title", ""),
            nowArtist = now?.optString("artist") ?: j.optString("k_artist", ""),
            playing = if (now() < playLockUntil) old.playing else j.optBoolean("k_playing", old.playing),
            posMs = if (now() < seekLockUntil) old.posMs else j.optInt("k_pos", old.posMs),
            durMs = j.optInt("k_dur", old.durMs),
            key = if (now() < keyLockUntil) old.key else j.optInt("k_key", old.key),
            vocal = if (now() < vocalLockUntil) old.vocal else j.optBoolean("k_vocal", old.vocal),
            kVol = if (now() < volLockUntil) old.kVol else j.optInt("k_vol", old.kVol),
            queue = queue,
            songVote = j.optJSONObject("song_vote")?.let { SongVote.read(it::opt) },
            giftFly = j.optJSONObject("gift_fly")?.let { GiftFly.read(it::opt) },
            studioMode = studioMode,
            studioConnected = studioConnected,
            studioOpenChannels = openChannels,
            studioPending = vst3 && studioConnected && j.optBoolean("studio_pending", false),
            studioError = if (!j.isNull("studio_error")) j.optString("studio_error") else "",
            scene = when {
                !studioConnected -> 0
                !j.has("scene") && old.studioMode == studioMode -> old.scene
                else -> j.optInt("scene", 0) // null 表示没有选中场景
            },
            bgmPlaying = if (now() < bgmPlayingLockUntil) old.bgmPlaying else j.optBoolean("bgm_playing", old.bgmPlaying),
            bgmVol = if (j.has("bgm_vol") && !j.isNull("bgm_vol")) j.optInt("bgm_vol") else old.bgmVol,
            bgmTitle = j.optString("bgm_title", old.bgmTitle),
            bgmArtist = j.optString("bgm_artist", old.bgmArtist),
            bgmPos = j.optInt("bgm_pos", old.bgmPos),
            bgmDur = j.optInt("bgm_dur", old.bgmDur),
            studioVisible = j.optBoolean("studio_visible", old.studioVisible),
            playerVisible = j.optBoolean("player_visible", old.playerVisible),
            pitchVisible = j.optBoolean("pitch_visible", old.pitchVisible),
            setlistVisible = j.optBoolean("setlist_visible", old.setlistVisible),
            giftsVisible = j.optBoolean("gifts_visible", old.giftsVisible),
            libCount = j.optInt("lib_count", old.libCount),
        )
        _state.value = ns
        onStateReduced(ns)
        maybeFetchLyrics(ns.nowMid)
        // 换歌开唱时,把手机当前媒体音量百分比同步给伴奏(之后音量键的每次增减也会同步);
        // 连接首帧刚做过"后端 → 手机"同步,本帧跳过 push。
        if (ns.hasSong && ns.nowMid.isNotBlank() && ns.nowMid != old.nowMid && !skipVolPushOnce) {
            syncKaraokeVolFromPhone()
        }
        skipVolPushOnce = false
    }

    /** 把后端演唱音量百分比设为手机媒体音量(静默,不弹系统音量条)。 */
    private fun applyBackendVolToPhone(pct: Int) {
        try {
            val am = app.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
            val target = ((pct.coerceIn(0, 100) * max + 50) / 100).coerceIn(0, max)
            am.setStreamVolume(AudioManager.STREAM_MUSIC, target, 0)
        } catch (_: Exception) { }   // 个别机型免打扰/权限限制时忽略,不影响其它功能
    }

    /** 读手机媒体音量(STREAM_MUSIC)的百分比。 */
    private fun phoneVolPercent(): Int {
        val am = app.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
        val cur = am.getStreamVolume(AudioManager.STREAM_MUSIC)
        return if (max > 0) (cur * 100 / max).coerceIn(0, 100) else 100
    }

    /** 把手机媒体音量百分比同步为伴奏音量(音量键按下 / 开唱时调用)。 */
    fun syncKaraokeVolFromPhone() {
        val pct = phoneVolPercent()
        volLockUntil = now() + OPT_LOCK_MS
        _state.value = _state.value.copy(kVol = pct)
        client.send("cmd" to "kvol", "value" to pct)
    }

    /** 正在唱的歌切换时,拉它的卡拉OK数据(逐字+音高)供演唱页渲染。 */
    private fun maybeFetchLyrics(mid: String) {
        if (mid == lastLyricMid) return
        lastLyricMid = mid
        if (mid.isBlank()) { _lyrics.value = null; return }
        scope.launch(Dispatchers.IO) {
            val data = client.fetchKaraoke(mid)
            withContext(Dispatchers.Main) {
                if (lastLyricMid == mid) _lyrics.value = data
            }
        }
    }

    // ───────────────────────── BGM 联动用的有方向指令 ─────────────────────────
    /** 开唱:无条件发有方向暂停(服务端幂等),乐观锁定按钮态不被回推冲刷。 */
    fun bgmPause() {
        bgmPlayingLockUntil = now() + BGM_LOCK_MS
        _state.value = _state.value.copy(bgmPlaying = false)
        client.send("cmd" to "bgm", "action" to "pause")
    }

    fun bgmPlay() {
        bgmPlayingLockUntil = now() + BGM_LOCK_MS
        _state.value = _state.value.copy(bgmPlaying = true)
        client.send("cmd" to "bgm", "action" to "play")
    }

    // ───────────────────────── K歌指令 ─────────────────────────
    override fun enqueue(song: Song): Boolean {
        if (!client.send("cmd" to "kqueue_add", "mid" to song.mid)) {
            toast("与电脑断开，点歌未发送")
            return false
        }
        // 服务端收到即把该曲"点歌次数"+1;本地同步 +1 让抽屉里的次数即时更新,
        // 但**不重排**(重排会让正在浏览的列表行跳动),新顺序等下次打开抽屉重拉时生效。
        _library.value = _library.value.map {
            if (it.mid == song.mid) it.copy(plays = it.plays + 1) else it
        }
        toast("点歌请求已发送")
        return true
    }
    override fun removeAt(idx: Int) {
        if (!client.send("cmd" to "kqueue_remove", "idx" to idx)) {
            toast("与电脑断开，移除请求未发送")
            return
        }
        // 乐观移除,避免等服务端回推的空窗
        _state.value = _state.value.copy(queue = _state.value.queue.filterIndexed { i, _ -> i != idx })
    }
    override fun playNext() {
        val hasNext = _state.value.queue.isNotEmpty()
        if (client.send("cmd" to "kqueue_next")) {
            toast(if (hasNext) "切歌请求已发送" else "结束请求已发送")
        } else {
            toast("与电脑断开，请求未发送")
        }
    }
    override fun clearQueue() {
        if (_state.value.queue.isEmpty()) return
        toast(if (client.send("cmd" to "kqueue_clear")) "清空请求已发送" else "与电脑断开，清空请求未发送")
    }
    /** 队列重排(长按拖动 / 置顶)。后端 kqueue_move{from,to} 原子重排;本地乐观更新保证顺滑。 */
    override fun moveInQueue(from: Int, to: Int) {
        val q = _state.value.queue.toMutableList()
        if (from !in q.indices || to !in q.indices || from == to) return
        if (!client.send("cmd" to "kqueue_move", "from" to from, "to" to to)) {
            toast("与电脑断开，重排请求未发送")
            return
        }
        val it = q.removeAt(from); q.add(to, it)
        _state.value = _state.value.copy(queue = q)
    }
    override fun playPause() {
        playLockUntil = now() + OPT_LOCK_MS
        _state.value = _state.value.copy(playing = !_state.value.playing)   // 乐观,按钮立即切换
        client.send("cmd" to "kplaypause")
    }
    override fun keyDelta(delta: Int) {
        val nk = (_state.value.key + delta).coerceIn(-12, 12)
        keyLockUntil = now() + OPT_LOCK_MS                   // 抑制回推,防闪动
        _state.value = _state.value.copy(key = nk)          // 乐观,立即显示新调
        client.send("cmd" to "kkey", "semi" to nk)
    }
    override fun toggleVocal() {
        val nv = !_state.value.vocal
        vocalLockUntil = now() + OPT_LOCK_MS
        _state.value = _state.value.copy(vocal = nv)
        client.send("cmd" to "kvocal", "on" to nv)
    }
    override fun seekDelta(deltaMs: Int) {
        val np = (_state.value.posMs + deltaMs).coerceIn(0, _state.value.durMs.coerceAtLeast(0))
        seekLockUntil = now() + OPT_LOCK_MS
        _state.value = _state.value.copy(posMs = np)
        client.send("cmd" to "kseek", "ms" to np)
    }
    override fun positionMs(): Int = _state.value.posMs

    // ───────────────────────── 声卡场景 ─────────────────────────
    fun setScene(id: Int) {
        if (!_state.value.canSwitchScene || id !in 1..5) return
        if (!client.send("cmd" to "scene", "id" to id)) toast("场景指令未发送，请检查电脑连接")
    }
    fun resetScene() {
        val st = _state.value
        if (st.studioMode != "midi" || !st.canSwitchScene) return
        toast(if (client.send("cmd" to "reset_scene")) "已发送归位请求" else "归位请求未发送，请检查电脑连接")
    }

    // ───────────────────────── QQ音乐 BGM ─────────────────────────
    fun bgmPrev() = Unit.also { client.send("cmd" to "bgm", "action" to "prev") }
    fun bgmNext() = Unit.also { client.send("cmd" to "bgm", "action" to "next") }
    /** 手动接管(方向由本地意图决定):ViewModel 已先清掉联动记账。 */
    fun bgmToggle() {
        val desired = !_state.value.bgmPlaying
        bgmPlayingLockUntil = now() + BGM_LOCK_MS
        _state.value = _state.value.copy(bgmPlaying = desired)
        client.send("cmd" to "bgm", "action" to if (desired) "play" else "pause")
    }
    fun setVolume(v: Int) {
        _state.value = _state.value.copy(bgmVol = v)
        client.send("cmd" to "bgm_vol", "value" to v)
    }

    fun controlSongVote(action: VoteAction, token: String) {
        val st = _state.value
        if (!st.canControlVote(action, token)) {
            toast(if (st.connected) "点歌榜状态已变化，请重试" else "与电脑断开，操作未发送")
            return
        }
        if (!client.send("cmd" to "song_vote", "action" to action.name.lowercase(), "token" to token)) {
            toast("点歌榜操作未发送，请检查电脑连接")
        }
    }

    fun setGiftFly(enabled: Boolean, token: String) {
        val st = _state.value
        if (!st.canSetGiftFly(enabled, token)) {
            toast(if (st.connected) "送礼飘屏状态已变化，请重试" else "与电脑断开，操作未发送")
            return
        }
        if (!client.send("cmd" to "gift_fly", "enabled" to enabled, "token" to token)) {
            toast("送礼飘屏操作未发送，请检查电脑连接")
        }
    }

    // ───────────────────────── 窗口开关 ─────────────────────────
    fun toggleStudio() = Unit.also { client.send("cmd" to "studio_toggle") }
    fun togglePlayerWindow() = Unit.also { client.send("cmd" to "player_toggle") }
    fun togglePitch() = Unit.also { client.send("cmd" to "pitch_toggle") }
    fun toggleSetlist() = Unit.also { client.send("cmd" to "setlist_toggle") }
    fun toggleGifts() = Unit.also { client.send("cmd" to "gifts_toggle") }
}
