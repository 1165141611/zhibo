package com.example.liveremote

import android.media.AudioManager
import android.os.Bundle
import android.view.KeyEvent
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.windowInsetsTopHeight
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.example.liveremote.model.Mode
import com.example.liveremote.ui.components.BgmFabOverlay
import com.example.liveremote.ui.components.TabPendingIcon
import com.example.liveremote.ui.components.TabQueueIcon
import com.example.liveremote.ui.components.TabRemoteIcon
import com.example.liveremote.ui.components.TabSingIcon
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.components.rememberEnginePlayhead
import com.example.liveremote.ui.components.rememberPlayhead
import com.example.liveremote.ui.screens.ModeSelectScreen
import com.example.liveremote.ui.screens.PendingScreen
import com.example.liveremote.ui.screens.PickerSheet
import com.example.liveremote.ui.screens.QueueScreen
import com.example.liveremote.ui.screens.RemoteScreen
import com.example.liveremote.ui.screens.SettingsScreen
import com.example.liveremote.ui.screens.SingScreen
import com.example.liveremote.ui.screens.SyncScreen
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F
import com.example.liveremote.ui.theme.LiveRemoteTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

class MainActivity : ComponentActivity() {
    private val vm: RemoteViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()   // 自绘状态栏/导航栏区域,由 Compose 用 WindowInsets 留白
        volumeControlStream = AudioManager.STREAM_MUSIC   // 音量键默认调媒体流(手机模式=本机伴奏)
        setContent {
            LiveRemoteTheme {
                val mode by vm.mode.collectAsStateWithLifecycle()
                if (mode == null) ModeSelectScreen(onPick = vm::setMode) else App(vm)
            }
        }
        maybeRunEngineSelfTest(intent)
    }

    override fun onResume() {
        super.onResume()
        vm.onResume()   // 手机模式:回前台重查「通知使用权」与音乐 App 会话(用户可能刚去设置里授了权)
    }

    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        maybeRunEngineSelfTest(intent)
    }

    /** adb 触发的本地引擎无头自测(见 EngineSelfTest),仅 debug 包生效。 */
    private fun maybeRunEngineSelfTest(intent: android.content.Intent?) {
        if (!BuildConfig.DEBUG) return
        if (intent?.action == com.example.liveremote.audio.EngineSelfTest.ACTION_IR) {
            com.example.liveremote.audio.EngineSelfTest.irProbe(this, intent.getStringExtra("tx")); return
        }
        if (intent?.action == com.example.liveremote.audio.EngineSelfTest.ACTION_PARAM) {
            com.example.liveremote.audio.EngineSelfTest.param(this, intent.getStringExtra("set"), intent.getStringExtra("get"))
            return
        }
        if (intent?.action != com.example.liveremote.audio.EngineSelfTest.ACTION) return
        com.example.liveremote.audio.EngineSelfTest.run(
            this,
            intent.getStringExtra("dir") ?: "test",
            intent.getIntExtra("key", 0),
            intent.getIntExtra("secs", 60),
        )
    }

    /**
     * 音量键 → 伴奏音量(PC 模式):唱歌时(已连接且有当前曲)按键先正常调手机媒体音量(弹系统音量条),
     * 再把新的百分比经 WS 同步给电脑播放器,伴奏音量始终 = 手机媒体音量百分比。
     * 手机模式不拦截:媒体音量本身就是本机伴奏的音量(引擎增益固定 1.0)。
     */
    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (keyCode == KeyEvent.KEYCODE_VOLUME_UP || keyCode == KeyEvent.KEYCODE_VOLUME_DOWN) {
            val st = vm.state.value
            if (st.mode == Mode.PC && st.connected && st.hasSong) {
                val am = getSystemService(AUDIO_SERVICE) as AudioManager
                am.adjustStreamVolume(
                    AudioManager.STREAM_MUSIC,
                    if (keyCode == KeyEvent.KEYCODE_VOLUME_UP) AudioManager.ADJUST_RAISE else AudioManager.ADJUST_LOWER,
                    AudioManager.FLAG_SHOW_UI,
                )
                vm.syncKaraokeVolFromPhone()
                return true
            }
        }
        return super.onKeyDown(keyCode, event)
    }
}

@Composable
private fun App(vm: RemoteViewModel) {
    val st by vm.state.collectAsStateWithLifecycle()
    val pending by vm.pending.collectAsStateWithLifecycle()
    val library by vm.library.collectAsStateWithLifecycle()
    val lyrics by vm.lyrics.collectAsStateWithLifecycle()
    val bgmAutoFollow by vm.bgmAutoFollow.collectAsStateWithLifecycle()
    val sync by vm.sync.progress.collectAsStateWithLifecycle()
    val irMode by vm.irMode.collectAsStateWithLifecycle()

    var tab by rememberSaveable { mutableStateOf("sing") }
    var showSettings by remember { mutableStateOf(false) }
    var showSync by remember { mutableStateOf(false) }
    var pickerOpen by remember { mutableStateOf(false) }
    if ((!st.hasRemoteTab && tab == "remote") || (st.isPhone && tab == "pending")) tab = "sing"

    // Toast
    var toastMsg by remember { mutableStateOf<String?>(null) }
    var toastSeq by remember { mutableIntStateOf(0) }
    LaunchedEffectCollectToast(vm) { toastMsg = it; toastSeq++ }
    if (toastMsg != null) {
        LaunchedEffect(toastSeq) { delay(1600); toastMsg = null }
    }

    // 有歌在台上 / 同步中 → 保持亮屏(手机模式伴奏就靠这台手机,别让它熄屏)
    KeepScreenOn(st.hasSong || sync.running)

    // 返回键:浮层(同步/设置/点歌抽屉)开着先关浮层;否则两次返回才退出(2s 内第二次生效),防误触退到桌面。
    val activity = LocalContext.current as? ComponentActivity
    var lastBackAt by remember { mutableLongStateOf(0L) }
    BackHandler {
        when {
            showSync -> showSync = false
            showSettings -> showSettings = false
            pickerOpen -> pickerOpen = false
            else -> {
                val now = System.currentTimeMillis()
                if (now - lastBackAt < 2000L) {
                    activity?.finish()
                } else {
                    lastBackAt = now
                    toastMsg = "再按一次退出程序"; toastSeq++
                }
            }
        }
    }

    // 播放头:PC 模式=电脑播放器时钟经 WS ~500ms 回推 + 本地帧驱动插值驯化;
    // 手机模式=本机引擎时钟,每帧直读。两者都只在绘制作用域读取(性能红线),切模式时重建。
    val playhead = key(st.mode) {
        if (st.isPhone) rememberEnginePlayhead(vm::positionMs, st.posMs, st.playing, st.durMs)
        else rememberPlayhead(st.posMs, st.playing, st.durMs)
    }

    val goPick = { pickerOpen = true }

    Box(Modifier.fillMaxSize().background(C.Bg)) {
        Column(Modifier.fillMaxSize().then(if (pickerOpen) Modifier.clearAndSetSemantics { } else Modifier)) {
            // 状态栏留白(不与系统时间/电量重叠)
            Spacer(Modifier.fillMaxWidth().windowInsetsTopHeight(WindowInsets.statusBars))
            AnimatedVisibility(!st.isPhone && !st.connected) { DisconnectedBanner() }
            Box(Modifier.weight(1f).fillMaxWidth()) {
                when (tab) {
                    "sing" -> SingScreen(
                        st = st, playhead = playhead, lyrics = lyrics,
                        onOpenSettings = { showSettings = true },
                        onScene = vm::setScene, onKeyDelta = vm::keyDelta, onSeek = vm::seekDelta,
                        onPlayPause = vm::playPause, onToggleSource = vm::toggleVocal, onGoPick = goPick,
                        onSaveKey = if (st.isPhone) vm::saveKeyAsDefault else null,
                        irMode = irMode, onIr = if (st.isPhone) vm::irSend else null,
                    )
                    "queue" -> QueueScreen(
                        st = st, playhead = playhead, onOpenPicker = goPick, onSkipNext = vm::playNext,
                        onClear = vm::clearQueue, onRemove = vm::removeAt, onMove = vm::moveInQueue,
                        onMoveTop = vm::moveTop, onOpenSettings = { showSettings = true },
                    )
                    "pending" -> PendingScreen(
                        pending = pending, connected = st.connected, onRemove = vm::removePending,
                        onOpenSettings = { showSettings = true },
                    )
                    "remote" -> RemoteScreen(
                        st = st, host = vm.currentHost(),
                        onReset = vm::resetScene,
                        onStudio = vm::toggleStudio, onPlayerWin = vm::togglePlayerWindow,
                        onPitch = vm::togglePitch, onSetlist = vm::toggleSetlist,
                        onGifts = vm::toggleGifts,
                        onSongVote = vm::controlSongVote,
                        onGiftFly = vm::setGiftFly,
                        onOpenSettings = { showSettings = true },
                        irGroups = vm.ir.groups, irEnabled = vm.ir.keyNames, irMode = irMode, onIr = vm::irSend,
                    )
                }
            }
            TabBar(tab, showRemote = st.hasRemoteTab,
                pendingCount = if (st.isPhone) null else if (st.connected) pending.items.size else 0) { tab = it }
        }

        // 悬浮 QQ音乐(除设置/抽屉外常驻,含遥控页)。手机模式 compact:只剩联动开关(QQ音乐 在本机,走音频焦点)
        if (!showSettings && !pickerOpen && !showSync) {
            BgmFabOverlay(st, bgmAutoFollow, vm::bgmPrev, vm::bgmToggle, vm::bgmNext, vm::setVolume, vm::setBgmAutoFollow,
                compact = st.isPhone, onGrant = vm::openBgmPermission)
        }

        // 点歌抽屉。每次打开重拉曲库:点歌次数随点随涨,只在连接时拉一次的话
        // 本场点过的歌次数/排序都是旧的,看着就"没按次数倒序"。
        if (pickerOpen) {
            LaunchedEffect(Unit) { vm.refreshLibrary() }
            PickerSheet(
                library = library, connected = st.connected, isPhone = st.isPhone,
                onAdd = vm::enqueue, onClose = { pickerOpen = false },
            )
        }

        // 设置(全屏覆盖)
        if (showSettings) {
            SettingsScreen(
                host = vm.currentHost(), connected = st.connected, mode = st.mode, localCount = library.size,
                onClose = { showSettings = false },
                onConnect = { vm.connect(it); if (!st.isPhone) showSettings = false }, onDisconnect = vm::disconnect,
                onSetMode = { vm.setMode(it) },
                onOpenSync = { showSync = true },
            )
        }

        // 曲库同步(全屏覆盖,手机模式)
        if (showSync) {
            // 歌单勾选数:同步结束/曲库变化时在 IO 线程重扫 meta.json
            val setlistCount by produceState(0, sync.phase, library) {
                value = withContext(Dispatchers.IO) { vm.localLibrary.setlistTitles().size }
            }
            SyncScreen(
                p = sync, host = vm.currentHost(), localCount = library.size, freeBytes = vm.localLibrary.freeBytes(),
                setlistCount = setlistCount,
                onStart = { vm.sync.start(vm.currentHost()) }, onCancel = vm.sync::cancel,
                onExportSetlist = vm::exportSetlist,
                onDeleteRemoved = { vm.sync.deleteRemoved(); vm.refreshLibrary() },
                onClose = { showSync = false; vm.refreshLibrary() },
            )
        }

        // Toast:放在 Box 最后画,压在设置/同步/抽屉等全屏覆盖层之上(2026-10-20:原先画在覆盖层之前,
        // 同步页「导出歌单」的"已复制"提示被同步页盖住看不见)
        toastMsg?.let { msg ->
            Box(Modifier.fillMaxSize().padding(bottom = 150.dp), contentAlignment = Alignment.BottomCenter) {
                Box(
                    Modifier.clip(RoundedCornerShape(22.dp)).background(Color(0xFF1C1F27).copy(alpha = 0.96f))
                        .padding(horizontal = 18.dp, vertical = 10.dp),
                ) { Text(msg, color = C.Text, fontSize = F.sub) }
            }
        }
    }
}

/** 条件常亮:加/清 FLAG_KEEP_SCREEN_ON。 */
@Composable
private fun KeepScreenOn(on: Boolean) {
    val activity = LocalContext.current as? ComponentActivity
    DisposableEffect(on, activity) {
        val w = activity?.window
        if (on) w?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else w?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        onDispose { w?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }
    }
}

@Composable
private fun LaunchedEffectCollectToast(vm: RemoteViewModel, onMsg: (String) -> Unit) {
    LaunchedEffect(Unit) { vm.toast.collect { onMsg(it) } }
}

@Composable
private fun DisconnectedBanner() {
    Row(
        Modifier.fillMaxWidth().background(C.DisconnBannerBg).padding(vertical = 8.dp, horizontal = 12.dp),
        horizontalArrangement = androidx.compose.foundation.layout.Arrangement.Center,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("与电脑断开,重连中…", color = C.DisconnBannerFg, fontSize = F.sub, fontWeight = FontWeight.Medium)
    }
}

@Composable
private fun TabBar(current: String, showRemote: Boolean, pendingCount: Int?, onTab: (String) -> Unit) {
    Row(
        Modifier.fillMaxWidth().background(C.TabBar).navigationBarsPadding().padding(top = 7.dp, bottom = 4.dp),
    ) {
        TabItem("sing", "演唱", current, onTab) { c, s -> TabSingIcon(c, s) }
        TabItem("queue", "队列", current, onTab) { c, s -> TabQueueIcon(c, s) }
        if (pendingCount != null) {
            TabItem("pending", "待唱", current, onTab, badge = pendingCount) { c, s -> TabPendingIcon(c, s) }
        }
        if (showRemote) TabItem("remote", "遥控", current, onTab) { c, s -> TabRemoteIcon(c, s) }
    }
}

@Composable
private fun androidx.compose.foundation.layout.RowScope.TabItem(
    key: String, label: String, current: String, onTab: (String) -> Unit,
    badge: Int = 0,
    icon: @Composable (Color, androidx.compose.ui.unit.Dp) -> Unit,
) {
    val active = key == current
    val color = if (active) C.Accent else C.TabIdle
    Column(
        Modifier.weight(1f).noRippleClick { onTab(key) }.padding(vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Box(Modifier.fillMaxWidth().height(25.dp), contentAlignment = Alignment.Center) {
            icon(color, 25.dp)
            if (badge > 0) {
                Box(
                    Modifier.align(Alignment.TopCenter).offset(x = 18.dp, y = (-6).dp)
                        .defaultMinSize(minWidth = 18.dp, minHeight = 18.dp)
                        .clip(RoundedCornerShape(16.dp)).background(Color(0xFFD72A43))
                        .clearAndSetSemantics { contentDescription = "${badge}份" }
                        .padding(horizontal = 4.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(badge.toString(), color = Color.White, fontSize = F.tiny, lineHeight = 13.sp,
                        fontWeight = FontWeight.Bold, maxLines = 1)
                }
            }
        }
        Text(label, color = color, fontSize = F.tiny, fontWeight = if (active) FontWeight.Bold else FontWeight.Normal,
            textAlign = TextAlign.Center, modifier = Modifier.padding(top = 4.dp))
    }
}
