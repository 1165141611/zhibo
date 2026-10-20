package com.example.liveremote.sync

import android.util.Log
import com.example.liveremote.local.LocalLibrary
import com.example.liveremote.model.Song
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.TimeUnit
import kotlin.coroutines.coroutineContext

enum class SyncPhase { Idle, Manifest, Downloading, Done, Error, Cancelled }

data class SyncProgress(
    val phase: SyncPhase = SyncPhase.Idle,
    val total: Int = 0,              // 本次需处理的歌数
    val done: Int = 0,
    val bytesTotal: Long = 0,
    val bytesDone: Long = 0,
    val speedBps: Long = 0,
    val currentTitle: String = "",
    val failed: Int = 0,
    val removedOnPc: List<Song> = emptyList(),
    val error: String? = null,
    val libraryCount: Int = 0,       // 清单总歌数
) {
    val running: Boolean get() = phase == SyncPhase.Manifest || phase == SyncPhase.Downloading
}

/**
 * 曲库同步(手机直播模式):从 pc-service 拉 `/library/manifest`,增量比对本地 meta.json,
 * 逐歌下载 `/song/{mid}/pcm/{acc|vocal}`(明文 PCM,HTTP Range 断点续传)+ `/song/{mid}/karaoke`。
 * 单连接顺序下载;`.part` 临时文件 + `.part.json{size,mtime}` 记来源,校验长度后 rename;meta.json 最后写。
 * 取消保留 .part 续传。PC 已删的歌只列出,不自动删。
 * 清单里每首的 `setlist_pos`(PC 歌单勾选次序)原样落 meta.json,仅元数据变化也会重写 meta(metaOnly)。
 */
class SyncManager(private val lib: LocalLibrary, private val scope: CoroutineScope) {

    private val _progress = MutableStateFlow(SyncProgress())
    val progress = _progress.asStateFlow()
    private var job: Job? = null

    private val http = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .build()

    private class RemoteSong(
        val mid: String, val title: String, val artist: String, val key: Int, val plays: Int, val hasNotes: Boolean,
        val accSize: Long, val accMtime: Long, val vocalSize: Long, val vocalMtime: Long, val lyrMtime: Long,
        val setlistPos: Int,   // PC 歌单勾选次序,-1=未勾选(只读镜像,供「导出歌单」)
    ) {
        fun toEntry() = LocalLibrary.Entry(mid, title, artist, key, plays, hasNotes, accSize, accMtime, vocalSize, vocalMtime, lyrMtime, setlistPos)
    }

    private class Plan(val song: RemoteSong, val needAcc: Boolean, val needVocal: Boolean, val needLyr: Boolean, val metaOnly: Boolean) {
        val bytes: Long get() = (if (needAcc) song.accSize else 0L) + (if (needVocal) song.vocalSize else 0L)
    }

    fun start(host: String) {
        if (_progress.value.running) return
        val h = normalize(host)
        if (h.isEmpty()) { _progress.value = SyncProgress(phase = SyncPhase.Error, error = "请先填电脑 IP"); return }
        job = scope.launch(Dispatchers.IO) {
            try {
                run(h)
            } catch (e: kotlinx.coroutines.CancellationException) {
                _progress.value = _progress.value.copy(phase = SyncPhase.Cancelled, speedBps = 0)
            } catch (e: Exception) {
                Log.e(TAG, "sync failed", e)
                _progress.value = _progress.value.copy(phase = SyncPhase.Error, error = e.message ?: e.toString(), speedBps = 0)
            }
        }
    }

    fun cancel() { job?.cancel() }

    /** 删除本地有、PC 已移除的歌。 */
    fun deleteRemoved() {
        val list = _progress.value.removedOnPc
        scope.launch(Dispatchers.IO) {
            list.forEach { lib.delete(it.mid) }
            _progress.value = _progress.value.copy(removedOnPc = emptyList())
        }
    }

    private suspend fun run(host: String) {
        _progress.value = SyncProgress(phase = SyncPhase.Manifest)
        val manifest = fetchManifest(host)
        val local = lib.scan()
        val plans = manifest.map { s ->
            val m = local[s.mid]
            val needAcc = m == null || m.accSize != s.accSize || m.accMtime != s.accMtime || !lib.accFile(s.mid).isFile
            val needVocal = m == null || m.vocalSize != s.vocalSize || m.vocalMtime != s.vocalMtime || !lib.vocalFile(s.mid).isFile
            val needLyr = m == null || m.lyrMtime != s.lyrMtime || !lib.karaokeFile(s.mid).isFile
            val metaOnly = m != null && !needAcc && !needVocal && !needLyr &&
                (m.title != s.title || m.artist != s.artist || m.key != s.key || m.hasNotes != s.hasNotes || m.setlistPos != s.setlistPos)
            Plan(s, needAcc, needVocal, needLyr, metaOnly)
        }.filter { it.needAcc || it.needVocal || it.needLyr || it.metaOnly }
        val remoteMids = manifest.map { it.mid }.toSet()
        val removed = local.values.filter { it.mid !in remoteMids }.map { Song(it.mid, it.title, it.artist) }

        // 已下载的 .part 可以抵扣
        var bytesTotal = 0L
        var bytesAlready = 0L
        for (p in plans) {
            bytesTotal += p.bytes
            if (p.needAcc) bytesAlready += resumableLength(lib.accFile(p.song.mid), p.song.accSize, p.song.accMtime)
            if (p.needVocal) bytesAlready += resumableLength(lib.vocalFile(p.song.mid), p.song.vocalSize, p.song.vocalMtime)
        }
        val need = bytesTotal - bytesAlready
        if (need > lib.freeBytes() - 200L * 1024 * 1024) {
            throw IllegalStateException("空间不足:还需 ${fmtMb(need)},可用 ${fmtMb(lib.freeBytes())}")
        }
        _progress.value = SyncProgress(
            phase = SyncPhase.Downloading, total = plans.size, bytesTotal = bytesTotal, bytesDone = bytesAlready,
            removedOnPc = removed, libraryCount = manifest.size,
        )
        if (plans.isEmpty()) {
            _progress.value = _progress.value.copy(phase = SyncPhase.Done, currentTitle = "曲库已是最新")
            return
        }

        var failed = 0
        for ((i, p) in plans.withIndex()) {
            coroutineContext.ensureActive()
            val s = p.song
            _progress.value = _progress.value.copy(currentTitle = s.title.ifBlank { s.mid }, done = i)
            var ok = true
            try {
                if (p.needAcc) ok = download("http://$host/song/${s.mid}/pcm/acc", lib.accFile(s.mid), s.accSize, s.accMtime) && ok
                if (p.needVocal) ok = download("http://$host/song/${s.mid}/pcm/vocal", lib.vocalFile(s.mid), s.vocalSize, s.vocalMtime) && ok
                if (p.needLyr) ok = downloadSmall("http://$host/song/${s.mid}/karaoke", lib.karaokeFile(s.mid)) && ok
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                Log.w(TAG, "song ${s.mid} failed: $e")
                ok = false
            }
            if (ok) lib.writeMeta(s.toEntry()) else failed++
            _progress.value = _progress.value.copy(done = i + 1, failed = failed)
        }
        _progress.value = _progress.value.copy(phase = SyncPhase.Done, speedBps = 0, currentTitle = "")
    }

    private fun fetchManifest(host: String): List<RemoteSong> {
        val req = Request.Builder().url("http://$host/library/manifest").build()
        http.newCall(req).execute().use { resp ->
            if (!resp.isSuccessful) throw IllegalStateException("清单请求失败 HTTP ${resp.code}(电脑端 pc-service 是否已更新?)")
            val arr = JSONObject(resp.body!!.string()).getJSONArray("songs")
            return (0 until arr.length()).map {
                val o = arr.getJSONObject(it)
                RemoteSong(
                    o.getString("mid"), o.optString("title"), o.optString("artist"), o.optInt("key", 0), o.optInt("plays", 0),
                    o.optBoolean("has_notes", true), o.getLong("acc_size"), o.getLong("acc_mtime"),
                    o.getLong("vocal_size"), o.getLong("vocal_mtime"), o.optLong("lyr_mtime", 0),
                    o.optInt("setlist_pos", -1),
                )
            }
        }
    }

    private fun partFile(dst: File) = File(dst.parentFile, dst.name + ".part")
    private fun partMeta(dst: File) = File(dst.parentFile, dst.name + ".part.json")

    /** 已下载、且来源(size/mtime)匹配的 .part 长度;不匹配返回 0。 */
    private fun resumableLength(dst: File, size: Long, mtime: Long): Long {
        val part = partFile(dst)
        if (!part.isFile) return 0
        return try {
            val j = JSONObject(partMeta(dst).readText())
            if (j.optLong("size") == size && j.optLong("mtime") == mtime) minOf(part.length(), size) else 0
        } catch (_: Exception) { 0 }
    }

    /** 大文件下载(Range 续传)。返回是否成功(长度校验通过)。 */
    private suspend fun download(url: String, dst: File, size: Long, mtime: Long): Boolean {
        dst.parentFile?.mkdirs()
        val part = partFile(dst)
        var have = resumableLength(dst, size, mtime)
        if (have == 0L && part.exists()) part.delete()
        partMeta(dst).writeText(JSONObject().put("size", size).put("mtime", mtime).toString())
        if (have < size) {
            val rb = Request.Builder().url(url)
            if (have > 0) rb.header("Range", "bytes=$have-")
            http.newCall(rb.build()).execute().use { resp ->
                if (have > 0 && resp.code != 206) {          // 服务端没按 Range 给 → 从头来
                    if (!resp.isSuccessful) throw IllegalStateException("HTTP ${resp.code}")
                    part.delete()
                    addBytes(-have); have = 0
                } else if (!resp.isSuccessful) {
                    throw IllegalStateException("HTTP ${resp.code}")
                }
                val body = resp.body ?: throw IllegalStateException("empty body")
                body.byteStream().use { ins ->
                    FileOutputStream(part, have > 0).use { out ->
                        val buf = ByteArray(1 shl 20)
                        while (true) {
                            coroutineContext.ensureActive()
                            val n = ins.read(buf)
                            if (n < 0) break
                            out.write(buf, 0, n)
                            have += n
                            addBytes(n.toLong())
                        }
                    }
                }
            }
        }
        if (part.length() != size) {
            Log.w(TAG, "length mismatch ${part.length()} != $size for $url")
            part.delete(); partMeta(dst).delete()
            addBytes(-have)
            return false
        }
        dst.delete()
        if (!part.renameTo(dst)) return false
        partMeta(dst).delete()
        return true
    }

    private fun downloadSmall(url: String, dst: File): Boolean {
        dst.parentFile?.mkdirs()
        http.newCall(Request.Builder().url(url).build()).execute().use { resp ->
            if (!resp.isSuccessful) return false
            val tmp = File(dst.parentFile, dst.name + ".part")
            tmp.writeText(resp.body?.string() ?: return false)
            dst.delete()
            return tmp.renameTo(dst)
        }
    }

    // —— 进度/速度 ——
    private var winStart = 0L
    private var winBytes = 0L
    private fun addBytes(n: Long) {
        val now = System.currentTimeMillis()
        if (winStart == 0L) winStart = now
        winBytes += n
        val cur = _progress.value
        var speed = cur.speedBps
        if (now - winStart >= 500) {
            speed = winBytes * 1000 / (now - winStart)
            winStart = now; winBytes = 0
        }
        _progress.value = cur.copy(bytesDone = (cur.bytesDone + n).coerceAtLeast(0), speedBps = speed)
    }

    private fun normalize(raw: String): String {
        var h = raw.trim().removePrefix("ws://").removePrefix("http://").trimEnd('/')
        if (h.isEmpty()) return ""
        if (!h.contains(':')) h = "$h:8765"
        return h
    }

    companion object {
        private const val TAG = "SyncManager"
        fun fmtMb(b: Long): String = if (b >= 1L shl 30) String.format("%.2f GB", b / (1024.0 * 1024 * 1024)) else String.format("%.0f MB", b / (1024.0 * 1024))
    }
}
