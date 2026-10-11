package com.example.liveremote.bgm

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/**
 * 手机直播模式的 BGM 联动(编排):
 * - **主路径**:经 [BgmMediaControl](系统媒体会话,需通知使用权)有方向地 pause/play 本机 QQ音乐——实测 QQ音乐 不理会
 *   音频焦点的 LOSS_TRANSIENT,所以不能只靠焦点;
 * - **音量渐变**(vivo,[BgmAppVolume] 可用时):开唱 ~0.7 s 渐降到 0 再暂停;停唱**立刻**恢复播放并从 0 用 **2 s 渐入**回原值
 *   (2026-10-11 作者定:不要"空等 2 s 再直接放");渐入途中又开唱 → 中断渐入、从当前音量渐降回 0 再暂停。
 *   无分应用音量的机型退化为:开唱直接暂停,停唱 2 s 后直接播放。
 * - **辅助**:同时申请 `AUDIOFOCUS_GAIN_TRANSIENT`,对遵守焦点规则的其它播放器仍然有效。
 * 只恢复我们暂停过的(QQ音乐 本来没播就全程不碰);用户手动点播放/暂停即接管。
 *
 * 焦点变化监听**故意忽略**:别的 App 抢走焦点时伴奏绝不停——伴奏是主业务。
 */
class BgmFocusLinker(
    ctx: Context,
    private val scope: CoroutineScope,
    private val control: BgmMediaControl,
    private val appVol: BgmAppVolume,
    private val onChanged: (held: Boolean) -> Unit,
) {
    private val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
        .setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                .build(),
        )
        .setWillPauseWhenDucked(false)
        .setOnAudioFocusChangeListener { /* 故意忽略:伴奏绝不因别的 App 抢焦点而停 */ }
        .build()

    private var job: Job? = null              // 当前进行中的渐变序列(压下 / 恢复),二者互斥
    private var pausedByUs = false
    /** 渐降前的分应用音量(恢复目标);-1 = 没做过渐变。 */
    private var prevVol = -1
    private val _held = MutableStateFlow(false)
    /** 当前是否处于"开唱已压住 BGM"状态(含恢复渐入进行中)。 */
    val held = _held.asStateFlow()

    private val pkg: String get() = control.packageName.ifEmpty { BgmMediaControl.MUSIC_PACKAGES[0] }
    private val fadeable: Boolean get() = appVol.supported

    fun onSingingChanged(singing: Boolean) {
        if (singing) suppress() else if (_held.value) resume()
    }

    /** 开唱:(从当前音量)渐降到 0 → 暂停。首次压下时记录原音量;渐入途中被打断则从当前值继续降。 */
    private fun suppress() {
        job?.cancel()
        val first = !_held.value
        if (first) {
            am.requestAudioFocus(req)
            control.refresh()
            _held.value = true
            onChanged(true)
        }
        job = scope.launch {
            val wasPlaying = control.playing
            if (fadeable && wasPlaying) {
                val cur = appVol.get(pkg)
                if (prevVol < 0) { prevVol = cur; appVol.rememberPrev(pkg, prevVol) }
                appVol.fade(pkg, cur, 0, if (first) FADE_OUT_MS else FADE_OUT_MS / 2)
            }
            val p = control.pauseIfPlaying()
            pausedByUs = p || pausedByUs
            Log.i(TAG, "suppress: first=$first session=${control.packageName} wasPlaying=$wasPlaying pausedByUs=$pausedByUs prevVol=$prevVol")
        }
    }

    /** 停唱:立刻播放 + 2 s 渐入回原值(可渐变时);否则 2 s 后直接播放。结束后释放状态。 */
    private fun resume() {
        job?.cancel()
        job = scope.launch {
            val doPlay = pausedByUs
            if (fadeable && doPlay && prevVol >= 0) {
                appVol.set(pkg, 0)
                control.play()
                appVol.fade(pkg, 0, prevVol, FADE_IN_MS)
            } else {
                delay(FADE_IN_MS)                      // 不能渐变:保留 2 s 衔接缓冲再直接播
                if (doPlay) control.play()
                if (prevVol >= 0 && fadeable) appVol.set(pkg, prevVol)
            }
            Log.i(TAG, "resume: play=$doPlay restoreVol=$prevVol")
            finish()
        }
    }

    /** 用户手动操作 BGM 播放/暂停:忘掉"是我们暂停的",之后由用户说了算(下个演唱周期照常联动)。 */
    fun userTookOver() {
        job?.cancel(); job = null
        pausedByUs = false
        if (prevVol >= 0 && fadeable) appVol.set(pkg, prevVol)
        prevVol = -1; appVol.clearPrev()
    }

    /** 用户在压下期间拖了 BGM 音量滑块:更新恢复目标。 */
    fun onUserVolume(v: Int) { if (_held.value && prevVol >= 0) { prevVol = v; appVol.rememberPrev(pkg, v) } }

    /** 立即释放(联动开关关闭 / 切模式 / 退出):不恢复播放,但把音量恢复回去。 */
    fun disable() {
        job?.cancel(); job = null
        if (!_held.value) return
        if (prevVol >= 0 && fadeable) appVol.set(pkg, prevVol)
        Log.i(TAG, "disable: restoreVol=$prevVol")
        finish()
    }

    private fun finish() {
        am.abandonAudioFocusRequest(req)
        pausedByUs = false; prevVol = -1
        appVol.clearPrev()
        _held.value = false
        onChanged(false)
    }

    private companion object {
        const val TAG = "BgmLinker"
        const val FADE_OUT_MS = 700L
        const val FADE_IN_MS = 2000L
    }
}
