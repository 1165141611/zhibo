package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.liveremote.model.PendingItem
import com.example.liveremote.model.PendingPhase
import com.example.liveremote.model.PendingRemoval
import com.example.liveremote.model.PendingSongs
import com.example.liveremote.ui.components.TabPendingIcon
import com.example.liveremote.ui.components.connColor
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F

@Composable
fun PendingScreen(
    pending: PendingSongs,
    connected: Boolean,
    onRemove: (PendingRemoval) -> Unit,
    onOpenSettings: () -> Unit,
) {
    // 不跨重建保存昵称或清单令牌。确认期间活跃行即使被更新，也不替换待确认的原始对象。
    var confirming by remember { mutableStateOf<PendingRemoval?>(null) }
    val phase = if (connected) pending.phase else PendingPhase.DISCONNECTED
    val items = if (connected) pending.items else emptyList()
    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("待唱", color = C.Text, fontSize = F.h1, fontWeight = FontWeight.Bold)
            Box(
                Modifier.size(48.dp).semantics { role = Role.Button; contentDescription = "设置" }
                    .noRippleClick(onClick = onOpenSettings),
                contentAlignment = Alignment.Center,
            ) { Box(Modifier.size(11.dp).clip(CircleShape).background(connColor(connected))) }
            if (items.isNotEmpty()) {
                val label = when (phase) {
                    PendingPhase.LOADING -> "正在同步"
                    PendingPhase.RETRY -> "同步失败，重试中"
                    else -> "按送礼时间排序"
                }
                Text(label, modifier = Modifier.weight(1f), textAlign = TextAlign.End,
                    color = if (phase == PendingPhase.RETRY) C.Warn else C.TextDim, fontSize = F.pill,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text("  ${items.size} 份", color = C.Accent, fontSize = F.body, fontWeight = FontWeight.Bold)
            }
        }
        if (items.isEmpty()) {
            PendingEmpty(phase)
        } else key(pending.session) {
            LazyColumn(
                Modifier.fillMaxWidth().weight(1f),
                contentPadding = PaddingValues(start = 16.dp, end = 16.dp, bottom = 144.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                itemsIndexed(items, key = { _, item -> item.number }) { index, item ->
                    PendingRow(index + 1, item, phase == PendingPhase.READY, item.id in pending.removing) {
                        confirming = PendingRemoval(pending.session, item)
                    }
                }
            }
        }
    }

    confirming?.let { choice ->
        val item = choice.item
        val changed = !connected || !pending.contains(choice)
        AlertDialog(
            onDismissRequest = { confirming = null },
            title = { Text(if (changed) "待唱清单已变化" else "移除这份待唱？") },
            text = {
                if (changed) {
                    Text("连接或这份待唱已更新，本次未移除。请核对最新清单后重新操作。")
                } else {
                    Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text("${item.name}  ·  ${item.time}", color = C.Text, fontWeight = FontWeight.Bold)
                        Text("将从手机和电脑同步移除整份待唱，播放队列保持不变。")
                        Text(item.titles, color = C.Accent)
                    }
                }
            },
            containerColor = C.Card,
            titleContentColor = C.Text,
            textContentColor = C.TextDim,
            dismissButton = {
                if (!changed) TextButton(onClick = { confirming = null }) { Text("取消", color = C.TextDim) }
            },
            confirmButton = {
                if (changed) {
                    TextButton(onClick = { confirming = null }) { Text("知道了") }
                } else {
                    val enabled = pending.canRemove(choice)
                    TextButton(enabled = enabled, onClick = { confirming = null; onRemove(choice) }) {
                        Text(if (enabled) "确认移除" else "等待同步", color = if (enabled) C.Danger else C.TextDim)
                    }
                }
            },
        )
    }
}

@Composable
private fun PendingRow(index: Int, item: PendingItem, ready: Boolean, removing: Boolean, onRemove: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(C.Card)
            .padding(start = 14.dp, end = 6.dp, top = 14.dp, bottom = 14.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Box(
            Modifier.clip(RoundedCornerShape(8.dp)).background(if (index == 1) C.Accent else C.Stroke2)
                .padding(horizontal = 8.dp, vertical = 5.dp),
        ) {
            Text(index.toString().padStart(2, '0'), color = if (index == 1) C.OnAccent else C.TextDim,
                fontSize = F.pill, fontWeight = FontWeight.Bold)
        }
        Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(item.name, color = C.Accent, fontSize = F.body, fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f, fill = false), maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(item.time, color = C.TextDim, fontSize = F.pill, modifier = Modifier.padding(start = 8.dp))
            }
            Spacer(Modifier.height(5.dp))
            Text(item.titles, color = C.Text, fontSize = F.rowTitle, lineHeight = 23.sp, fontWeight = FontWeight.Medium)
        }
        TextButton(onClick = onRemove, enabled = ready && !removing,
            modifier = Modifier.heightIn(min = 48.dp).semantics { contentDescription = "移除第${index}份待唱，${item.name}" }) {
            Text(if (removing) "移除中" else "移除", fontSize = F.sub,
                color = if (ready && !removing) C.Danger else C.TextDim)
        }
    }
}

@Composable
private fun PendingEmpty(phase: PendingPhase) {
    val (title, hint) = when (phase) {
        PendingPhase.DISCONNECTED -> "未连接电脑" to "点标题旁的状态点设置电脑连接"
        PendingPhase.UNSUPPORTED -> "电脑端暂不支持待唱" to "请先更新电脑端服务"
        PendingPhase.LOADING -> "正在同步待唱" to "等待电脑返回清单"
        PendingPhase.RETRY -> "待唱同步失败" to "正在自动重试，请检查电脑连接"
        PendingPhase.READY -> "暂无待唱" to "观众送礼达标后，在评论里点歌就会出现在这里。"
    }
    Column(
        Modifier.fillMaxSize().padding(horizontal = 32.dp, vertical = 16.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Box(Modifier.size(68.dp).clip(CircleShape).background(C.Card), contentAlignment = Alignment.Center) {
            TabPendingIcon(C.Accent, 32.dp)
        }
        Spacer(Modifier.height(16.dp))
        Text(title, color = C.Text, fontSize = F.cardTitle, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(8.dp))
        Text(hint, color = C.TextDim, fontSize = F.sub, textAlign = TextAlign.Center)
    }
}
