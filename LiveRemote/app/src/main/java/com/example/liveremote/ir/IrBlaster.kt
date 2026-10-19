package com.example.liveremote.ir

import android.content.Context
import android.hardware.ConsumerIrManager
import android.util.Log
import org.json.JSONObject

/**
 * 声卡红外遥控(DBS 二代,NEC 扩展码):码表读 `assets/ir_codes.json`,经 [ConsumerIrManager] 发射。
 *
 * 真机(vivo V2408A)已验证:`hasIrEmitter()=true`,载波 30/33/36/38/40/56 kHz,NEC 帧 ~108 ms 发完。
 * 取码用 QUNDA QD-JMY2025 解码仪:电路 6121 = NEC,用户码 0B0F,数据码即命令字节;重复帧计数不是数据。
 * 地址字节顺序靠真机试出(先 0B 后 0F 声卡有反应)。
 *
 * NEC 时序(µs):引导 9000/4500;位 = 560 mark + 560(0)/1690(1) space;4 字节各 LSB 先行:addr0, addr1, cmd, ~cmd;
 * 末尾 560 结束脉冲 + 40 ms 静默。`transmit` 为同步调用,连发之间留 ≥120 ms。
 */
class IrBlaster(ctx: Context) {
    private val ir = ctx.getSystemService(Context.CONSUMER_IR_SERVICE) as? ConsumerIrManager
    val available: Boolean = try { ir?.hasIrEmitter() == true } catch (_: Exception) { false }

    var freq = 38000; private set
    private var addr = intArrayOf(0x0B, 0x0F)
    private val keys = LinkedHashMap<String, Int>()
    /** 面板分组:标题 + 行列(含未配码的键,UI 置灰)。 */
    data class Group(val title: String, val rows: List<List<String>>)
    var groups: List<Group> = emptyList(); private set

    init { load(ctx) }

    private fun load(ctx: Context) {
        try {
            val j = JSONObject(ctx.assets.open("ir_codes.json").bufferedReader().readText())
            freq = j.optInt("freq", 38000)
            j.optJSONArray("addr")?.let { a -> addr = IntArray(a.length()) { a.getString(it).toInt(16) } }
            j.optJSONObject("keys")?.let { k -> k.keys().forEach { name -> keys[name] = k.getString(name).toInt(16) } }
            j.optJSONArray("groups")?.let { gs ->
                groups = (0 until gs.length()).map { gi ->
                    val g = gs.getJSONObject(gi); val rows = g.getJSONArray("rows")
                    Group(g.optString("title"), (0 until rows.length()).map { r -> val row = rows.getJSONArray(r); (0 until row.length()).map { row.getString(it) } })
                }
            }
        } catch (e: Exception) { Log.w(TAG, "ir_codes.json load failed: $e") }
    }

    fun hasKey(name: String) = keys.containsKey(name)
    val keyNames: Set<String> get() = keys.keys

    private var lastTx = 0L

    /** 发送一个键;返回是否发出(无发射器 / 未配码 / 距上次 <120 ms 都返回 false)。 */
    fun send(name: String): Boolean {
        val cmd = keys[name] ?: return false
        val m = ir ?: return false
        val now = System.currentTimeMillis()
        if (now - lastTx < MIN_GAP_MS) { Log.i(TAG, "skip $name: too soon"); return false }
        return try {
            m.transmit(freq, necPattern(addr, cmd))
            lastTx = System.currentTimeMillis()
            Log.i(TAG, "tx $name cmd=0x%02X".format(cmd))
            true
        } catch (e: Exception) { Log.w(TAG, "transmit failed: $e"); false }
    }

    companion object {
        private const val TAG = "IrBlaster"
        const val MIN_GAP_MS = 120L

        /** 由地址字节(发送顺序)与命令构造 NEC 帧时序。 */
        fun necPattern(addr: IntArray, cmd: Int): IntArray {
            val bytes = intArrayOf(addr[0] and 0xFF, (if (addr.size > 1) addr[1] else (addr[0].inv())) and 0xFF, cmd and 0xFF, cmd.inv() and 0xFF)
            val out = ArrayList<Int>(68)
            out += 9000; out += 4500
            for (b in bytes) for (k in 0 until 8) { out += 560; out += if ((b shr k) and 1 == 1) 1690 else 560 }
            out += 560; out += 40000
            return out.toIntArray()
        }
    }
}
