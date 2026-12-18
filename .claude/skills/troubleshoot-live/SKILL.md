---
name: troubleshoot-live
description: 排查 zhibo 项目的伴奏无声、绿幕字幕、播放器启动、Windows 场控预览、抖音互动和礼物显示故障。适用于直播伴侣直接推流。
---

# 直播故障排查

先分清出了问题的是直播伴侣的推流素材、主播本机的场控看板，还是遥控与播放器。先做只读检查，避免中断正在进行的直播。解释器和声卡约束见 [CLAUDE.md](../../../CLAUDE.md)，历史排障见 [DEV_LOG](../../../live-remote/DEV_LOG.md)。

## 遥控与播放器探活

若用户要求启动或重启正式电脑端，遵守[电脑端启停规则](../../../CLAUDE.md#电脑端启停)。从仓库根目录运行 `python -X utf8 live-remote/pc-service/launch_desktop.py`，核对监听进程来自当前桌面的资源管理器，再读取下方状态。脚本不会停止已有服务。

下列代码读取本机遥控状态。核对开榜、飘屏、场控连接与待唱版本支持情况，无需输出令牌或清单内容。独立看板无需启动遥控服务。

```python
import json
from websockets.sync.client import connect
try:
    with connect('ws://127.0.0.1:8765/ws', open_timeout=4) as ws:
        m = json.loads(ws.recv(timeout=4))
    print('k_playing', m.get('k_playing'), 'k_pos', m.get('k_pos'), 'player_visible', m.get('player_visible'))
    vote = m.get('song_vote') or {}
    print('song_vote', {k: vote.get(k) for k in ('connected', 'available', 'round', 'visible', 'locked')})
    fly = m.get('gift_fly') or {}
    print('gift_fly', {k: fly.get(k) for k in ('connected', 'enabled')})
    print('支持待唱', bool(m.get('pending_version')))
except Exception as e:
    print('pc-service 连不上', e)
```

在 PowerShell 用 `Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" | Select-Object ProcessId, CommandLine` 区分 `server.py`（电脑服务）和 `player.py`（K 歌播放器）。[桌面快捷方式](../../../live-remote/README.md#桌面快捷方式)直接使用 `pythonw.exe`，启动日志在 `live-remote/pc-service/server.log`。若仍弹出终端，检查快捷方式是否还指向 `run_server.bat`。直播中关闭该终端可能中断服务。

## 分支

### ▶ 场控、评论或收礼异常

先确认是[控制台场控还是独立模式](../../../live-remote/pc-service/dy_view/README.md#入口和生命周期)。在控制台打开的看板按 Esc 只关全屏，独立 `--dy` 看板退出时也关网页。

| 现象 | 先查什么 |
|---|---|
| 有预览但没互动，或「打开单屏看板」不可用 | 看「场控 → 抖音网页」状态。「服务就绪」只代表遥控服务启动。点「显示网页」检查本场直播和登录，若在个人主页，刷新后点直播头像。等待推送变成「已连接」。 |
| 已连接但看板打不开或自动关闭 | 先恢复直播伴侣主窗口。核对 `mate_source.find_main` 是否找到预览和 `mate_thumbnail` 的 DWM 裁切。仅收互动时网页视频不播放是正常的。 |
| 缺表情、等级或灯牌 | 让网页保持未最小化，核对该条推送自带的等级和图标、可用栏宽，再查 `mate_palette.py`、`mate_art.py`。不要清理 WebView2 登录配置。 |
| 看不到人数或部分评论 | 先看「场控 → 直播互动」的演唱保护开关和 `k_playing`。两者都开启时隐藏人数并过滤命中屏蔽词的评论。暂停后恢复最新人数，已拦截的新评论不补回。 |
| 礼物缺失、总价或件数不符 | 看「互动设置 → 礼物门槛 → 收到礼物」。0 显示全部，正值须由单行合并总价严格超过。按[连击、单价和合并规则](../../../live-remote/pc-service/dy_view/README.md#礼物去重与定价)核对新增件数、同款 ID、3 秒间隔和单价。 |
| 右下方没有送礼点歌清单 | 评论区已取消送礼标记。检查独立的「送礼点歌」门槛，默认同一行须超过 20 抖币。达标后同一账号再评论歌单里的歌名才显示清单。缺账号 ID 不按昵称关联。上栏隐藏礼物和关榜不影响提醒。歌名截断为两行后本单停止追加。 |
| 手机看不到待唱 | 仅「电脑直播」模式有此页。确认电脑端支持 `pending_version` 且使用控制台场控。只有礼物达标后首次有效点歌才入列，手机按份数统计。提示同步失败时检查局域网 HTTP 和 `/ws` 连接，参考[手机待唱清单](../../../live-remote/README.md#手机待唱清单)。 |
| 礼物没有飘屏 | 同时核对 `gift_fly.enabled`、`gift_fly.connected`、绿幕显隐、飘屏门槛和采集范围。首次加载图标最多等 8 秒。实播时不要用模拟送礼做排查，模拟也会出现在推流画面。 |
| 评论未计票或未进清单 | 核对[本轮歌单、投票额度](../../../live-remote/README.md#评论点歌榜)和[排除词及复盘记录](../../../live-remote/README.md#送礼点歌与复盘)。命中点歌排除词或被演唱保护拦截时，两处都不采纳。每人每曲三票的限制只影响榜单。复盘含原评论，留在本机核对。 |
| 看板有排名，观众看不到 | 核对 `song_vote.visible`、绿幕播放器显隐和直播伴侣的窗口捕获裁剪范围。榜单位置沿用上次拖动结果，新配置默认在滚动歌单下方靠左。绿幕显示前三名，看板显示前五名。排障无需重置轮次。 |

优先用[离线测试](../../../live-remote/pc-service/dy_view/README.md#验证与更新)复现。返回个人主页、换房或关闭网页会清空记录。排障不需要观众再送礼、提供登录凭据或原始消息帧。

### ▶ 播放器没声音
1. 打开「管理 → 设置 → 声音输出」，核对「K 歌伴奏」。托管播放器在 `karaoke-player/audio_output.py` 中按完整名称解析 WASAPI 输出。自动模式优先原声卡 1/2，否则跟随系统默认。手选设备不存在或有重名时需重选，伴奏下次载歌生效。
2. Windows `VIRTUAL REC 3/4` 录音端点音量被归零(pycaw 查)——推流采集链路的关口,曾被误伤归零致全链静音。
3. 在仓库根目录运行 `python karaoke-player/audio_output.py` 查看设备和默认输出，不播放测试音。不要复用上次的设备编号。
4. 采集链路:音乐→`PLAYBACK 1/2`→Studio One「他人听」总线→ASIO `PLAYBACK 3/4`→`VIRTUAL REC 3/4`→直播伴侣主麦克风。逐段核对,别往 `PLAYBACK 3/4` 直接灌音频(麦克风监听,会回授炸麦)。

### ▶ 字幕不显示(直播伴侣窗口捕获 + 绿幕)
- **播放器在放吗**。采样两次看 `k_pos` 有没有走。载入后停在开头待唱时，歌词、音准线和标题卡暂不显示，歌单和礼物菜单仍按各自开关显示。中途暂停会保留当前画面。
- **窗口捕获对不对**:直播伴侣里「窗口捕获」素材要绑到 K歌播放器窗(标题 `KaraokePlayer`);播放器被隐藏(`khide`)或最小化 → 捕获不到,先 `kshow` 让窗口出来。
- **绿幕色键**:直播伴侣里给该窗口捕获素材加「色度键/绿幕」,抠掉播放器绿底;没加或键色不对 → 满屏绿或抠不干净。
- **绿底 + 显示态**:播放器需处于显示态且渲染绿底(非透明底),捕获才有内容。

### ▶ 播放器没拉起 / 崩了
- pc-service 托管播放器为子进程，查进程列表有没有 `player.py`。如果已退出，点「直播 → 绿幕歌词」可重新拉起并显示，普通 `kshow` 只对尚在运行的播放器有效。
- 先查 `live-remote/pc-service/server.log`。需要独立复现时，离线使用 `python -X utf8 karaoke-player/player.py --auto-output --paused --no-smtc`。独立调试依赖默认曲目，托管模式可空载启动。详见[播放器说明](../../../karaoke-player/README.md#运行)。

## 修完
- 说明根因、改动和验证结果。重启服务会中断遥控、播放器、试听及场控会话，先确认重启时机和待恢复的状态。
- 若是新坑,提示补进 `live-remote/DEV_LOG.md`。
