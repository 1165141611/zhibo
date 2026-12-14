# Windows 场控 · 看播窗口与单屏看板

[操作说明](../../README.md#单屏看播windows可独立运行) · [跨端架构](../../../KARAOKE_SYSTEM.md#windows-场控与单屏看板) · [验证与更新](#验证与更新)

场控分两条独立路径。**画面**来自直播伴侣的 Windows 桌面合成器（DWM）缩略图。**互动**来自主播在静音 WebView2 窗口中打开的直播网页。两者在本机 Tk 看板汇合。只在自己的直播间或明确获准的房间使用。

## 入口和生命周期

| 从 `live-remote/pc-service` 启动 | 谁持有会话 | 退出行为 |
|---|---|---|
| `python server.py` →「场控」，或加 `--open-stage` 直接展开此页 | [StageControl](../mate_stage.py) 在点「打开个人主页」后启动网页。面板显示连接状态，提供演唱保护、编辑屏蔽词和开关看板的入口 | Esc 或「关闭看板」只关闭全屏。切页、隐藏控制台、收成悬浮球均继续收消息。「关闭网页」或关闭看播窗口结束会话。 |
| `python mate_monitor.py --dy` 或 [独立单屏看播.bat](../独立单屏看播.bat) | [BoardSession](../mate_dy_view.py) 先接收推送，等点击「打开单屏看板」才启动看板 | 关闭看板同时结束网页会话。 |
| `python mate_dy_view.py` | 只读诊断，状态写 stderr，stdout 每行一条评论或礼物 JSON | 关网页或按 Ctrl+C 停止。输出字段由 `console_event` 限定，不含礼物 ID、价格、图片链接、点赞、关注或在线人数。 |

不带房间号时，宿主使用 `--self` 打开抖音个人主页。WebView2 在 `%LOCALAPPDATA%\LiveRemote\DouyinWebView` 保留本机登录状态，关闭密码自动保存，和系统浏览器分开。两个独立命令显式给出数字房间号时使用 InPrivate 会话并锁定房间。普通控制台无需输入房间号。

`mate_monitor.py` 不加参数时直显直播伴侣浮窗并读礼物日志。`--web` 走浏览器无障碍文字（可配合 `--events` 改读文件），`--ocr` 读取浮窗图片。这些是单独的兼容入口。控制台场控不依赖它们，也不会在掉线时自动切换数据源。

## 从网页到看板

1. [desktop_panel.py](../desktop_panel.py) 显示「直播 / 管理 / 场控」三个页签。[desktop_window.py](../desktop_window.py) 管理窗口、悬浮球和置顶。[mate_stage.py](../mate_stage.py) 的工作线程调用 `mate_dy_view.listen`，Tk 主线程用 `after` 从队列分批取消息，每轮最多 256 条。网页和面板的看板按钮通过 `board_open` / `board_closed` 同步。
2. [RoomWindow.cs](RoomWindow.cs) 处理官网导航、静音、媒体过滤和管道。点击直播头像可直达房间，也可由个人主页浮层的 `live_web_rid` 转入标准直播页。宿主按顶层地址确定房间，仅接收同房间 `https://live.douyin.com/数字` 的消息。`PageMessage` 限制消息长度与顶层结构，网页事件不能夹带切房或开关看板的宿主指令。
3. [mate_dy_view.py](../mate_dy_view.py) 在每次 `listen()` 时拼装 [receive.js](receive.js) 和 [协议解码器](vendor/douyin.js)。网页端只读处理已有的互动 WebSocket 推送，按到达顺序解压和解码，关闭通知排在最后一帧之后。向宿主交付展示所需字段和状态，不发送评论、不自动回复、不转发原始帧、连接地址或登录凭据。
4. `HostMessages` 依据宿主房间创建 `RoomFeed`。[DyEvents](../mate_dy_events.py) 校验消息、去重并将观众 ID 转成会话内标识。[record_event](../mate_monitor.py) 维护两栏各 80 行历史，最新记录放在队首。[Feed](../mate_feed.py) 按时间从旧到新绘制，评论从底部向上顶，礼物从顶部往下排。新消息使对应栏回到最新，图片补全不改变滚动位置。
5. [mate_source.py](../mate_source.py) 定位直播伴侣主窗口里最大的可见预览子窗口。[mate_thumbnail.py](../mate_thumbnail.py) 通过 DWM 显示这块区域。`preview_rect` 使画面贴顶居中，按屏高 3/5 和两栏间可用宽度等比缩放。`Monitor.focus` 让置顶的悬浮球和展开面板位于看板上方。直播伴侣最小化或预览句柄失效时，控制台只关闭看板，网页可继续接收。

**连接判断**。服务就绪、页面打开和推送已连接是三个不同状态。收到房间地址或脚本 `ready` 后显示「等待推送」，首次成功处理推送帧才显示「已连接」。同房断线、刷新或切换「仅收互动」时清空在线人数，保留已有记录。成功重连后继续累积，期间可能漏收。回到主页、切房、导航失败收到 `not_in_room` 或结束网页会话时，控制台关闭看板、清空历史和计数。重新进房使用新的匿名密钥和去重表。

**仅收互动**默认开启。[quiet.js](quiet.js) 抑制直播页播放器，宿主对匹配的媒体 GET、HEAD 请求返回空响应，保留互动 WebSocket 和评论区。开关会重载当前房间。网页、头像和表情资源仍有流量。网页可以被看板遮住，最小化可能让网页暂停生成表情图片。

## 演唱保护

- [使用方法](../../README.md#演唱保护windows-控制台)。`desktop_window.py` 从本机 `state_cache.json` 的 `desktop_panel.singing_protection` 恢复开关和词表，缺省关闭。设置随桌面偏好保存，互动仍只在内存里。两者都不加入遥控 `/ws`。
- `server._player_reader` 从绿幕播放器的 `STATE.playing` 更新 `k_playing`，音频错误、当前播放器管道关闭或重启时复位。场控直接读这个布尔值，不依赖主面板是否在刷新。控制台隐藏、收成球、关闭看板后仍照常判断。独立 `--dy` 和诊断命令沿用原行为。
- `SingingProtection.active_terms()` 返回 `None` 表示未保护，空元组表示只隐藏人数。`_collect` 为评论附上接收时的词表引用，`StageControl._receive` 取出后用 `casefold()` 做正文子串匹配。命中时在写历史、预取图片和重置滚动位置之前丢弃。队列积压跨过开唱、暂停或改词时仍按接收时刻判断。
- 没有新推送时，`StageControl` 也会在轮询中检查播放变化，打开看板前先同步。演唱中保留最新人数，`Monitor.hide_online` 让标题不画人数或占位。切换时重新标记历史评论，`Feed` 在计算行高和滚动范围前排除暂时隐藏的行。暂停后这些历史行可以恢复，演唱中丢弃的评论不会重现。

## 消息与计数

| 输入 | 处理规则 |
|---|---|
| 评论、表情评论 | `WebcastChatMessage` / `WebcastEmojiChatMessage` 通过过滤后各计一条。[song_candidate](../mate_events.py) 从「想听」「点歌」等措辞提取候选歌名。同场同 ID 的观众送礼后，仍在左栏的点歌也会补标「送礼观众 · 点歌」。缺 ID 不按昵称猜测，不自动加入点歌队列。 |
| 点赞、关注 | 仅展示可识别发起人的点赞和新关注，忽略全场点赞汇总、进房、分享和已有关注关系。相邻同账号点赞在写入左栏时相隔不超过 3 秒则合并，中间夹评论或关注会断开。不增加评论计数。 |
| 在线人数 | 取 `WebcastRoomUserSeqMessage.total`，同时观察官网「在线观众」标题的数字，仅在值变化时上报。忽略累计观看、人气值和榜单名单。左栏标题右侧显示「在线 0 人」或具体人数，未知时为「在线 —」。 |
| 礼物 | 先算连击增量，再按相邻关系合并显示。会话内部按新增件数计数。看板右侧是该行的总抖币值。 |

控制台在看板关闭时也会持续处理消息。独立 `--dy` 模式在首次打开看板前会积压消息，集中写入左栏时，点赞可能合并得更宽。礼物按接收时刻判断间隔，不受这段等待影响。

### 礼物去重与定价

- 长 ID 以字符串处理。每个房间会话用随机密钥和 BLAKE2s 生成观众标识，最近 4096 个消息 ID 用于过滤重发。两栏和计数留在内存，不加入遥控服务的 `/ws` 状态。CLI 输出仍可能有昵称和原文。仅显式使用 `--compare-since` 才读取直播伴侣最新日志做历史分组核对。
- 连击数量依次取 `repeatCount`、`comboCount`、`groupCount`，缺省为 1。`DyEvents._gift_delta` 按观众、礼物、连击组保留最高累计量，只统计新增值，最多保留 4096 组。无组号时靠结束标记、累计回退或超过 5 秒的间隔区分组。缺少观众标识或完成标记时直接使用本次数量，可能有偏差。
- 单价优先取收到的 `WebcastGiftMessage.gift.diamondCount`，无需发送礼物或逐条联网查价。明确的 0 显示「免费」。缺失时只采信本机 [礼物目录](../gifts.py) `gift_cache/gifts_catalog.json` 中 ID 和名称均匹配的正价。旧目录的 0 可能代表字段缺失，价格不确定就留空。目录按会话惰性读取，建议进房前在「管理 → 礼物配置 → 刷新目录」更新。若本场已读取旧目录，刷新同房网页不会重建索引。
- 同一来源、同一观众、同一礼物 ID 和名称、单价相同且 **低于 9 抖币**，在礼物栏相邻且两次接收相隔 **不超过 3 秒** 才合并。取 `_gift_at` 的单调时钟，其他礼物打断合并，左栏评论不打断。9 抖币、价格未知、缺 ID 或快照不合并。
- `Feed.body` 按 **单价 × 该行去重后的件数** 画总价。例如 8 抖币的礼物连续合并 3 件显示「×3　24 抖币」，合计超过 9 也不拆开。活动和赠券可能改变实付金额，看板不能用于结算。

## 图片与缓存

- 等级、粉丝团灯牌和徽章取自该条推送。缺图但有等级数字时可显示数字，窄栏会为昵称预留空间。昵称和正文中的系统 emoji 单独按彩色字形绘制。
- 直播页加载公开表情目录时，由宿主传给 [mate_palette.py](../mate_palette.py)。先保留推送自带图片，再用目录匹配方括号表情。目录外的图片最多等待约 30 秒从网页互动区补齐，正文不等待。补图不会生成新消息。
- [mate_art.py](../mate_art.py) 用三个后台线程预取允许的 HTTPS CDN 图片，当前消息优先。下载不带浏览器凭据，不跟随重定向。动态图取首帧，同一地址失败后 30 秒内不重复请求。Tk 线程分批准备图片，只重画受影响的行。收起看板仍保留本场图片缓存。
- `%LOCALAPPDATA%\LiveRemote\StageArt\v1` 保存可重建的缩略图和表情名索引。缩略图最多 512 张，每张最多 64 KiB。图片缓存不保存原始链接、登录凭据、观众资料或评论。此目录与 WebView2 登录配置、礼物目录分开。

## 验证与更新

在 `live-remote/pc-service` 目录运行，无需登录、开播或送礼。

```powershell
python -X utf8 -m unittest discover -s tests -p "test_mate_*.py"
python -X utf8 -m unittest discover -s tests -p "test_stage_*.py"
node --test tests/test_dy_view.cjs
```

- 演唱保护用 `test_stage_playback.py` 模拟播放器管道，`test_stage_panel.py` 验证隐藏窗口、缩放和临时偏好缓存。`test_mate_stage.py` 与 `test_mate_feed.py` 验证消息积压、关板重开、词表切换、标题和评论排版。
- 协议或推送改动先检查 `test_dy_view.cjs` 和 `test_mate_dy_events.py`。会话、断线清零、3 秒与 9 抖币边界见 `test_mate_stage.py`。总价、窄栏、表情和局部重绘见 `test_mate_feed.py`。Tk 画布测试需要可用的桌面环境。
- 改 [RoomWindow.cs](RoomWindow.cs) 或 `quiet.js` 后先关闭使用该宿主的看播窗口。下次启动或执行 `python dy_view/build.py` 时，[构建脚本](build.py) 检查本机 `.mate-webview` 缓存，校验 [WebView2 SDK 1.0.4370.26](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4370.26) 包的 SHA256，按需提取三个运行库，用 64 位 .NET Framework 编译器构建并内嵌 `quiet.js`。
- 只改 `receive.js` 或 `vendor` 时，关闭看播窗口再打开即可重新拼装脚本。只刷新直播页仍用旧脚本。已加载的 Python 模块改动需要重启对应进程。控制台重启会断开遥控、停止播放器和试听并清空互动记录，直播期间先确认时机。

## 上游与协议

- 上游为 [Hh-huan/dy-bot，版本 c1114d9](https://github.com/Hh-huan/dy-bot/tree/c1114d9cb671b10a7e5c39a07d6d6e674f33624f)。`vendor/douyin.js` 和 `vendor/protobuf.js` 来自该版本的 `extension/app/core/`，保留 [MIT 许可](vendor/LICENSE)。
- `receive.js` 改编自上游的 `extension/content/inject.js`。本地补充等级、徽章、粉丝团、富文本图片及单价缺失处理，不加载回复模块和 webhook。
- 礼物字段按两份公开的社区协议定义交叉核对，见 [wwengg/douyin 的 GiftMessage](https://github.com/wwengg/douyin/blob/master/proto/message.proto) 和 [chenggx/douyin-parse-danmu 的 GiftMessage](https://github.com/chenggx/douyin-parse-danmu/blob/main/dy.proto)。第 4 个字段为组数量，第 11 个字段为组号。平台协议更新后需要复查。
