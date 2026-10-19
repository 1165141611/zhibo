package com.example.liveremote.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.font.FontWeight
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F
import kotlinx.coroutines.delay

/**
 * 红外按键的"按下闪一下"反馈:发射是瞬时动作、没有可回读的状态,所以点击后把该键整块青色高亮 ~180 ms
 * (叠加在 noRippleClick 的缩放/高亮之上),明确告诉用户"这一下发出去了"。
 */
class IrFlash internal constructor() {
    var key by mutableStateOf<String?>(null); internal set
    var seq by mutableIntStateOf(0); internal set
    fun trigger(k: String) { key = k; seq++ }
}

@Composable
fun rememberIrFlash(durationMs: Long = 180): IrFlash {
    val f = remember { IrFlash() }
    LaunchedEffect(f.seq) { if (f.key != null) { delay(durationMs); f.key = null } }
    return f
}

/**
 * 红外键:[enabled]=已录码;[selected]=互斥保持态(如 原音/唱歌);[flashing]=刚按下的瞬时高亮。
 * 默认/选中/闪烁三态配色与演唱页声卡场景按钮一致(青底白字=选中)。
 */
@Composable
fun IrKeyButton(
    label: String,
    enabled: Boolean,
    selected: Boolean,
    flashing: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    height: Dp = 54.dp,
    fontSize: TextUnit = F.body,
    radius: Dp = 14.dp,
) {
    val lit = enabled && (selected || flashing)
    Box(
        modifier.height(height).clip(RoundedCornerShape(radius))
            .background(if (!enabled) C.Card.copy(alpha = 0.4f) else if (lit) C.Accent else Color(0xFF1A1D25))
            .border(1.dp, if (!enabled) C.Stroke else if (lit) Color.Transparent else C.Stroke2, RoundedCornerShape(radius))
            .noRippleClick(enabled = enabled) { onClick() },
        contentAlignment = Alignment.Center,
    ) {
        Text(label, color = if (!enabled) C.TextFaint else if (lit) C.OnAccent else Color(0xFF9AA0B0),
            fontSize = fontSize, fontWeight = FontWeight.Bold)
    }
}
