package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.paneTitle
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.liveremote.model.Song
import com.example.liveremote.ui.components.CheckIcon
import com.example.liveremote.ui.components.CloseIcon
import com.example.liveremote.ui.components.PlusIcon
import com.example.liveremote.ui.components.SearchIcon
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.unit.IntOffset
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

private const val PICKER_PAGE = 60   // 触底分页:每批追加渲染的曲目数
private val SEARCH_SEPARATOR = Regex("[\\s\\u3000]+")

@Composable
fun PickerSheet(
    library: List<Song>,
    connected: Boolean,
    isPhone: Boolean,
    onAdd: (Song) -> Boolean,
    onClose: () -> Unit,
) {
    var query by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()
    val focus = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    val terms = remember(query) { query.trim().split(SEARCH_SEPARATOR).filter { it.isNotEmpty() } }
    val filtered = remember(terms, library) {
        if (terms.isEmpty()) library else library.filter { song ->
            terms.all { term -> song.title.contains(term, ignoreCase = true) || song.artist.contains(term, ignoreCase = true) }
        }
    }

    // ── 触底分页:LazyColumn 只喂前 visible 条,滚近底部再追加一批 ──────────────
    // 大曲库一次性全喂,首开面板/搜索清空时的整表 diff+测量会掉帧;分页后列表任何时刻都很轻。
    // 搜索词一变自动回到首批顶部。追加后若仍在底部附近(shown.size 变了)
    // effect 会再跑一轮继续追加,直到离开底部或全部显示,不会卡在"差几条不加载"。
    val listState = rememberLazyListState()
    var visible by remember(terms) { mutableIntStateOf(PICKER_PAGE) }
    val shown = if (filtered.size <= visible) filtered else filtered.subList(0, visible)
    val nearBottom by remember {
        derivedStateOf {
            val info = listState.layoutInfo
            (info.visibleItemsInfo.lastOrNull()?.index ?: -1) >= info.totalItemsCount - 6
        }
    }
    LaunchedEffect(nearBottom, shown.size, filtered.size) {
        if (nearBottom && visible < filtered.size) visible += PICKER_PAGE
    }
    LaunchedEffect(terms) { listState.scrollToItem(0) }

    // 下拉收起:dragY 用 Animatable 存位移,面板用 **lambda 版 offset{}** 读它——位移只在布局放置
    // 阶段读取,拖动全程零重组(符合"性能红线":高频值不进组合阶段);蒙层淡出同理走 graphicsLayer{}。
    // 手势只挂在头部(把手+标题行),不与列表滚动抢事件。
    val dragY = remember { Animatable(0f) }
    var sheetHeight by remember { mutableIntStateOf(0) }
    fun dismiss() {
        focus.clearFocus()
        keyboard?.hide()
        scope.launch {
            val h = if (sheetHeight > 0) sheetHeight.toFloat() else 2000f
            dragY.animateTo(h, tween(160))
            onClose()
        }
    }

    Box(Modifier.fillMaxSize()) {
        // 蒙层(随下拉按比例淡出)
        Box(Modifier.fillMaxSize()
            .graphicsLayer {
                alpha = if (sheetHeight > 0) (1f - dragY.value / sheetHeight).coerceIn(0f, 1f) else 1f
            }
            .background(Color.Black.copy(alpha = 0.55f))
            .pointerInput(Unit) { detectTapGestures { dismiss() } })
        // 键盘弹出时留出输入窗口，点歌结果仍可滚动。
        Column(
            Modifier.align(Alignment.BottomCenter).imePadding().fillMaxWidth().fillMaxHeight(0.84f)
                .onSizeChanged { sheetHeight = it.height }
                .offset { IntOffset(0, dragY.value.roundToInt().coerceAtLeast(0)) }
                .clip(RoundedCornerShape(topStart = 22.dp, topEnd = 22.dp)).background(Color(0xFF101219))
                // 吃掉面板内的空白点击,别穿透到背后蒙层导致误关闭
                .pointerInput(Unit) { detectTapGestures { } }
                .navigationBarsPadding()
                .semantics { paneTitle = "点歌" },
        ) {
            // 头部拖拽区:把手 + 标题行。下拉超 1/4 高度或快甩即收起,否则弹回。
            Column(
                Modifier.fillMaxWidth().draggable(
                    orientation = Orientation.Vertical,
                    state = rememberDraggableState { delta ->
                        scope.launch { dragY.snapTo((dragY.value + delta).coerceAtLeast(0f)) }
                    },
                    onDragStopped = { velocity ->
                        if (velocity > 1500f || (sheetHeight > 0 && dragY.value > sheetHeight * 0.25f)) {
                            dismiss()
                        } else {
                            dragY.animateTo(0f, tween(180))
                        }
                    },
                ),
            ) {
                Box(Modifier.fillMaxWidth().padding(top = 10.dp), contentAlignment = Alignment.Center) {
                    Box(Modifier.size(width = 40.dp, height = 4.dp).clip(RoundedCornerShape(2.dp)).background(Color(0xFF3A3F4C)))
                }
                Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 12.dp, top = 2.dp, bottom = 4.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    Text("点歌", color = C.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold)
                    Box(Modifier.weight(1f))
                    Box(
                        Modifier.size(48.dp).semantics { role = Role.Button; contentDescription = "关闭点歌" }
                            .noRippleClick { dismiss() },
                        contentAlignment = Alignment.Center,
                    ) {
                        Box(Modifier.size(36.dp).clip(CircleShape).background(C.Card), contentAlignment = Alignment.Center) {
                            CloseIcon(C.Text, 18.dp)
                        }
                    }
                }
            }
            // 搜索框
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp).clip(RoundedCornerShape(14.dp)).background(C.Card)
                    .border(1.dp, C.Stroke2, RoundedCornerShape(14.dp)).heightIn(min = 48.dp)
                    .padding(start = 14.dp, end = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                SearchIcon(C.TextDim, 20.dp)
                BasicTextField(
                    value = query, onValueChange = { query = it },
                    textStyle = TextStyle(color = C.Text, fontSize = 15.sp),
                    cursorBrush = SolidColor(C.Accent), singleLine = true,
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { focus.clearFocus(); keyboard?.hide() }),
                    modifier = Modifier.weight(1f).padding(start = 10.dp, end = 10.dp)
                        .semantics { contentDescription = "搜索曲库" },
                    decorationBox = { inner ->
                        Box(Modifier.heightIn(min = 48.dp), contentAlignment = Alignment.CenterStart) {
                            if (query.isEmpty()) Text("搜歌名或歌手", color = C.TextDim, fontSize = F.body, maxLines = 1)
                            inner()
                        }
                    },
                )
                if (query.isNotEmpty()) {
                    Box(
                        Modifier.size(48.dp).semantics { role = Role.Button; contentDescription = "清空搜索" }
                            .noRippleClick { query = "" },
                        contentAlignment = Alignment.Center,
                    ) { CloseIcon(C.TextDim, 20.dp) }
                }
            }
            if (!connected) {
                Text(
                    "与电脑断开，连接后即可点歌", color = C.Warn, fontSize = F.sub,
                    modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 10.dp),
                )
            }
            val section = if (terms.isEmpty()) "曲库" else "搜索结果"
            Text("$section · ${filtered.size}", color = C.TextDim, fontSize = F.pill, fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(start = 16.dp, top = 10.dp, bottom = 8.dp))
            LazyColumn(state = listState, modifier = Modifier.fillMaxWidth().weight(1f).padding(horizontal = 16.dp)) {
                if (filtered.isEmpty()) {
                    item("__empty") {
                        val message = when {
                            !connected -> "连接电脑后加载曲库"
                            terms.isNotEmpty() -> "没有匹配的歌曲，试试其他关键词"
                            isPhone -> "曲库为空，可在设置中同步歌曲"
                            else -> "暂无歌曲，请在电脑端检查曲库"
                        }
                        Text(message, color = C.TextDim, fontSize = F.body, textAlign = TextAlign.Center,
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 24.dp))
                    }
                }
                items(shown, key = { it.mid }) { s ->
                    SongRow(s, connected, onAdd)
                }
                if (shown.size < filtered.size) {
                    item("__load_more") {   // 还有未渲染的 → 触底提示行(滚到它附近就自动追加)
                        Text(
                            "上滑加载更多 · ${shown.size}/${filtered.size}",
                            color = C.TextDim, fontSize = F.sub, textAlign = TextAlign.Center,
                            modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp),
                        )
                    }
                }
                item { Box(Modifier.height(22.dp)) }
            }
        }
    }
}

@Composable
private fun SongRow(s: Song, connected: Boolean, onAdd: (Song) -> Boolean) {
    var feedback by remember { mutableIntStateOf(0) }
    LaunchedEffect(feedback) {
        if (feedback > 0) {
            delay(1200)
            feedback = 0
        }
    }
    Row(
        Modifier.fillMaxWidth().padding(bottom = 10.dp).clip(RoundedCornerShape(14.dp)).background(C.Card)
            .border(1.dp, C.Stroke, RoundedCornerShape(14.dp)).padding(horizontal = 14.dp, vertical = 13.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(s.title, color = C.Text, fontSize = F.rowTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text(s.artist, color = C.TextDim, fontSize = F.sub, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(top = 2.dp))
        }
        // 点歌次数(列表默认按它倒序;0 次不显示,免得整片"0次"噪音)
        if (s.plays > 0) {
            Text("${s.plays}次", color = C.TextDim, fontSize = F.sub,
                modifier = Modifier.padding(end = 10.dp))
        }
        Box(
            Modifier.size(48.dp).semantics {
                role = Role.Button
                contentDescription = "点歌：${s.title}"
            }.noRippleClick(enabled = connected) { if (onAdd(s)) feedback++ },
            contentAlignment = Alignment.Center,
        ) {
            val color = when {
                !connected -> C.CardAlt
                feedback > 0 -> C.Ok
                else -> C.Accent
            }
            Box(Modifier.size(40.dp).clip(CircleShape).background(color), contentAlignment = Alignment.Center) {
                if (connected && feedback > 0) CheckIcon(C.OnAccent, 20.dp)
                else PlusIcon(if (connected) C.OnAccent else C.TextDim, 22.dp)
            }
        }
    }
}
