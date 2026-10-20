package com.example.liveremote.local

import android.content.Context
import android.os.StatFs
import com.example.liveremote.model.Song
import com.example.liveremote.model.SongLyrics
import com.example.liveremote.model.parseKaraokeJson
import org.json.JSONObject
import java.io.File

/**
 * 手机本地曲库(手机直播模式):`<外部私有目录>/library/<mid>/{acc.pcm, vocal.pcm, karaoke.json, meta.json}`。
 * - PCM 为明文 s16le 立体声 44100(pc-service 下发时已解 XOR),直接 mmap 喂引擎。
 * - `meta.json` **最后写**,存在即代表这首已完整;字段含 PC 侧尺寸/mtime 供增量同步比对。
 * - `meta.json` 另存 `setlist_pos`(PC 歌单勾选次序,-1=未勾选):只读镜像,供同步页「导出歌单」按次序复制歌名。
 * - 点歌次数 / 每曲默认调覆盖存 SharedPreferences `local_lib`(`plays_<mid>` / `key_<mid>`),不引 Room。
 *   **点歌次数手机端独立从 0 计,与 PC 互不同步**(2026-10-11 作者定;meta.json 里的 `plays_seed` 只是 PC 侧快照,不参与计数)。
 * - 应用私有目录无需权限,但**卸载/清数据即清空**(重同步 ≈ 10 分钟)。
 */
class LocalLibrary(ctx: Context) {

    data class Entry(
        val mid: String, val title: String, val artist: String, val key: Int, val playsSeed: Int,
        val hasNotes: Boolean, val accSize: Long, val accMtime: Long, val vocalSize: Long, val vocalMtime: Long,
        val lyrMtime: Long,
        val setlistPos: Int = -1,   // PC 歌单(曲库管理页勾选)里的次序,-1=未勾选;手机只读镜像
    )

    val root: File = File(ctx.getExternalFilesDir(null), "library").apply { mkdirs() }
    private val prefs = ctx.getSharedPreferences("local_lib", Context.MODE_PRIVATE)

    fun dir(mid: String) = File(root, mid)
    fun accFile(mid: String) = File(dir(mid), "acc.pcm")
    fun vocalFile(mid: String) = File(dir(mid), "vocal.pcm")
    fun karaokeFile(mid: String) = File(dir(mid), "karaoke.json")
    fun metaFile(mid: String) = File(dir(mid), "meta.json")

    /** 读全部已完整入库的歌(逐个 meta.json,IO 线程调)。 */
    fun scan(): Map<String, Entry> {
        val out = LinkedHashMap<String, Entry>()
        root.listFiles()?.forEach { d ->
            if (d.isDirectory) readMeta(d.name)?.let { out[it.mid] = it }
        }
        return out
    }

    fun readMeta(mid: String): Entry? {
        val f = metaFile(mid)
        if (!f.isFile) return null
        return try {
            val j = JSONObject(f.readText())
            Entry(
                mid = j.optString("mid", mid), title = j.optString("title"), artist = j.optString("artist"),
                key = j.optInt("key", 0), playsSeed = j.optInt("plays_seed", 0), hasNotes = j.optBoolean("has_notes", true),
                accSize = j.optLong("acc_size"), accMtime = j.optLong("acc_mtime"),
                vocalSize = j.optLong("vocal_size"), vocalMtime = j.optLong("vocal_mtime"), lyrMtime = j.optLong("lyr_mtime"),
                setlistPos = j.optInt("setlist_pos", -1),
            )
        } catch (_: Exception) { null }
    }

    fun writeMeta(e: Entry) {
        val j = JSONObject()
            .put("mid", e.mid).put("title", e.title).put("artist", e.artist).put("key", e.key)
            .put("plays_seed", e.playsSeed).put("has_notes", e.hasNotes)
            .put("acc_size", e.accSize).put("acc_mtime", e.accMtime)
            .put("vocal_size", e.vocalSize).put("vocal_mtime", e.vocalMtime)
            .put("lyr_mtime", e.lyrMtime).put("setlist_pos", e.setlistPos)
            .put("synced_at", System.currentTimeMillis() / 1000)
        dir(e.mid).mkdirs()
        val tmp = File(dir(e.mid), "meta.json.tmp")
        tmp.writeText(j.toString())
        if (!tmp.renameTo(metaFile(e.mid))) { metaFile(e.mid).delete(); tmp.renameTo(metaFile(e.mid)) }
    }

    /** 本地歌词(逐字 + 音高);无则 null。 */
    fun readLyrics(mid: String): SongLyrics? {
        val f = karaokeFile(mid)
        if (!f.isFile) return null
        return try { parseKaraokeJson(mid, f.readText()) } catch (_: Exception) { null }
    }

    /** 曲库列表(按手机本地点歌次数倒序、同次数按歌名),IO 线程调。 */
    fun songs(): List<Song> = scan().values
        .map { Song(it.mid, it.title, it.artist, plays = plays(it.mid)) }
        .sortedWith(compareByDescending<Song> { it.plays }.thenBy { it.title })

    /** PC 歌单(上次同步时的勾选状态)按勾选次序的歌名列表,IO 线程调;只读,手机端不改歌单。
     *  歌名经 [cleanTitle] 去掉方括号注释(`成都[live][-1]` → `成都`),导出给人看的不带这些标记。 */
    fun setlistTitles(): List<String> = scan().values
        .filter { it.setlistPos >= 0 }
        .sortedBy { it.setlistPos }
        .map { cleanTitle(it.title).ifBlank { it.title.ifBlank { it.mid } } }

    companion object {
        private val BRACKET_NOTE = Regex("""\[[^\]]*]|【[^】]*】""")

        /** 去掉歌名里的方括号注释(半角 `[live]`/`[-1]` 与全角 `【...】`),合并多余空白。 */
        fun cleanTitle(title: String): String = title.replace(BRACKET_NOTE, "").replace(Regex("\\s+"), " ").trim()
    }

    /** 手机本地点歌次数,独立从 0 起计,不取 PC 的值。 */
    fun plays(mid: String): Int = prefs.getInt("plays_$mid", 0)

    fun bumpPlays(mid: String) {
        prefs.edit().putInt("plays_$mid", plays(mid) + 1).apply()
    }

    /** 生效的默认调:本地覆盖优先,否则 PC 清单里的 key。 */
    fun effectiveKey(mid: String): Int =
        if (prefs.contains("key_$mid")) prefs.getInt("key_$mid", 0) else (readMeta(mid)?.key ?: 0)

    fun setKeyOverride(mid: String, key: Int?) {
        prefs.edit().apply { if (key == null) remove("key_$mid") else putInt("key_$mid", key.coerceIn(-12, 12)) }.apply()
    }

    fun delete(mid: String) { dir(mid).deleteRecursively() }

    fun freeBytes(): Long = try { StatFs(root.absolutePath).availableBytes } catch (_: Exception) { Long.MAX_VALUE }

    fun usedBytes(): Long = root.walkTopDown().filter { it.isFile }.sumOf { it.length() }
}
