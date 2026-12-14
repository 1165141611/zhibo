---
name: troubleshoot-live
description: 排查 zhibo 项目的伴奏无声、绿幕字幕、播放器启动、Windows 场控预览、抖音互动和礼物显示故障。适用于直播伴侣直接推流。
---

# 直播故障排查

先分清出了问题的是直播伴侣的推流素材、主播本机的场控看板，还是遥控与播放器。先做只读检查，避免中断正在进行的直播。解释器和声卡约束见 [CLAUDE.md](../../../CLAUDE.md)，历史排障见 [DEV_LOG](../../../live-remote/DEV_LOG.md)。

## 遥控与播放器探活

下列代码读取本机遥控状态。场控互动不经过这个接口，独立看板无需启动遥控服务。

```python
import json
from websockets.sync.client import connect
try:
    with connect('ws://127.0.0.1:8765/ws', open_timeout=4) as ws:
        m = json.loads(ws.recv(timeout=4))
    print('k_playing', m.get('k_playing'), 'k_pos', m.get('k_pos'), 'player_visible', m.get('player_visible'))
except Exception as e:
    print('pc-service 连不上', e)
```
+ 查进程(PowerShell):`Get-CimInstance Win32_Process -Filter "Name='python.exe'"` 里找 `server.py`(pc-service)/`player.py`(K歌播放器)。

## 分支

### ▶ 场控、评论或收礼异常

先确认是[控制台场控还是独立模式](../../../live-remote/pc-service/dy_view/README.md#入口和生命周期)。在控制台打开的看板按 Esc 只关全屏，独立 `--dy` 看板退出时也关网页。

| 现象 | 先查什么 |
|---|---|
| 有预览但没互动，或「打开单屏看板」不可用 | 看「场控 → 抖音网页」状态。「服务就绪」只代表遥控服务启动。点「显示网页」检查本场直播和登录，若在个人主页，刷新后点直播头像。等待推送变成「已连接」。 |
| 已连接但看板打不开或自动关闭 | 先恢复直播伴侣主窗口。核对 `mate_source.find_main` 是否找到预览和 `mate_thumbnail` 的 DWM 裁切。仅收互动时网页视频不播放是正常的。 |
| 缺表情、等级或灯牌 | 让网页保持未最小化，核对该条推送自带的等级和图标、可用栏宽，再查 `mate_palette.py`、`mate_art.py`。不要清理 WebView2 登录配置。 |
| 礼物总价或件数不符 | 先区分给观众看的绿幕礼物菜单和看板右栏。按[连击、单价和合并规则](../../../live-remote/pc-service/dy_view/README.md#礼物去重与定价)检查增量、同款 ID、3 秒间隔和单价门槛。价格未知留空。 |
| 无送礼点歌标记 | 同一房间会话中需有可关联的用户 ID 和带点歌意图的评论。只看昵称或开播前历史不能确定。 |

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
