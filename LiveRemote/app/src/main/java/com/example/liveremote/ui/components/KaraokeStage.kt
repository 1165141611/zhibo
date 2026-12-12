package com.example.liveremote.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.liveremote.model.SongLyrics
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F
import kotlin.math.ceil

private const val GAP_FOR_DOTS = 8000     // 间隔≥8s 才显示引导圆点(与 PC 端一致)
private const val LEAD = 3500             // 提前全亮,最后 3.5s 才逐个熄灭
// 音准线几何:全部用 dp(在 DrawScope 里 .dp.toPx()),否则在高 DPI 手机上按设备像素算会又小又挤,
// 音符成一堆散点。DP_PER_SEC=60 → 每秒 60dp,时间密度与电脑端接近(约一屏 5~6 秒),不再散乱。
private const val DP_PER_SEC = 60f        // 横向:每秒像素(dp)
private const val HEAD_RATIO = 0.30f      // 播放头在音准区宽度的 30%(仿 PC,留出已唱历史)
private const val NOTE_H_DP = 10f         // 音符块高(dp)

/**
 * 演唱舞台:音准线最多 172dp，紧凑屏优先留出逐字歌词的高度。
 *
 * [playhead] 为帧驱动的本地插值播放头(见 [rememberPlayhead]):音准线在 Canvas 绘制作用域内读取,
 * 每帧只重绘;歌词经 `derivedStateOf` 仅在"当前行/已唱字数/圆点数"变化时重组。全程不引发整树重组。
 *
 * [lyrics] 为 null 时显示占位(后端尚未推送逐字/音高数据)。
 */
@Composable
fun KaraokeStage(
    playhead: State<Int>,
    title: String,
    artist: String,
    lyrics: SongLyrics?,
    modifier: Modifier = Modifier,
) {
    BoxWithConstraints(modifier) {
        val pitchHeight = minOf(172.dp, maxHeight * 0.45f)
        val lineSpacing = if (maxHeight < 280.dp) 8.dp else 16.dp
        Column(Modifier.fillMaxSize()) {
            if (pitchHeight >= 44.dp) PitchArea(playhead, title, artist, lyrics, pitchHeight)
            Box(Modifier.fillMaxWidth().weight(1f), contentAlignment = Alignment.Center) {
                if (lyrics == null) LyricPlaceholder(title)
                else LyricArea(playhead, lyrics, lineSpacing)
            }
        }
    }
}

@Composable
private fun PitchArea(playhead: State<Int>, title: String, artist: String, lyrics: SongLyrics?, height: Dp) {
    val timeline = remember(lyrics) { PitchTimeline(lyrics?.notes.orEmpty()) }
    Box(
        Modifier
            .fillMaxWidth()
            .height(height)
            .background(Brush.verticalGradient(listOf(C.StageTop, C.StageBottom)))
    ) {
        Spacer(Modifier.fillMaxSize().drawWithCache {
            val w = size.width
            val h = size.height
            val headX = w * HEAD_RATIO
            val pxPerMs = DP_PER_SEC.dp.toPx() / 1000f
            val minWidth = 3.dp.toPx()
            // 保守扩一毫秒，边界由与原来相同的像素判断裁掉。
            val historyMs = ceil(headX / pxPerMs).toInt() + 1
            val futureMs = ceil((w - headX) / pxPerMs).toInt() + 1
            val minWidthMs = ceil(minWidth / pxPerMs).toInt()
            val noteH = NOTE_H_DP.dp.toPx()
            val padV = 16.dp.toPx()
            val usableH = (h - noteH - padV * 2).coerceAtLeast(1f)
            val r = CornerRadius(noteH / 2f, noteH / 2f)
            val guideColor = Color.White.copy(alpha = 0.04f)
            val headWidth = 2.dp.toPx()
            val headRadius = 4.dp.toPx()
            val headCenter = Offset(headX, 10.dp.toPx())
            onDrawBehind {
                val posMs = playhead.value  // 播放头只在绘制时读取，不使几何缓存失效。
                drawLine(guideColor, Offset(0f, h * 0.33f), Offset(w, h * 0.33f))
                drawLine(guideColor, Offset(0f, h * 0.66f), Offset(w, h * 0.66f))
                val first = timeline.firstVisibleIndex(posMs.toLong() - historyMs, minWidthMs)
                val end = timeline.indexAfterStart(posMs.toLong() + futureMs)
                for (index in first until end) {
                    val note = timeline.notes[index]
                    val x = headX + (note.startMs.toLong() - posMs) * pxPerMs
                    val width = (note.durMs * pxPerMs).coerceAtLeast(minWidth)
                    if (x + width < 0f || x > w) continue
                    // 音高上下留白；白色未唱，播放头左侧叠加青色。
                    val top = padV + (1f - (0.12f + note.pitch * 0.76f)) * usableH
                    val topLeft = Offset(x, top)
                    val noteSize = Size(width, noteH)
                    drawRoundRect(C.LyricWhite, topLeft, noteSize, r)
                    if (x < headX) {
                        val sungW = (headX - x).coerceIn(0f, width)
                        clipRect(left = x, top = 0f, right = x + sungW, bottom = h) {
                            drawRoundRect(C.Accent, topLeft, noteSize, r)
                        }
                    }
                }
                drawLine(C.Accent, Offset(headX, 0f), Offset(headX, h), strokeWidth = headWidth)
                drawCircle(C.Accent, radius = headRadius, center = headCenter)
            }
        })
        // 前奏或无音符时显示歌名；只有可见性变化才重组。
        val nearNote by remember(playhead, timeline) {
            derivedStateOf { timeline.isNearNote(playhead.value) }
        }
        if (title.isNotBlank() && !nearNote) {
            Text(
                "♪ $title - $artist",
                color = C.TextFaint, fontSize = F.sub, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.align(Alignment.BottomCenter).padding(start = 12.dp, end = 12.dp, bottom = 12.dp),
            )
        }
    }
}

@Composable
private fun LyricPlaceholder(title: String) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(
            if (title.isBlank()) "🎤 卡拉OK字幕" else "🎤 $title",
            color = C.Text, fontSize = 22.sp, fontWeight = FontWeight.Bold,
        )
        Text("暂无歌词和音准线", color = C.TextDim, fontSize = F.sub)
    }
}

/** 从播放头派生出的离散渲染量:仅当这些值变化时歌词区才重组(每秒寥寥数次)。 */
private data class LyricSnap(
    val curIdx: Int,
    val showDots: Boolean,
    val lit: Int,
    val sungChars: Int,
)

@Composable
private fun LyricArea(playhead: State<Int>, lyrics: SongLyrics, lineSpacing: Dp) {
    val lines = lyrics.lines
    if (lines.isEmpty()) { LyricPlaceholder(""); return }

    val timeline = remember(lines) { LyricTimeline(lines) }
    val snap by remember(playhead, timeline) {
        derivedStateOf {
            val posMs = playhead.value
            val curIdx = timeline.lineIndexAt(posMs)
            val cur = lines[curIdx]
            val prevEnd = if (curIdx == 0) 0 else lines[curIdx - 1].endMs
            val gap = cur.startMs - prevEnd
            val inPre = posMs < cur.startMs
            val showDots = inPre && gap >= GAP_FOR_DOTS
            val remain = cur.startMs - posMs
            val lit = when {
                !showDots -> 0
                remain >= LEAD -> 4
                else -> ceil(remain.toFloat() / LEAD * 4).toInt().coerceIn(0, 4)
            }
            val sungChars = if (inPre) 0 else cur.chars.count { posMs >= it.startMs }
            LyricSnap(curIdx, showDots, lit, sungChars)
        }
    }

    val cur = lines[snap.curIdx]
    val next = lines.getOrNull(snap.curIdx + 1)
    val currentText = remember(cur) { cur.text }
    val nextText = remember(next) { next?.text.orEmpty() }
    val charEnds = remember(cur) {
        IntArray(cur.chars.size + 1).apply {
            cur.chars.forEachIndexed { index, char -> this[index + 1] = this[index] + char.text.length }
        }
    }
    val highlighted = remember(currentText, charEnds, snap.sungChars) {
        buildAnnotatedString {
            append(currentText)
            val sungEnd = charEnds[snap.sungChars]
            if (sungEnd > 0) addStyle(SpanStyle(color = C.Accent), start = 0, end = sungEnd)
        }
    }

    Column(
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(lineSpacing),
        modifier = Modifier.fillMaxWidth().padding(horizontal = 20.dp),
    ) {
        if (snap.showDots) {
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
                repeat(4) { i ->
                    Box(Modifier.size(11.dp).clip(CircleShape).background(if (i < snap.lit) C.Accent else C.Stroke2))
                }
            }
        }
        // 当前行逐字(整字高亮,已唱=青色)
        Text(
            highlighted,
            color = C.LyricWhite,
            style = TextStyle(fontSize = F.lyricBig, fontWeight = FontWeight.Bold),
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
        )
        // 下一行
        Text(nextText, color = C.TextDim, fontSize = F.lyricNext,
            textAlign = androidx.compose.ui.text.style.TextAlign.Center)
    }
}
