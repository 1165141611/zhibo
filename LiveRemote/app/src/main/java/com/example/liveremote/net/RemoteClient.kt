package com.example.liveremote.net

import androidx.annotation.MainThread
import com.example.liveremote.model.LyricChar
import com.example.liveremote.model.LyricLine
import com.example.liveremote.model.Note
import com.example.liveremote.model.PendingItem
import com.example.liveremote.model.PendingRemoval
import com.example.liveremote.model.Song
import com.example.liveremote.model.SongLyrics
import com.example.liveremote.model.parseKaraokeJson
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume

/** 与手动连接、切换模式同在主线程串行处理。只在回调真正执行时判断所属连接。 */
internal class SocketEvents(private val scope: CoroutineScope) {
    private var active: Any? = null
    private var reconnect: Job? = null

    @MainThread
    fun activate(session: Any?) {
        reconnect?.cancel()
        reconnect = null
        active = session
    }

    fun dispatch(session: Any, action: () -> Unit) {
        scope.launch {
            if (session === active) action()
        }
    }

    @MainThread
    fun retry(open: () -> Unit) {
        activate(null)
        reconnect = scope.launch {
            delay(2000)
            reconnect = null
            open()
        }
    }
}

/**
 * pc-service 客户端:OkHttp WebSocket 连 `ws://<host>/ws`,解析 `state` 消息;断线自动重连。
 * 命令通过 [send] 发 JSON。曲库走 HTTP `GET /library`。
 * 协议见 live-remote/README.md「K歌 API」。OkHttp 线程解析 JSON，viewModelScope 主线程应用状态。
 */
class RemoteClient(
    scope: CoroutineScope,
    notify: (String) -> Unit,
    private val onState: (JSONObject) -> Unit,
    private val onConn: (Boolean) -> Unit,
) {
    private val http = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)   // WS 长连
        .build()

    private val pendingHttp = http.newBuilder().followRedirects(false).callTimeout(6, TimeUnit.SECONDS).build()
    private val pendingSync = PendingSongsSync(scope, ::fetchPending,
        { id -> send("cmd" to "pending_remove", "id" to id) }, notify)
    val pending = pendingSync.state
    fun removePending(choice: PendingRemoval) = pendingSync.remove(choice)

    private val events = SocketEvents(scope)
    @Volatile private var host: String = ""          // 规范化后的 host:port
    @Volatile private var ws: WebSocket? = null

    /** host 可带 http:// 或 ws:// 前缀、可带端口;缺端口补 8765。 */
    @MainThread
    fun connect(rawHost: String) {
        events.activate(null)
        pendingSync.stop()
        ws?.cancel()
        ws = null
        host = normalize(rawHost)
        if (host.isNotEmpty()) openNow()
    }

    @MainThread
    fun disconnect() {
        events.activate(null)
        pendingSync.stop()
        ws?.close(1000, null)
        ws = null
        onConn(false)
    }

    fun currentHost(): String = host

    @MainThread
    private fun openNow() {
        val req = Request.Builder().url("ws://$host/ws").build()
        val session = pendingSync.start(host)
        events.activate(session)
        ws = http.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                events.dispatch(session) { onConn(true) }
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val j = try { JSONObject(text) } catch (_: Exception) { return }
                if (j.optString("type") != "state") return
                events.dispatch(session) {
                    try {
                        pendingSync.announce(session, j.opt("pending_version"))
                        onState(j)
                    } catch (_: Exception) { }
                }
            }
            private fun lost() = events.dispatch(session) {
                // 先注销本次连接，再通知 UI。旧连接的尾帧和二次断线回调都不再生效。
                events.retry(::openNow)
                ws = null
                pendingSync.stop(session)
                onConn(false)
            }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = lost()
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = lost()
        })
    }

    /** 发命令 JSON。返回是否已投递到通道(不代表服务端已处理)。 */
    fun send(obj: JSONObject): Boolean = ws?.send(obj.toString()) ?: false

    fun send(vararg kv: Pair<String, Any?>): Boolean {
        val o = JSONObject()
        for ((k, v) in kv) o.put(k, v)
        return send(o)
    }

    /** 只在版本变化或重新连接时请求。取消旧请求会同时终止网络读取和后续重试。 */
    private suspend fun fetchPending(host: String, version: String): PendingReply =
        suspendCancellableCoroutine { continuation ->
            val request = Request.Builder().url("http://$host/pending-songs")
                .header("X-Pending-Version", version).build()
            val call = pendingHttp.newCall(request)
            continuation.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) = continuation.resume(PendingReply.Failed)

                override fun onResponse(call: Call, response: Response) {
                    val result = try {
                        response.use {
                            when (it.code) {
                                409 -> PendingReply.Outdated
                                200 -> parsePending(JSONObject(it.body!!.string()))
                                else -> PendingReply.Failed
                            }
                        }
                    } catch (_: Exception) { PendingReply.Failed }
                    continuation.resume(result)
                }
            })
        }

    private fun parsePending(json: JSONObject): PendingReply {
        val version = json.opt("version") as? String ?: return PendingReply.Failed
        val rows = json.getJSONArray("items")
        val items = List(rows.length()) { index ->
            val row = rows.getJSONObject(index)
            val songs = row.getJSONArray("songs")
            PendingItem.read(row::opt, List(songs.length(), songs::opt)) ?: return PendingReply.Failed
        }
        return PendingReply.Snapshot(version, items)
    }

    /** 拉曲库(阻塞,调用方放 IO 线程)。失败返回 null。 */
    fun fetchLibrary(): List<Song>? {
        val h = host
        if (h.isEmpty()) return null
        return try {
            val req = Request.Builder().url("http://$h/library").build()
            http.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return null
                val body = resp.body?.string() ?: return null
                val arr: JSONArray = JSONObject(body).optJSONArray("songs") ?: JSONArray()
                (0 until arr.length()).map {
                    val s = arr.getJSONObject(it)
                    Song(s.optString("mid"), s.optString("title"), s.optString("artist"),
                         plays = s.optInt("plays", 0))
                }
            }
        } catch (_: Exception) { null }
    }

    /** 拉某首歌的卡拉OK数据(逐字歌词 + 音高线)。阻塞,调用方放 IO 线程。失败/无返回 null。 */
    fun fetchKaraoke(mid: String): SongLyrics? {
        val h = host
        if (h.isEmpty() || mid.isEmpty()) return null
        return try {
            val req = Request.Builder().url("http://$h/song/$mid/karaoke").build()
            http.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return null
                val body = resp.body?.string() ?: return null
                parseKaraokeJson(mid, body)
            }
        } catch (_: Exception) { null }
    }

    private fun normalize(raw: String): String {
        var h = raw.trim()
        h = h.removePrefix("ws://").removePrefix("wss://")
            .removePrefix("http://").removePrefix("https://")
        h = h.trimEnd('/')
        if (h.isEmpty()) return ""
        if (!h.contains(':')) h = "$h:8765"
        return h
    }
}
