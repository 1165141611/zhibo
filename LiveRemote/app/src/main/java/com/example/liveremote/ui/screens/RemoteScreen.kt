package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.example.liveremote.model.AppState
import com.example.liveremote.model.VoteAction
import com.example.liveremote.model.canSetGiftFly
import com.example.liveremote.ui.components.HoldToConfirmButton
import com.example.liveremote.ui.components.IrKeyButton
import com.example.liveremote.ui.components.rememberIrFlash
import com.example.liveremote.ui.components.SectionLabel
import com.example.liveremote.ui.components.ToggleSwitch
import com.example.liveremote.ui.components.WeightSpacer
import com.example.liveremote.ui.components.connColor
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F

// 声卡场景清单(演唱页 SingScreen 复用)。遥控页不再放场景按钮,场景切换在演唱页。
val SCENES = listOf(1 to "聊天", 2 to "湿唱", 3 to "干唱", 4 to "喇叭", 5 to "闭麦")

@Composable
fun RemoteScreen(
    st: AppState,
    host: String,
    onReset: () -> Unit,
    onStudio: () -> Unit,
    onPlayerWin: () -> Unit,
    onPitch: () -> Unit,
    onSetlist: () -> Unit,
    onGifts: () -> Unit,
    onSongVote: (VoteAction, String) -> Unit,
    onGiftFly: (Boolean, String) -> Unit,
    onOpenSettings: () -> Unit,
    irGroups: List<com.example.liveremote.ir.IrBlaster.Group> = emptyList(),   // 手机模式:声卡红外键位(分组→行列)
    irEnabled: Set<String> = emptySet(),          // 已配码的键
    irMode: String = "",                          // 原音/唱歌 互斥保持态
    onIr: (String) -> Unit = {},
) {
    val flash = rememberIrFlash()
    Column(Modifier.fillMaxSize()) {
        // 吸顶标题行(不随内容滚动)
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 14.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("遥控", color = C.Text, fontSize = F.h1, fontWeight = FontWeight.Bold)
            WeightSpacer()
            Row(
                Modifier.clip(RoundedCornerShape(20.dp)).background(C.Card).border(1.dp, C.Stroke2, RoundedCornerShape(20.dp))
                    .noRippleClick { onOpenSettings() }.padding(horizontal = 10.dp, vertical = 5.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(Modifier.size(9.dp).clip(androidx.compose.foundation.shape.CircleShape).background(connColor(st.connected)))
                Text(if (st.isPhone) "  红外 → 声卡" else "  ${if (st.connected) "已连 $host" else "未连接"}", color = C.TextDim, fontSize = F.pill)
            }
        }

      if (st.isPhone) {
        // 手机直播模式:整页是 DBS 声卡的红外遥控面板(手机顶部红外窗对准声卡接收窗)
        Column(Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState())
            .padding(start = 16.dp, end = 16.dp, bottom = 22.dp)) {
            irGroups.forEachIndexed { gi, g ->
                SectionLabel(g.title, Modifier.padding(top = if (gi == 0) 0.dp else 14.dp, bottom = 10.dp))
                g.rows.forEach { row ->
                    Row(Modifier.fillMaxWidth().padding(bottom = 10.dp), horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(10.dp)) {
                        row.forEach { key ->
                            IrKeyButton(
                                label = key, enabled = key in irEnabled,
                                selected = key == irMode, flashing = flash.key == key,
                                onClick = { flash.trigger(key); onIr(key) },
                                modifier = Modifier.weight(1f),
                            )
                        }
                    }
                }
            }
            Text("手机顶部红外窗对准声卡接收窗,1 米内。码表 assets/ir_codes.json;灰色 = 未录码。",
                color = C.TextFaint, fontSize = F.pill, modifier = Modifier.padding(top = 6.dp))
        }
        return@Column
      }

      // 预留可滚动的底部空间，让最末开关可滚到默认 BGM 悬浮球上方。
      Column(Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState())
          .padding(start = 16.dp, end = 16.dp, bottom = if (st.songVote != null || st.giftFly != null) 144.dp else 22.dp)) {
        SectionLabel(if (st.studioMode == "vst3") "声卡场景 · VST3" else "声卡场景", Modifier.padding(bottom = 12.dp))
        when {
            st.studioProblem.isNotBlank() -> Text(st.studioProblem, color = C.Warn, fontSize = F.sub)
            st.studioMode == "midi" -> HoldToConfirmButton(label = "归位", hint = "(长按 2 秒归位)", onConfirm = onReset)
            st.studioPending -> Text("等待 Studio One 确认，可在演唱页改选", color = C.Accent, fontSize = F.sub)
            else -> {
                val channels = st.studioOpenChannels
                val summary = when {
                    channels == null -> SCENES.firstOrNull { it.first == st.scene }?.second ?: "未选场景"
                    channels.isEmpty() -> "四路已闭麦"
                    else -> SCENES.filter { it.first in channels }.joinToString("、") { it.second } + "已开启"
                }
                val prefix = if (st.studioMultiOpen) "多开 · " else "已连接 · "
                Text(prefix + summary, color = if (st.studioMultiOpen) C.Warn else C.Accent,
                    fontSize = F.sub, modifier = Modifier.fillMaxWidth())
            }
        }

        SongVoteCard(st, onSongVote)
        GiftFlyRow(st, onGiftFly)

        SectionLabel("窗口开关", Modifier.padding(top = 22.dp, bottom = 12.dp))
        Column(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(C.Card).border(1.dp, C.Stroke, RoundedCornerShape(16.dp)),
        ) {
            WindowRow("Studio One 显示/隐藏", st.studioVisible, onStudio, divider = true)
            WindowRow("滚动歌单 显示/隐藏", st.setlistVisible, onSetlist, divider = true)
            WindowRow("悬浮绿幕 显示/隐藏", st.playerVisible, onPlayerWin, divider = true)
            WindowRow("音准线 显示/隐藏", st.pitchVisible, onPitch, divider = true)
            WindowRow("礼物菜单 显示/隐藏", st.giftsVisible, onGifts, divider = false)
        }
      }
    }
}

@Composable
private fun GiftFlyRow(st: AppState, onChange: (Boolean, String) -> Unit) {
    val fly = st.giftFly ?: return
    val status = when {
        !st.connected -> "与电脑断开，等待重连"
        fly.token.isBlank() -> "正在同步送礼飘屏…"
        !fly.stageConnected -> if (fly.enabled) "已开启，等待抖音网页连接" else "未连接抖音网页，可提前开启"
        !fly.enabled -> "抖音网页已连接"
        !st.playerVisible -> "请打开下方的「悬浮绿幕」"
        else -> "达标礼物将在绿幕上显示"
    }
    val active = fly.enabled && fly.stageConnected && st.playerVisible && st.connected
    val shape = RoundedCornerShape(16.dp)
    Row(
        Modifier.fillMaxWidth().padding(top = 10.dp)
            .background(C.Card, shape).border(1.dp, C.Stroke, shape).padding(15.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f).padding(end = 10.dp)) {
            Text("送礼飘屏", color = C.Text, fontSize = F.body)
            Text(status, color = if (active) C.Accent else C.TextDim,
                fontSize = F.sub, modifier = Modifier.padding(top = 4.dp))
        }
        ToggleSwitch(fly.enabled, { onChange(!fly.enabled, fly.token) }, "送礼飘屏",
            enabled = st.canSetGiftFly(!fly.enabled, fly.token))
    }
}

@Composable
private fun WindowRow(label: String, on: Boolean, onToggle: () -> Unit, divider: Boolean) {
    Row(
        Modifier.fillMaxWidth().padding(15.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, color = C.Text, fontSize = F.body)
        WeightSpacer()
        ToggleSwitch(on, onToggle, label)
    }
    if (divider) Box(Modifier.fillMaxWidth().height(1.dp).background(C.Stroke))
}
