package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.liveremote.sync.SyncManager
import com.example.liveremote.sync.SyncPhase
import com.example.liveremote.sync.SyncProgress
import com.example.liveremote.ui.components.BackIcon
import com.example.liveremote.ui.components.SectionLabel
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F

/** 曲库同步页(手机直播模式):进度 / 速度 / 预计剩余 / 开始·取消 / 导出歌单(复制到剪贴板)/ 删除 PC 已移除。 */
@Composable
fun SyncScreen(
    p: SyncProgress,
    host: String,
    localCount: Int,
    freeBytes: Long,
    setlistCount: Int,
    onStart: () -> Unit,
    onCancel: () -> Unit,
    onExportSetlist: () -> Unit,
    onDeleteRemoved: () -> Unit,
    onClose: () -> Unit,
) {
    Column(Modifier.fillMaxSize().background(C.Bg).statusBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(40.dp).clip(CircleShape).background(C.Card).noRippleClick { onClose() },
                contentAlignment = Alignment.Center) { BackIcon(C.Text, 22.dp) }
            Text("  曲库同步", color = C.Text, fontSize = 20.sp, fontWeight = FontWeight.Bold)
        }
        Column(Modifier.padding(horizontal = 20.dp)) {
            Text("从电脑 $host 下载整个曲库到本机(裸 PCM 不压缩,约 120 MB/首;开播前同步完,别边直播边同步)",
                color = C.TextDim, fontSize = F.pill, modifier = Modifier.padding(bottom = 16.dp))

            SectionLabel("状态", Modifier.padding(bottom = 8.dp))
            val status = when (p.phase) {
                SyncPhase.Idle -> "本机已有 $localCount 首 · 可用空间 ${SyncManager.fmtMb(freeBytes)}"
                SyncPhase.Manifest -> "正在获取清单…"
                SyncPhase.Downloading -> "下载中:${p.currentTitle}"
                SyncPhase.Done -> if (p.total == 0) "曲库已是最新(${p.libraryCount} 首)" else "完成:${p.done}/${p.total} 首" + (if (p.failed > 0) ",失败 ${p.failed}" else "")
                SyncPhase.Error -> "出错:${p.error}"
                SyncPhase.Cancelled -> "已取消(已下载部分保留,下次继续)"
            }
            Text(status, color = if (p.phase == SyncPhase.Error) C.Danger else C.Text, fontSize = F.body,
                modifier = Modifier.padding(bottom = 14.dp))

            if (p.bytesTotal > 0) {
                val frac = (p.bytesDone.toDouble() / p.bytesTotal).coerceIn(0.0, 1.0).toFloat()
                Box(Modifier.fillMaxWidth().height(10.dp).clip(RoundedCornerShape(5.dp)).background(C.Stroke2)) {
                    Box(Modifier.fillMaxWidth(frac).fillMaxHeight().background(C.Accent))
                }
                val eta = if (p.speedBps > 0 && p.running) " · 预计剩余 ${fmtEta((p.bytesTotal - p.bytesDone) / p.speedBps)}" else ""
                Text("歌曲 ${p.done}/${p.total} · ${SyncManager.fmtMb(p.bytesDone)} / ${SyncManager.fmtMb(p.bytesTotal)}" +
                    (if (p.running) " · ${SyncManager.fmtMb(p.speedBps)}/s" else "") + eta,
                    color = C.TextDim, fontSize = F.pill, modifier = Modifier.padding(top = 8.dp, bottom = 14.dp))
            }

            if (p.running) {
                ActionButton("取消", C.Card, C.Danger, onCancel)
            } else {
                ActionButton("开始同步", C.Accent, C.OnAccent, onStart)
                // PC 歌单只读镜像(同步时随清单落 meta.json):一键复制歌名到剪贴板,一行一个,按电脑勾选次序
                ActionButton("导出歌单到剪贴板($setlistCount 首)", C.Card, C.Text, onExportSetlist)
            }

            if (p.removedOnPc.isNotEmpty() && !p.running) {
                Text("电脑上已移除 ${p.removedOnPc.size} 首:" + p.removedOnPc.take(5).joinToString("、") { it.title } +
                    (if (p.removedOnPc.size > 5) "…" else ""), color = C.TextDim, fontSize = F.pill, modifier = Modifier.padding(top = 20.dp))
                ActionButton("删除这 ${p.removedOnPc.size} 首本地文件", C.Card, C.Danger, onDeleteRemoved)
            }

            Text("曲库存在应用私有目录,卸载 App 会一并清空;重新同步约 10 分钟。", color = C.TextFaint, fontSize = F.pill,
                modifier = Modifier.fillMaxWidth().padding(top = 24.dp), textAlign = TextAlign.Center)
        }
    }
}

@Composable
private fun ActionButton(text: String, bg: androidx.compose.ui.graphics.Color, fg: androidx.compose.ui.graphics.Color, onClick: () -> Unit) {
    Box(
        Modifier.fillMaxWidth().padding(top = 12.dp).clip(RoundedCornerShape(14.dp)).background(bg)
            .border(1.dp, if (bg == C.Card) C.Stroke2 else androidx.compose.ui.graphics.Color.Transparent, RoundedCornerShape(14.dp))
            .noRippleClick { onClick() }.padding(15.dp),
        contentAlignment = Alignment.Center,
    ) { Text(text, color = fg, fontSize = 16.sp, fontWeight = FontWeight.Bold) }
}

private fun fmtEta(sec: Long): String = if (sec >= 60) "${sec / 60} 分 ${sec % 60} 秒" else "$sec 秒"
