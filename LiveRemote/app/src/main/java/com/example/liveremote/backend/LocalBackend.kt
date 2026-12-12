package com.example.liveremote.backend

import android.util.Log
import com.example.liveremote.audio.LocalEngine
import com.example.liveremote.local.LocalLibrary
import com.example.liveremote.model.AppState
import com.example.liveremote.model.Mode
import com.example.liveremote.model.Song
import com.example.liveremote.model.SongLyrics
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 手机直播模式后端:本机 [LocalEngine] 播伴奏 + 本地队列 + [LocalLibrary] 曲库/歌词。
 * 队列语义镜像 pc-service:
 * - 点歌入队;空闲时第一首**载入暂停在 0,不自动开唱**(BGM 顶着,主播手动按播放);
 * - ⏭ 切下一首 = 载入并**播放**;队列空则清空当前;
 * - 唱完 → 下一首**载入暂停**(或清空),与 PC 的 `k_advance_paused` 一致;
 * - 载歌时下发该曲默认调(本地覆盖优先,否则 PC 清单 key)。
 * `connected` 恒 true(无链路可断)。所有引擎调用直通,无乐观锁窗。
 */
class LocalBackend(
    private val lib: LocalLibrary,
    val engine: LocalEngine,
    private val scope: CoroutineScope,
    private val onStateChanged: (AppState) -> Unit,
) : KaraokeBackend {

    private val _state = MutableStateFlow(AppState(mode = Mode.PHONE, connected = true))
    override val state = _state.asStateFlow()
    private val _library = MutableStateFlow<List<Song>>(emptyList())
    override val library = _library.asStateFlow()
    private val _lyrics = MutableStateFlow<SongLyrics?>(null)
    override val lyrics = _lyrics.asStateFlow()
    private val _toast = MutableSharedFlow<String>(extraBufferCapacity = 4)
    override val toast = _toast.asSharedFlow()

    // 注意别叫 queue:publish{} 的接收者 AppState 也有 queue 字段,lambda 里会就近解析成旧状态的队列(2026-10-11 真机踩坑)
    private val pending = ArrayList<Song>()
    private var nowMid: String? = null
    private var loadGen = 0
    private var playingJob: Job? = null

    override fun start() {
        refreshLibrary()
        playingJob = scope.launch {
            engine.playing.collect { p ->
                val s = _state.value
                if (s.playing != p) {
                    val ns = s.copy(playing = p, posMs = if (p) s.posMs else engine.positionMs())
                    _state.value = ns
                    onStateChanged(ns)
                }
            }
        }
        engine.onEnded = { scope.launch(Dispatchers.Main) { advancePaused() } }
    }

    override fun stop() {
        playingJob?.cancel()
        engine.onEnded = null
        engine.release()
    }

    override fun refreshLibrary() {
        scope.launch(Dispatchers.IO) {
            val list = lib.songs()
            withContext(Dispatchers.Main) {
                _library.value = list
                _state.value = _state.value.copy(libCount = list.size)
            }
        }
    }

    private fun toast(msg: String) { _toast.tryEmit(msg) }

    private fun publish(block: AppState.() -> AppState) {
        val ns = _state.value.block()
        _state.value = ns
        onStateChanged(ns)
    }

    // ───────────────────────── 队列 ─────────────────────────
    override fun enqueue(song: Song): Boolean {
        lib.bumpPlays(song.mid)
        _library.value = _library.value.map { if (it.mid == song.mid) it.copy(plays = it.plays + 1) else it }
        pending += song
        publish { copy(queue = pending.toList()) }
        toast("已加入队列")
        if (nowMid == null) loadSong(pending.removeAt(0), autoplay = false)
        return true
    }

    override fun removeAt(idx: Int) {
        if (idx !in pending.indices) return
        pending.removeAt(idx)
        publish { copy(queue = pending.toList()) }
    }

    override fun playNext() {
        if (pending.isNotEmpty()) {
            toast("切下一首")
            loadSong(pending.removeAt(0), autoplay = true)
        } else {
            clearNow()
            toast("已结束本首")
        }
    }

    override fun clearQueue() {
        if (pending.isNotEmpty()) toast("已清空队列")
        pending.clear()
        publish { copy(queue = emptyList()) }
    }

    override fun moveInQueue(from: Int, to: Int) {
        if (from !in pending.indices || to !in pending.indices || from == to) return
        val it = pending.removeAt(from); pending.add(to, it)
        publish { copy(queue = pending.toList()) }
    }

    /** 唱完:下一首载入暂停,或清空(同 PC k_advance_paused)。 */
    private fun advancePaused() {
        if (pending.isNotEmpty()) loadSong(pending.removeAt(0), autoplay = false) else clearNow()
    }

    private fun clearNow() {
        engine.pause()
        nowMid = null
        _lyrics.value = null
        publish { copy(hasSong = false, nowMid = "", nowTitle = "", nowArtist = "", playing = false, posMs = 0, durMs = 0,
            key = 0, vocal = false, queue = pending.toList()) }
    }

    private fun loadSong(song: Song, autoplay: Boolean) {
        val gen = ++loadGen
        nowMid = song.mid
        // 先把队列/歌名推出去,载入(mmap)很快但仍放 IO
        publish { copy(hasSong = true, nowMid = song.mid, nowTitle = song.title, nowArtist = song.artist,
            playing = false, posMs = 0, durMs = 0, vocal = false, queue = pending.toList()) }
        scope.launch(Dispatchers.IO) {
            val acc = lib.accFile(song.mid); val voc = lib.vocalFile(song.mid)
            if (!acc.isFile) {
                withContext(Dispatchers.Main) { if (gen == loadGen) { toast("本地没有这首歌的音频,请先同步曲库"); clearNow() } }
                return@launch
            }
            try {
                engine.load(acc, if (voc.isFile) voc else acc)
            } catch (e: Exception) {
                Log.e(TAG, "load failed", e)
                withContext(Dispatchers.Main) { if (gen == loadGen) { toast("载入失败:${e.message}"); clearNow() } }
                return@launch
            }
            val key = lib.effectiveKey(song.mid)
            engine.setKey(key)
            val lyr = lib.readLyrics(song.mid)
            withContext(Dispatchers.Main) {
                if (gen != loadGen) return@withContext            // 已被更新的载入覆盖
                _lyrics.value = lyr
                publish { copy(durMs = engine.durationMs, key = key, vocal = false, posMs = 0) }
                if (autoplay) engine.play()
            }
        }
    }

    // ───────────────────────── 播放 ─────────────────────────
    override fun playPause() { if (engine.playing.value) engine.pause() else engine.play() }

    override fun keyDelta(delta: Int) {
        val nk = (_state.value.key + delta).coerceIn(-12, 12)
        engine.setKey(nk)
        publish { copy(key = nk) }
    }

    override fun toggleVocal() {
        val nv = !_state.value.vocal
        engine.setVocal(nv)
        publish { copy(vocal = nv) }
    }

    override fun seekDelta(deltaMs: Int) {
        val np = (engine.positionMs() + deltaMs).coerceIn(0, _state.value.durMs.coerceAtLeast(0))
        engine.seekTo(np)
        publish { copy(posMs = np) }
    }

    override fun positionMs(): Int = engine.positionMs()

    /** 把当前调存为这首的默认调(本地覆盖)。 */
    fun saveKeyAsDefault() {
        val mid = nowMid ?: return
        lib.setKeyOverride(mid, _state.value.key)
        toast("已存为这首的默认调 ${_state.value.keyLabel}")
    }

    /** BGM 联动状态映射:握着焦点 = BGM 被我们暂停。 */
    fun setBgmHeld(held: Boolean) { publish { copy(bgmPlaying = !held) } }

    /** 媒体会话回读:本机音乐 App 的播放态/歌名(有会话时以它为准)。 */
    fun setBgmSession(granted: Boolean, available: Boolean, playing: Boolean, title: String, artist: String) {
        publish { copy(bgmGranted = granted, bgmSession = available,
            bgmPlaying = if (available) playing else bgmPlaying,
            bgmTitle = if (available) title else "", bgmArtist = if (available) artist else "") }
    }

    fun setIrAvailable(v: Boolean) { publish { copy(irAvailable = v) } }

    /** 分应用音量回读(vivo):supported + 当前百分比。 */
    fun setBgmAppVolume(supported: Boolean, percent: Int) {
        publish { copy(bgmAppVolume = supported, bgmVol = if (supported) percent else bgmVol) }
    }

    companion object { private const val TAG = "LocalBackend" }
}
