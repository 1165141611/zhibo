package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import com.example.liveremote.model.AppState
import com.example.liveremote.ui.components.ArrowUpIcon
import com.example.liveremote.ui.components.CloseIcon
import com.example.liveremote.ui.components.DragHandleIcon
import com.example.liveremote.ui.components.PlusIcon
import com.example.liveremote.ui.components.SkipNextIcon
import com.example.liveremote.ui.components.SmoothProgressBar
import com.example.liveremote.ui.components.connColor
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F
import kotlin.math.roundToInt

@Composable
fun QueueScreen(
    st: AppState,
    playhead: State<Int>,
    onOpenPicker: () -> Unit,
    onSkipNext: () -> Unit,
    onClear: () -> Unit,
    onRemove: (Int) -> Unit,
    onMove: (Int, Int) -> Unit,
    onMoveTop: (Int) -> Unit,
    onOpenSettings: () -> Unit,
) {
    val queue = st.queue
    val canEdit = st.connected
    val canClear = canEdit && queue.isNotEmpty()
    var confirmClear by remember(canClear) { mutableStateOf(false) }
    var dragFrom by remember(queue, canEdit) { mutableIntStateOf(-1) }
    var dragTo by remember(queue, canEdit) { mutableIntStateOf(-1) }
    var dragOffset by remember(queue, canEdit) { mutableFloatStateOf(0f) }
    var dragRowHeight by remember(queue, canEdit) { mutableIntStateOf(0) }
    val latestQueue by rememberUpdatedState(queue)
    val latestCanEdit by rememberUpdatedState(canEdit)
    val move by rememberUpdatedState(onMove)
    val preview = remember(queue, dragFrom, dragTo) {
        if (dragFrom >= 0 && dragFrom != dragTo) queue.toMutableList().apply {
            add(dragTo, removeAt(dragFrom))
        } else queue
    }

    fun resetDrag() {
        dragFrom = -1
        dragTo = -1
        dragOffset = 0f
    }

    Column(Modifier.fillMaxSize()) {
        // 吸顶标题行(不随列表滚动)
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("队列", color = C.Text, fontSize = F.h1, fontWeight = FontWeight.Bold)
            Box(
                Modifier.size(48.dp).semantics { role = Role.Button; contentDescription = "设置" }
                    .noRippleClick(onClick = onOpenSettings),
                contentAlignment = Alignment.Center,
            ) { Box(Modifier.size(11.dp).clip(CircleShape).background(connColor(st.connected))) }
            Box(Modifier.weight(1f))
            TextButton(onClick = { confirmClear = true }, enabled = canClear) {
                Text("清空队列", color = if (canClear) C.TextDim else C.TextFaint, fontSize = F.sub)
            }
        }

        LazyColumn(
            modifier = Modifier.fillMaxWidth().weight(1f),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, bottom = 20.dp),
        ) {
            if (st.hasSong) {
                item(key = "now") { NowPlayingCard(st, playhead, canEdit, onSkipNext) }
            }
            item(key = "picker") {
                Row(
                    Modifier.fillMaxWidth().padding(bottom = 18.dp).clip(RoundedCornerShape(14.dp))
                        .background(C.Accent.copy(alpha = 0.06f)).border(1.5.dp, C.Accent.copy(alpha = 0.5f), RoundedCornerShape(14.dp))
                        .heightIn(min = 48.dp).semantics { role = Role.Button }.noRippleClick(onClick = onOpenPicker).padding(14.dp),
                    horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically,
                ) {
                    PlusIcon(C.Accent, 20.dp)
                    Text("  点歌 · 从曲库加歌", color = C.Accent, fontSize = F.body, fontWeight = FontWeight.Bold)
                }
            }
            if (queue.isEmpty()) {
                item(key = "empty") {
                    Box(Modifier.fillMaxWidth().padding(vertical = 40.dp), contentAlignment = Alignment.Center) {
                        Text("暂无等待歌曲", color = C.TextDim, fontSize = F.body)
                    }
                }
            } else {
                item(key = "waiting") {
                    Row(Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("等待队列 · ${queue.size}", color = C.TextDim, fontSize = F.pill, fontWeight = FontWeight.Bold)
                        Box(Modifier.weight(1f))
                        if (canEdit && queue.size > 1) Text("长按 ≡ 拖动重排", color = C.TextDim, fontSize = F.tiny)
                    }
                }
                // 手势保持挂在原行位置，放手前只预览顺序，不向后端发送中间位置。
                items(count = preview.size, key = { it }) { i ->
                    val song = preview[i]
                    val dragging = i == dragTo
                    var rowHeight by remember { mutableIntStateOf(0) }
                    Box(
                        Modifier.fillMaxWidth().onSizeChanged { rowHeight = it.height }.padding(vertical = 5.dp)
                            .then(if (dragging) Modifier.zIndex(1f) else Modifier)
                            .then(if (dragging) Modifier.offset {
                                IntOffset(0, (dragOffset - (dragTo - dragFrom) * dragRowHeight).roundToInt())
                            } else Modifier),
                    ) {
                        QueueRow(
                            idx = i + 1, title = song.title, artist = song.artist, dragging = dragging,
                            canEdit = canEdit && dragFrom < 0,
                            onMoveTop = { onMoveTop(i) }, onDel = { onRemove(i) },
                            handleModifier = if (canEdit && queue.size > 1) Modifier.pointerInput(queue, i) {
                                detectDragGesturesAfterLongPress(
                                    onDragStart = {
                                        if (dragFrom < 0 && rowHeight > 0) {
                                            dragFrom = i
                                            dragTo = i
                                            dragRowHeight = rowHeight
                                            dragOffset = 0f
                                        }
                                    },
                                    onDragEnd = {
                                        if (dragFrom == i) {
                                            if (latestCanEdit && queue == latestQueue && dragTo != i) move(i, dragTo)
                                            resetDrag()
                                        }
                                    },
                                    onDragCancel = { if (dragFrom == i) resetDrag() },
                                    onDrag = { _, amt ->
                                        if (dragFrom == i) {
                                            val row = dragRowHeight.toFloat()
                                            dragOffset = (dragOffset + amt.y).coerceIn(-i * row, (queue.lastIndex - i) * row)
                                            dragTo = i + (dragOffset / row).roundToInt()
                                        }
                                    },
                                )
                            } else Modifier,
                        )
                    }
                }
            }
        }
    }

    if (confirmClear && canClear) {
        AlertDialog(
            onDismissRequest = { confirmClear = false },
            title = { Text("清空等待队列？") },
            text = { Text("将移除 ${queue.size} 首等待歌曲。当前歌曲会继续保留。") },
            containerColor = C.Card,
            titleContentColor = C.Text,
            textContentColor = C.TextDim,
            dismissButton = { TextButton(onClick = { confirmClear = false }) { Text("取消", color = C.TextDim) } },
            confirmButton = {
                TextButton(onClick = { confirmClear = false; onClear() }) { Text("清空", color = C.Danger) }
            },
        )
    }
}

@Composable
private fun NowPlayingCard(st: AppState, playhead: State<Int>, enabled: Boolean, onSkipNext: () -> Unit) {
    val status = when {
        st.playing -> "演唱中"
        st.posMs > 0 -> "已暂停"
        else -> "待演唱"
    }
    val statusColor = if (st.playing) C.Warn else C.TextDim
    val hasNext = st.queue.isNotEmpty()
    Row(
        Modifier.fillMaxWidth().padding(bottom = 14.dp).clip(RoundedCornerShape(16.dp))
            .background(Brush.verticalGradient(listOf(C.Accent.copy(alpha = 0.10f), C.Accent.copy(alpha = 0.02f))))
            .border(1.5.dp, C.Accent, RoundedCornerShape(16.dp)).padding(horizontal = 15.dp, vertical = 14.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.padding(bottom = 5.dp)) {
                Box(Modifier.size(7.dp).clip(CircleShape).background(statusColor))
                Text(status, color = statusColor, fontSize = F.tiny, fontWeight = FontWeight.Bold)
            }
            Text(st.nowTitle, color = C.Text, fontSize = F.cardTitle, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(st.nowArtist, color = C.TextDim, fontSize = F.sub, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(top = 2.dp))
            SmoothProgressBar(
                progress = { if (st.durMs > 0) playhead.value.toFloat() / st.durMs else 0f },
                modifier = Modifier.padding(top = 10.dp), track = Color.White.copy(alpha = 0.10f),
            )
        }
        if (hasNext) {
            Box(
                Modifier.size(48.dp).clip(CircleShape).background(C.Accent.copy(alpha = 0.15f))
                    .border(1.dp, C.Accent.copy(alpha = 0.4f), CircleShape)
                    .semantics { role = Role.Button; contentDescription = "播放下一首" }
                    .noRippleClick(enabled = enabled, onClick = onSkipNext),
                contentAlignment = Alignment.Center,
            ) { SkipNextIcon(if (enabled) C.Accent else C.TextDim, 22.dp) }
        } else {
            TextButton(onClick = onSkipNext, enabled = enabled) {
                Text("结束本首", color = if (enabled) C.TextDim else C.TextFaint, fontSize = F.sub)
            }
        }
    }
}

@Composable
private fun QueueRow(
    idx: Int,
    title: String,
    artist: String,
    dragging: Boolean,
    canEdit: Boolean,
    onMoveTop: () -> Unit,
    onDel: () -> Unit,
    handleModifier: Modifier,
) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
            .background(if (dragging) Color(0xFF232733) else C.Card)
            .border(1.dp, if (dragging) C.Accent else C.Stroke, RoundedCornerShape(14.dp))
            .padding(horizontal = 4.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(handleModifier.size(48.dp), contentAlignment = Alignment.Center) {
            DragHandleIcon(Color(0xFF4A4F5C), 18.dp)
        }
        Text("$idx", color = C.TextFaint, fontSize = F.rowTitle, fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(end = 6.dp))
        Column(Modifier.weight(1f)) {
            Text(title, color = C.Text, fontSize = F.rowTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(artist, color = C.TextDim, fontSize = F.sub, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(top = 2.dp))
        }
        QueueAction("置顶：$title", canEdit && idx > 1, onMoveTop) {
            ArrowUpIcon(if (canEdit && idx > 1) C.Accent else C.TextFaint, 20.dp)
        }
        QueueAction("移除：$title", canEdit, onDel) { CloseIcon(C.TextDim, 18.dp) }
    }
}

@Composable
private fun QueueAction(label: String, enabled: Boolean, onClick: () -> Unit, icon: @Composable () -> Unit) {
    Box(
        Modifier.size(48.dp).semantics { role = Role.Button; contentDescription = label }
            .noRippleClick(enabled = enabled, onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Box(Modifier.size(38.dp).clip(RoundedCornerShape(10.dp)).background(C.CardAlt), contentAlignment = Alignment.Center) { icon() }
    }
}
