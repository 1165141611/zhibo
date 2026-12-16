package com.example.liveremote.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.liveremote.model.AppState
import com.example.liveremote.model.VoteAction
import com.example.liveremote.model.canControlVote
import com.example.liveremote.model.voteQueueLine
import com.example.liveremote.ui.components.SectionLabel
import com.example.liveremote.ui.components.ToggleSwitch
import com.example.liveremote.ui.components.noRippleClick
import com.example.liveremote.ui.theme.C
import com.example.liveremote.ui.theme.F

@Composable
internal fun SongVoteCard(st: AppState, onAction: (VoteAction, String) -> Unit) {
    val vote = st.songVote ?: return
    val toggle = if (vote.visible) VoteAction.HIDE else VoteAction.SHOW
    val primary = if (vote.locked) VoteAction.SCHEDULE else VoteAction.LOCK
    val canReset = st.canControlVote(VoteAction.RESET, vote.token)
    var confirmReset by remember(vote.token, canReset) { mutableStateOf(false) }
    val status = when {
        !st.connected -> "与电脑断开，等待重连"
        vote.token.isBlank() -> "正在同步点歌榜…"
        vote.round == 0 -> "尚未开榜"
        vote.locked -> "已截止"
        !vote.visible || !vote.stageConnected -> "已暂停"
        else -> "投票中"
    }
    val hint = when {
        !st.connected || vote.token.isBlank() -> ""
        vote.hint.isNotBlank() -> vote.hint
        !vote.stageConnected && vote.round == 0 -> "先在电脑「场控」连接直播间"
        !vote.stageConnected && !vote.locked -> "场控断开，重连后可继续投票"
        !vote.stageConnected -> "场控断开，重连后可开新轮"
        !vote.available -> "在电脑「曲库管理」勾选歌单后可开新轮"
        !vote.visible && vote.round > 0 -> if (vote.locked) "重新开启可查看本轮结果" else "重新开启可继续本轮投票"
        else -> ""
    }
    SectionLabel("评论点歌", Modifier.padding(top = 22.dp, bottom = 12.dp))
    val shape = RoundedCornerShape(16.dp)
    Column(
        Modifier.fillMaxWidth().background(C.Card, shape).border(1.dp, C.Stroke, shape).padding(15.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("开启点歌榜", color = C.Text, fontSize = F.body, modifier = Modifier.weight(1f))
            ToggleSwitch(vote.visible, { onAction(toggle, vote.token) }, "开启点歌榜",
                enabled = st.canControlVote(toggle, vote.token))
        }
        Column(
            Modifier.fillMaxWidth().background(C.Bg, RoundedCornerShape(10.dp)).padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            val summary = if (vote.round > 0) "第 ${vote.round} 轮 · $status" else status
            Text(summary, color = if (vote.visible && !vote.locked && vote.stageConnected) C.Accent else C.TextDim,
                fontSize = F.sub)
            if (vote.round > 0) {
                val first = when {
                    vote.title.isBlank() -> if (vote.locked) "本轮无人投票" else "等待投票"
                    vote.locked -> "本轮第一　《${vote.title}》"
                    else -> "暂列第一　《${vote.title}》"
                }
                Text(first, color = C.Text, fontSize = F.rowTitle, fontWeight = FontWeight.Bold,
                    maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            if (hint.isNotBlank()) Text(hint, color = C.Warn, fontSize = F.sub)
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            val label = when {
                vote.scheduled -> "已设为下一首"
                vote.locked -> "设为下一首"
                else -> "截止投票"
            }
            VoteButton(label, st.canControlVote(primary, vote.token), Modifier.weight(1f), primary = true) {
                onAction(primary, vote.token)
            }
            VoteButton("重置开新轮", canReset, Modifier.weight(1f)) { confirmReset = true }
        }
        if (st.connected && vote.round > 0) {
            Text(st.voteQueueLine, color = C.TextDim, fontSize = F.sub,
                maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
    if (confirmReset && canReset) {
        AlertDialog(
            onDismissRequest = { confirmReset = false },
            title = { Text("开始新一轮投票？") },
            text = { Text("将清空第 ${vote.round} 轮票数，重置每人的投票额度并自动开榜。已排好的下一首会保留。") },
            containerColor = C.Card, titleContentColor = C.Text, textContentColor = C.TextDim,
            dismissButton = { TextButton(onClick = { confirmReset = false }) { Text("取消", color = C.TextDim) } },
            confirmButton = {
                TextButton(onClick = {
                    confirmReset = false
                    onAction(VoteAction.RESET, vote.token)
                }) { Text("开新一轮", color = C.Danger) }
            },
        )
    }
}

@Composable
private fun VoteButton(label: String, enabled: Boolean, modifier: Modifier, primary: Boolean = false,
                       onClick: () -> Unit) {
    val accent = primary && enabled
    Box(
        modifier.heightIn(min = 48.dp).clip(RoundedCornerShape(11.dp))
            .background(if (accent) C.Accent else C.CardAlt)
            .semantics { role = Role.Button }
            .noRippleClick(enabled, onClick).padding(horizontal = 4.dp, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(label, fontWeight = FontWeight.Bold, fontSize = F.body,
            color = if (!enabled) C.TextFaint else if (accent) C.OnAccent else C.Text)
    }
}
