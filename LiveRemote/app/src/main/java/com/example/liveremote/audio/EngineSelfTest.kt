package com.example.liveremote.audio

import android.content.Context
import android.util.Log
import java.io.File
import kotlin.concurrent.thread

/**
 * 真机无头自测(adb 触发,不走 UI):
 *   adb push acc.pcm vocal.pcm /sdcard/Android/data/com.example.liveremote/files/test/
 *   adb shell am start -n com.example.liveremote/.MainActivity -a com.example.liveremote.ENGINE_TEST \
 *       --es dir test --ei key -2 --ei secs 60
 * 每 250 ms 打 `wall/pos/drift/head/latency/underruns/msHop`;10 s 切原唱、20 s seek 60 s、30 s key +7、
 * 40 s 暂停 42 s 恢复。通过标准:|drift| < 30 ms、underruns = 0、ended 恰一次(secs 够长时)。
 */
object EngineSelfTest {
    private const val TAG = "EngineSelfTest"
    const val ACTION = "com.example.liveremote.ENGINE_TEST"

    const val ACTION_PARAM = "com.example.liveremote.AUDIO_PARAM"

    /** 探针:`--es set "k=v"` 调 AudioManager.setParameters;`--es get "k"` 调 getParameters;结果打 logcat。 */
    fun param(ctx: Context, set: String?, get: String?) {
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as android.media.AudioManager
        if (!set.isNullOrBlank()) { am.setParameters(set); Log.i(TAG, "setParameters(\"$set\")") }
        if (!get.isNullOrBlank()) Log.i(TAG, "getParameters(\"$get\") → \"${am.getParameters(get)}\"")
    }

    const val ACTION_IR = "com.example.liveremote.IR_PROBE"

    /** 探针:红外发射器能力(hasIrEmitter / 载波频率范围),`--es tx "38000:9000,4500,560,..."` 可试发一帧。 */
    fun irProbe(ctx: Context, tx: String?) {
        val ir = ctx.getSystemService(Context.CONSUMER_IR_SERVICE) as? android.hardware.ConsumerIrManager
        if (ir == null) { Log.i(TAG, "IR: service null"); return }
        val ranges = try { ir.carrierFrequencies?.joinToString { "${it.minFrequency}-${it.maxFrequency}Hz" } } catch (e: Exception) { "err $e" }
        Log.i(TAG, "IR: hasIrEmitter=${ir.hasIrEmitter()} carriers=$ranges")
        if (!tx.isNullOrBlank()) {
            val (f, pat) = tx.split(":", limit = 2)
            val pattern = pat.split(",").map { it.trim().toInt() }.toIntArray()
            val t0 = System.nanoTime()
            try { ir.transmit(f.trim().toInt(), pattern); Log.i(TAG, "IR: transmit ok ${pattern.size} marks, ${(System.nanoTime() - t0) / 1_000_000} ms") }
            catch (e: Exception) { Log.e(TAG, "IR: transmit failed $e") }
        }
    }

    fun run(ctx: Context, dir: String, key: Int, secs: Int) {
        val root = File(ctx.getExternalFilesDir(null), dir)
        val acc = File(root, "acc.pcm"); val voc = File(root, "vocal.pcm")
        if (!acc.isFile) { Log.e(TAG, "missing ${acc.absolutePath}"); return }
        thread(name = "EngineSelfTest") {
            val e = LocalEngine()
            var ended = 0
            e.onEnded = { ended++; Log.i(TAG, "onEnded #$ended") }
            e.load(acc, if (voc.isFile) voc else acc)
            Log.i(TAG, "loaded dur=${e.durationMs} ms key=$key")
            e.setKey(key)
            e.play()
            val wall0 = System.nanoTime()
            var pos0 = -1
            var anchorWall = 0L; var anchorPos = 0
            var lastStep = -1
            val deadline = wall0 + secs * 1_000_000_000L
            while (System.nanoTime() < deadline) {
                Thread.sleep(250)
                val wallMs = ((System.nanoTime() - wall0) / 1_000_000).toInt()
                val pos = e.positionMs()
                if (pos0 < 0 && pos > 0) { pos0 = pos; anchorWall = wallMs.toLong(); anchorPos = pos }
                val drift = if (pos0 < 0 || !e.playing.value) 0 else (pos - anchorPos) - (wallMs - anchorWall).toInt()
                Log.d(TAG, String.format("wall=%6d pos=%6d drift=%+5d lat=%3d ms hop=%.2f ms playing=%b",
                    wallMs, pos, drift, e.latencyMs, e.lastHopMs, e.playing.value))
                val step = wallMs / 1000
                if (step != lastStep) {
                    lastStep = step
                    when (step) {
                        10 -> { Log.i(TAG, "→ setVocal(true)"); e.setVocal(true); anchorWall = wallMs.toLong(); anchorPos = e.positionMs() }
                        20 -> { Log.i(TAG, "→ seekTo(60000)"); e.seekTo(60000); anchorWall = wallMs.toLong(); anchorPos = 60000 }
                        30 -> { Log.i(TAG, "→ setKey(+7)"); e.setKey(7); anchorWall = wallMs.toLong(); anchorPos = e.positionMs() }
                        40 -> { Log.i(TAG, "→ pause"); e.pause() }
                        42 -> { Log.i(TAG, "→ play"); e.play(); anchorWall = wallMs.toLong(); anchorPos = e.positionMs() }
                    }
                }
            }
            Log.i(TAG, "done ended=$ended pos=${e.positionMs()}")
            e.release()
        }
    }
}
