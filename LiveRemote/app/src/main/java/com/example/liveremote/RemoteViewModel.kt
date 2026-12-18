package com.example.liveremote

import android.app.Application
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.example.liveremote.audio.LocalEngine
import com.example.liveremote.backend.KaraokeBackend
import com.example.liveremote.backend.LocalBackend
import com.example.liveremote.backend.RemoteBackend
import com.example.liveremote.bgm.BgmFocusLinker
import com.example.liveremote.bgm.BgmAppVolume
import com.example.liveremote.bgm.BgmMediaControl
import com.example.liveremote.ir.IrBlaster
import com.example.liveremote.local.LocalLibrary
import com.example.liveremote.model.AppState
import com.example.liveremote.model.Mode
import com.example.liveremote.model.PendingRemoval
import com.example.liveremote.model.PendingSongs
import com.example.liveremote.model.Song
import com.example.liveremote.model.SongLyrics
import com.example.liveremote.model.VoteAction
import com.example.liveremote.sync.SyncManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.shareIn
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 薄门面 ViewModel:按模式持有一个 [KaraokeBackend](PC=[RemoteBackend] / PHONE=[LocalBackend]),
 * 把 state/library/lyrics/toast 聚合给 UI,指令一行转发;PC 专有指令 `as? RemoteBackend` 转发。
 * 演唱↔BGM 联动的**边沿检测留在这里**(两种模式共用):PC 走 pc-service 有方向 bgm pause/play,
 * PHONE 走 [BgmFocusLinker](音频焦点)。
 */
@OptIn(ExperimentalCoroutinesApi::class)
class RemoteViewModel(app: Application) : AndroidViewModel(app) {

    private val prefs = app.getSharedPreferences("cfg", Application.MODE_PRIVATE)

    private val _mode = MutableStateFlow(readMode())
    /** null = 还没选过模式 → 显示模式选择页。 */
    val mode: StateFlow<Mode?> = _mode.asStateFlow()

    private val _backend = MutableStateFlow<KaraokeBackend?>(null)
    private val backend: KaraokeBackend? get() = _backend.value
    private val remote: RemoteBackend? get() = _backend.value as? RemoteBackend
    private val local: LocalBackend? get() = _backend.value as? LocalBackend

    val state: StateFlow<AppState> = _backend.flatMapLatest { it?.state ?: flowOf(AppState(mode = _mode.value ?: Mode.PC)) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, AppState())
    val library: StateFlow<List<Song>> = _backend.flatMapLatest { it?.library ?: flowOf(emptyList()) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())
    val lyrics: StateFlow<SongLyrics?> = _backend.flatMapLatest { it?.lyrics ?: flowOf(null) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, null)
    val pending = _backend.flatMapLatest { (it as? RemoteBackend)?.pending ?: flowOf(PendingSongs()) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, PendingSongs())

    private val _toast = MutableSharedFlow<String>(extraBufferCapacity = 4)
    val toast = merge(_toast, _backend.flatMapLatest { it?.toast ?: emptyFlow() })
        .shareIn(viewModelScope, SharingStarted.Eagerly)

    val savedIp: String get() = prefs.getString("ip", "") ?: ""

    // 手机直播:本地曲库 + 同步器(与后端无关,设置页随时可用)
    val localLibrary = LocalLibrary(app)
    val sync = SyncManager(localLibrary, viewModelScope)

    /** 同步页「导出歌单」:把上次同步得到的 PC 歌单(勾选次序)歌名一行一个复制到剪贴板;手机只读不改歌单。 */
    fun exportSetlist() {
        viewModelScope.launch {
            val titles = withContext(Dispatchers.IO) { localLibrary.setlistTitles() }
            if (titles.isEmpty()) { toast("歌单为空:先在电脑曲库管理页勾选,再同步一次"); return@launch }
            val cm = getApplication<Application>().getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("歌单", titles.joinToString("\n")))
            toast("已复制 ${titles.size} 首到剪贴板")
        }
    }

    // 手机模式 BGM:媒体会话直控(主)+ 音频焦点(辅)。QQ音乐 不理会焦点 LOSS_TRANSIENT,必须走会话。
    private val bgmControl = BgmMediaControl(app) { pushBgmSession() }
    // vivo 分应用音量(setParameters appMediaVol_<pkg>=0..15):面板滑块 + 开唱渐降/恢复渐升 + 系统侧手动改动回读
    private val bgmAppVol = BgmAppVolume(app, prefs) { pushBgmVolume() }
    private val focusLinker = BgmFocusLinker(app, viewModelScope, bgmControl, bgmAppVol) { held ->
        local?.setBgmHeld(held)
        toast(if (held) "开始演唱 · 已暂停背景音乐" else "演唱停止 · 已恢复背景音乐")
    }
    private fun pushBgmSession() {
        local?.setBgmSession(bgmControl.granted, bgmControl.available, bgmControl.playing, bgmControl.title, bgmControl.artist)
        pushBgmVolume()
    }
    private val bgmPkg: String get() = bgmControl.packageName.ifEmpty { BgmMediaControl.MUSIC_PACKAGES[0] }
    private fun pushBgmVolume() {
        val sup = bgmAppVol.supported
        local?.setBgmAppVolume(sup, if (sup) BgmAppVolume.toPercent(bgmAppVol.get(bgmPkg)) else 0)
    }
    // 声卡红外遥控(手机模式,DBS 二代 NEC 码表 assets/ir_codes.json)
    val ir = IrBlaster(app)
    /** 声卡模式键的互斥保持态("原音"/"唱歌"/""):红外无法回读,只记本 App 最后发出的那个。 */
    private val _irMode = MutableStateFlow("")
    val irMode = _irMode.asStateFlow()
    fun irSend(key: String) {
        android.util.Log.i("IrSend", "key=$key hasKey=${ir.hasKey(key)} available=${ir.available}")
        if (!ir.send(key)) { toast(if (!ir.hasKey(key)) "「$key」还没录码" else "发送失败"); return }
        if (key in IR_MODE_KEYS) _irMode.value = key
    }
    private companion object { val IR_MODE_KEYS = setOf("原音", "唱歌") }

    /** 打开系统「通知使用权」设置(授权后回到 App 自动生效)。 */
    fun openBgmPermission() = bgmControl.openPermissionSettings()
    /** 回到前台时重查授权/会话(用户可能刚去设置里授了权)。 */
    fun onResume() { if (_mode.value == Mode.PHONE) { bgmControl.start(); bgmAppVol.start(); pushBgmSession() } }

    private var prevSinging = false
    private var autoPausedByUs = false
    private var bgmResumeJob: Job? = null   // 停唱后"延迟 2s 恢复 BGM"的待办;又开唱/手动操作则取消

    // 演唱↔BGM 联动总开关(QQ音乐悬浮面板里的"演唱联动"):关掉则开唱/停唱都不碰 QQ音乐。持久化。
    private val _bgmAutoFollow = MutableStateFlow(prefs.getBoolean("bgm_auto_follow", true))
    val bgmAutoFollow = _bgmAutoFollow.asStateFlow()
    fun setBgmAutoFollow(on: Boolean) {
        prefs.edit().putBoolean("bgm_auto_follow", on).apply()
        _bgmAutoFollow.value = on
        if (!on) {                          // 关闭即清场:取消待办恢复,忘掉"是我们暂停的",释放焦点
            bgmResumeJob?.cancel(); bgmResumeJob = null
            autoPausedByUs = false
            focusLinker.disable()
        }
        toast(if (on) "BGM 联动已开启" else "BGM 联动已关闭")
    }

    init { _mode.value?.let { startBackend(it) } }

    private fun readMode(): Mode? = when (prefs.getString("mode", null)) {
        "pc" -> Mode.PC
        "phone" -> Mode.PHONE
        else -> null
    }

    /** 选择/切换模式:停旧后端、起新后端、释放焦点。 */
    fun setMode(m: Mode) {
        if (_mode.value == m && _backend.value != null) return
        prefs.edit().putString("mode", if (m == Mode.PC) "pc" else "phone").apply()
        _backend.value?.stop()
        _backend.value = null
        focusLinker.disable()
        bgmResumeJob?.cancel(); bgmResumeJob = null
        autoPausedByUs = false; prevSinging = false
        _mode.value = m
        startBackend(m)
        toast(if (m == Mode.PC) "已切换到电脑直播模式" else "已切换到手机直播模式")
    }

    private fun startBackend(m: Mode) {
        val b: KaraokeBackend = when (m) {
            Mode.PC -> RemoteBackend(getApplication(), prefs, viewModelScope, ::interlockBgm)
            Mode.PHONE -> LocalBackend(localLibrary, LocalEngine(), viewModelScope, ::interlockBgm)
        }
        _backend.value = b
        b.start()
        if (m == Mode.PHONE) { bgmControl.start(); bgmAppVol.start(); bgmAppVol.restorePrevIfAny(); pushBgmSession(); local?.setIrAvailable(ir.available) }
        else { bgmControl.stop(); bgmAppVol.stop() }
    }

    private fun toast(msg: String) { _toast.tryEmit(msg) }

    // ───────────────────────── 连接(PC)/ 同步主机(PHONE) ─────────────────────────
    fun connect(host: String) {
        val r = remote
        if (r != null) r.connect(host) else prefs.edit().putString("ip", host).apply()
    }
    fun disconnect() { remote?.disconnect() }
    fun currentHost(): String = remote?.currentHost() ?: savedIp
    fun refreshLibrary() { backend?.refreshLibrary() }
    fun syncKaraokeVolFromPhone() { remote?.syncKaraokeVolFromPhone() }
    fun positionMs(): Int = backend?.positionMs() ?: 0

    /** 演唱 ↔ 背景音乐联动:开唱自动暂停 QQ音乐,停唱**留 2 秒缓冲**再自动恢复(仅恢复我们暂停过的)。
     *  PC:全程用有方向的 `bgm pause/play`(服务端幂等);2s 缓冲内又开唱 → 取消恢复。
     *  PHONE:交给 [BgmFocusLinker](抢/放音频焦点,缓冲在 linker 内)。
     *  总开关 bgmAutoFollow 关闭时完全不介入(prevSinging 仍照常跟踪,重新打开不会误触发)。 */
    private fun interlockBgm(s: AppState) {
        val singing = s.hasSong && s.playing
        if (singing == prevSinging) return
        prevSinging = singing
        if (!_bgmAutoFollow.value) return
        if (s.mode == Mode.PHONE) { focusLinker.onSingingChanged(singing); return }
        val r = remote ?: return
        if (singing) {
            val resumePending = bgmResumeJob?.isActive == true
            bgmResumeJob?.cancel(); bgmResumeJob = null
            // 曾在播 / 正待恢复 → 记账"是我们暂停的"(停唱后要恢复);纯用户手动暂停的不记,免得替他恢复。
            if (s.bgmPlaying || resumePending) autoPausedByUs = true
            // ★ 开唱**无条件**发有方向暂停(服务端幂等):即便本地以为已暂停,也可能有一条"刚与开唱擦肩、
            //   已发出的恢复 play"在途,统一压掉最稳,根治"唱着唱着 BGM 自己响"。
            r.bgmPause()
            if (s.bgmPlaying) toast("开始演唱 · 已暂停背景音乐")
        } else {
            if (autoPausedByUs) {
                bgmResumeJob = viewModelScope.launch {
                    delay(2000)                       // 衔接缓冲:停唱 2 秒后 BGM 才渐入
                    // 恢复前二次确认没重新开唱(防 delay 结束与开唱擦肩、cancel 没拦住 → BGM 盖过演唱)
                    if (state.value.hasSong && state.value.playing) return@launch
                    remote?.bgmPlay()
                    autoPausedByUs = false
                    toast("演唱停止 · 已恢复背景音乐")
                }
            }
        }
    }

    // ───────────────────────── K歌指令(两模式共用) ─────────────────────────
    fun enqueue(song: Song): Boolean = backend?.enqueue(song) ?: false
    fun removeAt(idx: Int) { backend?.removeAt(idx) }
    fun playNext() { backend?.playNext() }
    fun clearQueue() { backend?.clearQueue() }
    fun moveInQueue(from: Int, to: Int) { backend?.moveInQueue(from, to) }
    fun moveTop(idx: Int) { backend?.moveTop(idx) }
    fun playPause() { backend?.playPause() }
    fun keyDelta(delta: Int) { backend?.keyDelta(delta) }
    fun toggleVocal() { backend?.toggleVocal() }
    fun seekDelta(deltaMs: Int) { backend?.seekDelta(deltaMs) }
    /** 手机模式:长按调式胶囊把当前调存为这首的默认调。 */
    fun saveKeyAsDefault() { local?.saveKeyAsDefault() }

    // ───────────────────────── 声卡场景(PC) ─────────────────────────
    fun setScene(id: Int) { remote?.setScene(id) }
    fun resetScene() { remote?.resetScene() }

    // ───────────────────────── QQ音乐 BGM(PC) ─────────────────────────
    fun bgmPrev() { if (local != null) bgmControl.prev() else remote?.bgmPrev() }
    fun bgmNext() { if (local != null) bgmControl.next() else remote?.bgmNext() }
    fun bgmToggle() {
        // 手动接管:取消联动的待办恢复、清掉"是我们暂停的"记账,之后由用户说了算;
        // 联动的自动暂停/恢复下个演唱周期照常工作,不会被手动操作永久打断。
        bgmResumeJob?.cancel(); bgmResumeJob = null
        autoPausedByUs = false
        if (local != null) {
            focusLinker.userTookOver()
            if (bgmControl.playing) bgmControl.pause() else bgmControl.play()
        } else remote?.bgmToggle()
    }
    fun setVolume(v: Int) {
        if (local != null) {
            val idx = BgmAppVolume.fromPercent(v)
            bgmAppVol.set(bgmPkg, idx)
            focusLinker.onUserVolume(idx)
            local?.setBgmAppVolume(true, v)     // 乐观更新,ContentObserver 回读会再校正
        } else remote?.setVolume(v)
    }

    // ───────────────────────── 窗口开关(PC) ─────────────────────────
    fun toggleStudio() { remote?.toggleStudio() }
    fun togglePlayerWindow() { remote?.togglePlayerWindow() }
    fun togglePitch() { remote?.togglePitch() }
    fun toggleSetlist() { remote?.toggleSetlist() }
    fun toggleGifts() { remote?.toggleGifts() }
    fun controlSongVote(action: VoteAction, token: String) { remote?.controlSongVote(action, token) }
    fun setGiftFly(enabled: Boolean, token: String) { remote?.setGiftFly(enabled, token) }
    fun removePending(choice: PendingRemoval) { remote?.removePending(choice) }

    override fun onCleared() {
        focusLinker.disable()
        bgmControl.stop()
        bgmAppVol.stop()
        _backend.value?.stop()
    }
}
