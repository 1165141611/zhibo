package com.example.liveremote.bgm

import android.content.Context
import android.content.SharedPreferences
import android.database.ContentObserver
import android.media.AudioManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Log
import kotlinx.coroutines.delay
import kotlin.math.roundToInt

/**
 * vivo 分应用媒体音量(手机直播模式 BGM 音量联动,对应 PC 端 pycaw 调 QQ音乐 进程音量)。
 *
 * 真机逆向(vivo V2408A / OriginOS,2026-10-11):系统音量面板 `SystemUIPlugin` 的 `VivoVolumeDialogImpl` 就是用
 * 公开 API `AudioManager.setParameters("appMediaVol_<包名>=<0..15>")` 下发的,`vivo-media.jar` 的
 * `VivoAudioVolumePolicy.setMediaVolumeForApp` 接收并持久化到 `Settings.System.app_individual_mediavol_saved_string`
 * (格式 `VIVO_MEDIA_VOL_INDIVIDUAL:pkg=v;pkg=v;…`)。普通 App 只需 `MODIFY_AUDIO_SETTINGS`(普通权限)。
 * 读回:`getParameters` 对这些键返回空(面板走隐藏方法),故**读系统设置字串**;未出现的包 = 默认满格 15。
 * 注意:直接写该设置字串**不**生效(只是持久化),必须走 setParameters。系统面板滑块不随我们的写入联动(只影响声音)。
 * 非 vivo / 功能关闭时 [supported]=false,UI 不显示音量滑块。
 */
class BgmAppVolume(private val ctx: Context, private val prefs: SharedPreferences, private val onChanged: () -> Unit) {
    private val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val main = Handler(Looper.getMainLooper())
    private var observing = false

    val supported: Boolean get() = try {
        Build.MANUFACTURER.equals("vivo", ignoreCase = true) &&
            Settings.System.getInt(ctx.contentResolver, KEY_ENABLED, 0) == 1
    } catch (_: Exception) { false }

    /** 当前分应用音量 0..15(未单独设置过 = 15)。 */
    fun get(pkg: String): Int {
        val s = Settings.System.getString(ctx.contentResolver, KEY_SAVED) ?: return MAX
        val m = Regex(Regex.escape(pkg) + "=(-?\\d+)").find(s) ?: return MAX
        return m.groupValues[1].toInt().coerceIn(0, MAX)
    }

    private var lastSent = ""
    fun set(pkg: String, v: Int) {
        val cmd = "appMediaVol_$pkg=${v.coerceIn(0, MAX)}"
        if (cmd == lastSent) return            // 滑块拖动按百分比回调,同一档去重
        lastSent = cmd
        am.setParameters(cmd)
        Log.d(TAG, cmd)
    }

    /** 线性渐变(约 [ms] 毫秒,100 ms 一步);协程内调用,可被取消。 */
    suspend fun fade(pkg: String, from: Int, to: Int, ms: Long = 700) {
        if (from == to) { set(pkg, to); return }
        val steps = (ms / 100).toInt().coerceAtLeast(1)
        for (i in 1..steps) {
            set(pkg, (from + (to - from) * i / steps.toFloat()).roundToInt())
            if (i < steps) delay(100)
        }
    }

    private val observer = object : ContentObserver(main) {
        override fun onChange(selfChange: Boolean) { onChanged() }
    }

    fun start() {
        if (observing || !supported) return
        try {
            ctx.contentResolver.registerContentObserver(Settings.System.getUriFor(KEY_SAVED), false, observer)
            observing = true
        } catch (e: Exception) { Log.w(TAG, "observe failed: $e") }
    }

    fun stop() {
        if (observing) { try { ctx.contentResolver.unregisterContentObserver(observer) } catch (_: Exception) {}; observing = false }
    }

    // —— 渐降前的原音量兜底:万一 App 在演唱中被杀,下次启动把 BGM 音量恢复回去,别让 QQ音乐 一直静音 ——
    fun rememberPrev(pkg: String, v: Int) { prefs.edit().putString("bgm_prev_vol", "$pkg=$v").apply() }
    fun clearPrev() { prefs.edit().remove("bgm_prev_vol").apply() }
    /** 启动/回前台时调:若有未恢复的记录,恢复并清除。 */
    fun restorePrevIfAny() {
        val s = prefs.getString("bgm_prev_vol", null) ?: return
        val (pkg, v) = s.split("=").let { it[0] to it.getOrNull(1)?.toIntOrNull() }
        if (v != null && supported) { set(pkg, v); Log.i(TAG, "restored leftover $pkg=$v") }
        clearPrev()
    }

    companion object {
        private const val TAG = "BgmAppVolume"
        const val MAX = 15
        /** App 内滑块的满格 = 8/15(≈53%):BGM 不需要太响,把滑块量程压在前半段,拖动分辨率更细(2026-10-11 作者定)。 */
        const val SLIDER_MAX = 8
        const val KEY_SAVED = "app_individual_mediavol_saved_string"
        const val KEY_ENABLED = "app_volume_adjust_individual"
        /** 分应用音量档 → 滑块百分比(超出滑块量程的档显示为 100%)。 */
        fun toPercent(v: Int) = ((v.coerceIn(0, SLIDER_MAX) * 100 + SLIDER_MAX / 2) / SLIDER_MAX).coerceIn(0, 100)
        /** 滑块百分比 → 分应用音量档(0..SLIDER_MAX)。 */
        fun fromPercent(p: Int) = (p.coerceIn(0, 100) * SLIDER_MAX / 100f).roundToInt()
    }
}
