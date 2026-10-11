package com.example.liveremote.model

import org.json.JSONArray
import org.json.JSONObject

/**
 * 解析 pc-service `GET /song/{mid}/karaoke` 的 JSON(逐字歌词 + 归一化音高线)。
 * 远端模式在线拉、手机直播模式读本地同步下来的 `karaoke.json`,两边共用这一个解析器。
 * 形状:`{"lines":[{"start","end","chars":[{"text","start","dur"}]}],"notes":[{"start","dur","pitch":0..1}]}`。
 */
fun parseKaraokeJson(mid: String, body: String): SongLyrics {
    val j = JSONObject(body)
    val la = j.optJSONArray("lines") ?: JSONArray()
    val lines = (0 until la.length()).map { i ->
        val lo = la.getJSONObject(i)
        val ca = lo.optJSONArray("chars") ?: JSONArray()
        val chars = (0 until ca.length()).map { c ->
            val co = ca.getJSONObject(c)
            LyricChar(co.optString("text"), co.optInt("start"), co.optInt("dur"))
        }
        LyricLine(lo.optInt("start"), lo.optInt("end"), chars)
    }
    val na = j.optJSONArray("notes") ?: JSONArray()
    val notes = (0 until na.length()).map { i ->
        val no = na.getJSONObject(i)
        Note(no.optInt("start"), no.optInt("dur"), no.optDouble("pitch").toFloat())
    }
    return SongLyrics(mid, lines, notes)
}
