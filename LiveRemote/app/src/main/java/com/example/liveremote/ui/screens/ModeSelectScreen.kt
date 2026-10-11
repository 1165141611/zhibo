package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.liveremote.model.Mode
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F

/** 首次启动的模式选择页(之后在设置页可切换)。 */
@Composable
fun ModeSelectScreen(onPick: (Mode) -> Unit) {
    Column(Modifier.fillMaxSize().background(C.Bg).statusBarsPadding().padding(horizontal = 22.dp)) {
        Spacer(Modifier.height(64.dp))
        Text("选择直播模式", color = C.Text, fontSize = 26.sp, fontWeight = FontWeight.Bold)
        Text("之后可在设置页随时切换", color = C.TextDim, fontSize = F.body, modifier = Modifier.padding(top = 6.dp, bottom = 30.dp))
        ModeCard(
            title = "电脑直播", desc = "遥控电脑上的 K歌 播放器:点歌 / 队列 / 声卡场景 / 绿幕歌词,伴奏由电脑播放。",
            accent = true,
        ) { onPick(Mode.PC) }
        Spacer(Modifier.height(16.dp))
        ModeCard(
            title = "手机直播", desc = "本机播放伴奏(AUX 进声卡),歌词 / 音准线在手机上看;需先连电脑同步曲库,之后可离线用。",
            accent = false,
        ) { onPick(Mode.PHONE) }
    }
}

@Composable
private fun ModeCard(title: String, desc: String, accent: Boolean, onClick: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(18.dp))
            .background(if (accent) C.Accent else C.Card)
            .border(1.dp, if (accent) androidx.compose.ui.graphics.Color.Transparent else C.Stroke2, RoundedCornerShape(18.dp))
            .noRippleClick { onClick() }.padding(20.dp),
    ) {
        Text(title, color = if (accent) C.OnAccent else C.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold)
        Text(desc, color = if (accent) C.OnAccent.copy(alpha = 0.85f) else C.TextDim, fontSize = F.sub,
            modifier = Modifier.padding(top = 8.dp))
    }
}
