# CLAUDE.md —— 给 AI agent 的项目须知

本文件是 `zhibo` 直播项目对后续 agent 的统一说明与规则。**开工前先读本文件和 [README.md](README.md),
再读你要动的子项目的 README。**

## 一、项目速览

三个正式子项目,详见 [README.md](README.md)。一句话:
- `live-remote/` = PC 遥控服务(Python/FastAPI)和可贴边停靠的 Windows 主窗口。托盘负责唤出、收起、设置和退出。
  主窗口依次为「直播」「管理」「场控」。改抖音看播或单屏看板前先读[Windows 场控](#windows-场控)和[只读看播技术说明](live-remote/pc-service/dy_view/README.md)。
  PC 界面与试听窗复用 `pc-service/desktop_theme.py`、`desktop_slider.py` 和 `desktop_dpi.py`。Tk 图像按解释器和 DPI 缓存，只在创建它的界面线程访问。托盘通过 `_ui_post` 调出菜单。
  [`studio-bridge/`](live-remote/studio-bridge/README.md) 是可选的原生 C++ VST3 桥接插件。插件音频线程只做直通，宿主控制和回读在界面线程执行。
- `LiveRemote/` = 安卓遥控 App(Kotlin),开发中。**双模式**(2026-10-11):电脑直播(遥控 pc-service)/ 手机直播
  (本机 `audio/LocalEngine` 放伴奏,曲库从 pc-service `phone_sync.py` 同步到手机私有目录,离线可用)。
- `karaoke-player/` = PC 服务托管的多曲 K 歌播放器（Python/PySide6）。`audio_output.py` 负责伴奏和试听的 WASAPI 选择，`app_icon.py` 提供托盘、Tk 和 Qt 共用的图标与任务栏标识。

> 注:早先的 `auto-director/`(多机位自动切镜/运镜,拟接 OBS)已于 2026-07-23 移除——回归直播伴侣直接推流、
> 不再用 OBS/多机位。开播后叠加评论/礼物悬浮窗 + QQ音乐时,无线主摄卡成 PPT、音画不同步,遂弃用整条 OBS 链路。

**整合大方案与路线图见 [KARAOKE_SYSTEM.md](KARAOKE_SYSTEM.md)** —— K歌播放器 + pc-service 中枢 + 手机全屏
点歌台的目标架构、已定决策、分阶段路线。**做 K歌 相关大功能前先读它**,别被单次微调的上下文带偏。

## 二、协作规则(重要)

1. **改代码 → 同步更新文档**。改了任何子项目的代码,必须在同一次改动里更新对应文档,保持一致:
   - `live-remote/` → 更新 `live-remote/README.md` 和/或 `live-remote/DEV_LOG.md`。
   - 场控的网页宿主、消息协议或表情缓存变动 → 同步 `live-remote/pc-service/dy_view/README.md`。
   - `karaoke-player/` → 更新 `karaoke-player/README.md`(尤其"代码结构""关键技术决策""TODO")。
   - `LiveRemote/` → 更新 `LiveRemote/README.md`。
   - 影响到整体结构/新增子项目/跨项目约定 → 更新根 `README.md` 和本 `CLAUDE.md`。
   - 影响到 K歌 整合系统的架构/决策/路线 → 更新 `KARAOKE_SYSTEM.md`。
   文档过期比没有文档更坑,别只改代码不改文档。
2. **不提交可再生的大文件/临时产物**:内存 dump(`.pkl`)、试听/调试音频(`.wav`)、日志(`.log`)、
   `__pycache__`、变调临时文件等。根目录有全局兜底 `.gitignore`(系统/IDE/Python 通用垃圾),
   各子项目另配自己的 `.gitignore`,新增此类产物请加进对应文件。
3. **密钥/私有数据**:`karaoke-player/wesing_pcm_key.py` 等解密密钥仅供本机自用,勿分发、勿外传。
4. **破坏性操作先确认**:删文件、清目录、重置前先看清楚内容;不要删你没创建、且与描述不符的东西。
5. **文档与注释用中文**(与作者、现有文档一致)。

## 三、共享环境(本机事实)

- **Python**。本机命令行使用 `C:\Users\11651\AppData\Local\Programs\Python\Python313\python.exe`。
  用 `python -c "import sys; print(sys.executable)"` 核对当前解释器。PATH 中另有 WindowsApps 占位项。[桌面快捷方式](live-remote/README.md#桌面快捷方式)用 `pythonw.exe` 直接启动 `server.py`，优先选用 `pc-service/.venv`。查进程时同时检查两个解释器和脚本路径。
- **adb**:`D:\scrcpy-win64-v3.3.1\adb.exe`(随 scrcpy 附带)。也可用 Android SDK 下的 `platform-tools\adb.exe`。手机 IP 和无线调试端口可能变化，先用 `adb devices -l`、`adb mdns services` 核对实际设备。
- **声卡**:ROUTIST R2(虚拟路由多通道)+ Studio One。
  - 本机伴奏默认走 `PLAYBACK 1/2 (ROUTIST R2)`。托盘设置可指定完整输出名，播放进程在 WASAPI 中解析，禁止固定索引回退。
    设备、Studio One 控制模式、MIDI 映射、曲库与工具路径存于本机 `%LOCALAPPDATA%\LiveRemote\settings.json`。服务启动时把目录传给播放器，载歌时传入当次选择。
  - Studio One 的 `studio_mode` 默认 `midi`（含旧配置）。手动选 `vst3` 并保存后，`pc-service/studio_bridge.py` 通过本机共享内存连接当前乐曲的 Chat、Wet、Dry、Horn 四个角色。两种控制方式互斥，VST3 断线不自动改发 MIDI。
    场景以宿主回读为准，`studio_pending` 期间仍可改选。切回 MIDI 后需在电脑确认归位，`midi_needs_reset` 随本机记录保存。真机联调先用独立空白乐曲，再用工程副本，保留原文件。
    本机已使用 VST3 乐曲副本，loopMIDI 已退出并取消自启。默认回归使用 `studio-bridge/build.py --test` 的独立会话，不向真实混音台发送测试指令。
  - **别往 `PLAYBACK 3/4` 灌音频**(麦克风监听通道,会回授炸麦)。
  - 推流采集链路:音乐→`PLAYBACK 1/2`→Studio One「他人听」总线→ASIO `PLAYBACK 3/4`→
    `VIRTUAL REC 3/4`→直播伴侣主麦克风。**直播间没声先查 Windows 里 `VIRTUAL REC 3/4`
    录音端点音量**(2026-07 曾被归零,全链路静音;已破案:是 pc-service 按进程名裸匹配
    `MediaSDK_Server.exe` 调 BGM 音量误伤——该进程是腾讯共用组件,**直播伴侣**的同名子进程
    在 `PLAYBACK 3/4`/`VIRTUAL REC 3/4` 挂着麦克风链路会话。现已按父进程链归属校验 + 设备
    范围限制修复。仅操作 QQ 音乐播放会话，不静音整台设备。**教训:腾讯系音频会话按进程名匹配必须校验父链归属**)。
- **全民K歌**:PC 版 `WeSing.exe`(`D:\WeSing\WeSing.exe`),缓存在 `D:\WeSingCache\WeSingDL\`;
  手机版包名 `com.tencent.karaoke`(资源在 `/sdcard/Android/data/com.tencent.karaoke/files/{qrc,note,obbligato}`,
  adb 可读、模拟器免 root)。**手机版补 PC 下不到的歌**:歌词 `.qrc`/音高 `.oke` 与 PC 同 3DES+zlib 链;伴奏
  `.tkm` 是 QQ音乐 **QMCv1 静态密钥加密的 M4A**(`mask128[i]=KEY256[(i²+27)&0xff]`,KEY256 与 PC 伴奏 PCM 的
  XOR 密钥 `wesing_pcm_key.PCM_XOR_KEY` 同一张表)。转换器 `karaoke-player/mobile_convert.py` + 编排
  `live-remote/pc-service/mobile_import.py`(adb 拉取 + mtime 就近配对 song↔tkm),经主窗口「管理 → 扫描导入」入库。
- **QQ音乐**:PC 版做直播 BGM。**音量**按进程名(带父链归属校验)用 pycaw 控;**播放/暂停/切歌**
  走 SMTC 会话有方向控制(winrt 子进程按 AUMID 锁定 QQ音乐 会话,见 `config.QQMUSIC_SMTC_HINT`),
  不再用无方向的全局媒体键(会被抢占系统当前会话的 App 截走)。
  **QQ音乐 导入曲库(2026-07-26)**:补"特殊版只在 QQ音乐 有"的歌。走**登录态 API**
  (`qqmusic-api-python`,扫码登录存 `KaraokeLibrary/qq_cred.json`),关键发现:**有会员权限时非加密音质
  直接返回明文文件,不需要 ekey/QMCv2 解密**——`SongFileType.FLAC`=明文原唱、`lyric.get_lyric(qrc=True)`=
  已解密逐字 QRC XML。**伴奏不取 QQ 的 `SpecialSongFileType.ACCOM`**:实测它对 **Live/特殊版常返回另一版原唱**
  (仍带人声、非伴奏),不可靠;QQ音乐 本就"不带真伴奏",故统一**保留高质量 FLAC 原唱 + Demucs 人声分离出伴奏**
  (2026-07-28 改;`config.QQ_ORIGINAL_QUALITY` 无损优先)。产出与全民K歌四件套一致，`.note` 为空文件（无音高数据、无音准线）。**入库前剥掉 QRC 的信息行**
  (歌名行 `[0,dur]歌名 (Live版) - 歌手`,首句起点被它顶到 0ms 害开头标题卡不显;+ **前奏/尾奏成块的"角色:人名"式
  制作署名** `词:/曲:/音乐总监/指挥:/吉他:/混音:…`,否则会被当歌词唱出。`_strip_qq_meta`/`_looks_like_credit` 任意位置删,
  历史入库用 `qqmusic_import.py --clean-lyrics` 修)。编排见 `pc-service/qqmusic_import.py`,
  接在「扫描导入歌曲」窗口的 **「QQ 音乐 · 无音准」页签**(登录+搜索+勾选+下载解码入库)。**歌词也扒到了**:PC 本地
  `QQMusicCache/QQMusicLyricNew/*_qm.qrc` 可离线解(`qmc1_decrypt 整文件XOR PRIVKEY → 跳11字节 → buggy-3DES
  (同 QRC_KEY) → zlib`,算法出自 chenmozhijin/LDDC,与项目 tripledes 同源);当前导入走 API 歌词,本地缓存解法备用。

## 四、验证习惯

- 改了有运行时行为的代码,尽量实际跑一遍观察效果(启动服务/播放器、发指令、看输出),别只靠"看着对"。
- 音频类改动:用无声 headless 测试查数值(RMS/主频/连续性/时钟),再让作者试听。
- GUI 类改动:后台启动进程 + 读日志确认没崩,再让作者看窗口。

### 电脑端启停

代用户启动或重启正式电脑端时，**必须由当前登录桌面的 `explorer.exe` 独立启动**。曾两次在 Codex 更新期间收到 Windows 关闭请求或被记为无响应后关闭。隐藏终端、直接运行 `pythonw.exe` 或直接调用新建的 `Shell.Application.ShellExecute` 都不能保证进程归属。

1. 先检查 `python.exe` 和 `pythonw.exe` 的脚本路径、8765 监听进程和当前服务状态。已有服务时不要重复启动。重启会中断遥控、播放器和试听，丢失当前场控会话。遵守用户指定的重启时机，重启前记录需恢复的暂停位置，优先走托盘确认退出，等旧进程和端口释放。
2. 在仓库根目录执行 `python -X utf8 live-remote/pc-service/launch_desktop.py`。默认展开主窗口，可按需加 `--open-stage` 或 `--resume-paused MID MS`。脚本通过桌面窗口的 `Document.Application` 委托资源管理器启动。不要用 `Start-Process`、`Popen`、`run_server.bat` 或直接运行 `server.py` 代替。此规则适用于正式常驻服务，独立的离线测试照常运行。
3. 核对脚本报告的桌面 PID、端口所属 PID 和本项目脚本路径。常规父链为 `explorer.exe → pythonw.exe server.py`，项目虚拟环境允许多一层其自身的 `pythonw.exe`。启动脚本退出后再只读检查 [WebSocket 首帧](.claude/skills/troubleshoot-live/SKILL.md#遥控与播放器探活)、播放器子进程和本次 PID 的 `server.log`。不为验证播放歌曲或切音轨。
4. 如果无法连接桌面、超时或归属不符，先核查现有进程和日志，不自动改用当前终端直启、重复拉起或强杀。向用户说明实际状态。

### Windows 场控

代码路径相对 `live-remote/pc-service/`。控制台的「场控」给主播看本机预览和互动。「管理 → 礼物配置」编辑绿幕上给观众看的静态菜单，也能刷新共用的本机礼物目录。

| 排查项 | 入口和约定 |
|---|---|
| 页面和会话 | `desktop_panel.py` 创建 `mate_stage.StageControl`。「打开个人主页」才启动工作线程和独立 WebView2。登录自己的账号，开播后刷新、点头像。等到「已连接」才能打开看板。切页、收成球、Esc 关看板继续接收。关闭网页、返回个人主页或切房会清空记录。 |
| 接收与身份 | `dy_view/RoomWindow.cs` 校验顶层直播页，`dy_view/receive.js` 和 `dy_view/vendor/douyin.js` 解析网页已有推送。`mate_dy_view.HostMessages` 处理本地管道消息，`mate_dy_events.DyEvents` 将字符串用户 ID 转成会话内标识。按同一标识关联送礼和点歌，缺 ID 不按昵称猜。只读展示，不自动回复、加歌或经遥控 WS 广播。 |
| 合并和计数 | `DyEvents._gift_delta` 先去除重复的连击累计量。`mate_monitor.record_event` 再合并同栏相邻、同一账号、间隔 ≤ 3 秒的点赞或同款同价且单价 < 9 抖币的礼物。礼物计数累加新增件数。点赞、关注和补图都不算评论。 |
| 管理员评论 | `mate_dy_events._appearance` 从本条评论的管理员标记或已核对的「管」徽章识别身份。左栏和视频下方共用同一条记录，分别保留最近 80 条。`mate_events.comment_rows` 为两处记录补图、同步演唱保护。`Feed.body` 将徽章、昵称、冒号和评论排在同一行，送礼点歌单独列在右下区。 |
| 评论点歌榜 | `song_vote.SongVote` 只在电脑计票。手机的榜单指令和评论共用场控收件队列，演唱保护先于计票。看板显示前五，绿幕 IPC 发前三，安卓 `/ws` 的 `song_vote` 只同步控制状态和歌单里的榜首歌名，不发互动明细或票数。截止后主播确认才置顶或加入播放器队列，与送礼待唱分开。 |
| 送礼点歌与复盘 | `mate_requests.GiftRequests` 读取合并后的礼物行，与榜单共用 `SongVote.comment` 的歌名、排除词和去重结果。「场控 → 互动设置 → 礼物门槛」的「收到礼物」「送礼点歌」「送礼飘屏」三个门槛相互独立。先合并，再由 `mate_events.gift_visible` 判断上栏是否显示，不能在收消息时丢掉小额礼物。`mate_review.ReviewLog` 仅向本机 `%LOCALAPPDATA%\LiveRemote\StageReview` 写命中评论原文和判定。测试用临时目录及合成消息，不把复盘文件提交或转发。 |
| 送礼飘屏 | 控制台 `StageControl` 为 [GiftFly](live-remote/pc-service/gift_fly.py) 提供连接状态、合并行和去重增量。默认关闭，抖音网页已连接且超过门槛时经本机 IPC 上屏。关开关或断开网页时清空动效。手机 `/ws` 的 `gift_fly` 限 `enabled`、`connected`、`token`，不发收礼数据。独立看板不接入。 |
| 待唱清单 | [GiftRequests](live-remote/pc-service/mate_requests.py) 按礼物首次达标的先后排序，第一次有效点歌才显示。控制台看板取前 80 份。[PendingSongs](live-remote/pc-service/pending_songs.py) 只把版本号放入 `/ws` 状态，安卓通过 `GET /pending-songs` 读取摘要。`pending_remove` 经场控收件队列，按该份清单的最新令牌核销。用模拟数据验证补歌、重连、移除、换房和红点。 |
| 价格和在线人数 | `DyEvents._gift_details` 优先读推送 `gift.diamondCount`，缺失时按唯一 ID 和名称查本机目录正价。名称为空或为「礼物」时可由唯一 ID 补名，有明确名称冲突时不得猜价。右侧显示该行件数 × 单价，未知留空。左栏标题用实时在线人数，断线清空，零人和未知分开。 |
| 演唱保护 | 控制台的 `mate_stage.SingingProtection` 读绿幕播放器回报的 `k_playing`，不依赖窗口显隐或场景。开启且播放时不画人数，按接收时的词表过滤评论正文。开关和词表随本机桌面偏好保存，互动和词表不进 `/ws`。 |
| 预览和绘制 | `mate_source.py` 定位未最小化的直播伴侣，`mate_thumbnail.py` 通过 DWM 显示预览。网页默认「仅收互动」。`StageControl._poll` 在 Tk 线程分批消费队列，`BoardRefresh` 合并密集绘制，`mate_feed.py` 按行绘制，`mate_palette.py` 和 `mate_art.py` 负责表情匹配和图片缓存。工作线程不要直接操作 Tk。高峰场景使用 [bench_board.py 离线压测](live-remote/pc-service/dy_view/README.md#看板性能与离线压测)。涉及播放器和看板共同负载时可跑[联合压测](live-remote/pc-service/dy_view/README.md#看板与播放器联合压测)。 |

在 `live-remote/pc-service/` 跑离线回归，无需登录、开播或送礼。

```powershell
python -X utf8 -m unittest discover -s tests -p "test_mate_*.py"
python -X utf8 -m unittest discover -s tests -p "test_stage_*.py"
python -X utf8 -m unittest discover -s tests -p "test_song_vote.py"
python -X utf8 -m unittest discover -s tests -p "test_gift_fly.py"
python -X utf8 -m unittest discover -s tests -p "test_pending_songs.py"
python -X utf8 -m unittest discover -s tests -p "test_green_style_window.py"
node --test tests/test_dy_view.cjs
```

手动验收按[电脑端使用说明](live-remote/README.md#单屏看播windows可独立运行)检查场控页和看播窗口的按钮同步、Esc 后继续接收和重开看板。`mate_monitor.py --dy` 独立模式按 Esc 会一并退出看播窗口。
WebView2 只用专属登录配置，勿把 Cookie、原始消息帧、观众资料或带签名的链接写进仓库或测试样例。

[模拟送礼](live-remote/README.md#送礼飘屏)只在电脑「管理 → 绿幕样式 → 送礼飘屏」提供。「双条」同时预览连击和千币效果。所有模拟都使用实际绿幕画面，推流时观众可能看到。开发验证使用合成数据、替代管道和离屏播放器，不在真实直播中点模拟或要求送礼。
重启服务会中断遥控、播放器和试听并丢失互动记录。`server.py --open-stage` 只展开场控页，`--resume-paused MID MS` 只恢复曲库歌曲和毫秒位置并保持暂停，均不自动进房。

## 五、当前进展与下一步

- **live-remote**:PC 服务(声卡场景 + QQ音乐 + 显隐窗口)已完成。**QQ音乐 传输控制已重构为
  SMTC 会话有方向控制**(2026-07-15):winrt 子进程按 AUMID(`config.QQMUSIC_SMTC_HINT`)锁定 QQ音乐
  自己的会话,播放/暂停/切歌用 `try_play/try_pause` 而非无方向全局媒体键(治"手机控 BGM 时好时坏、
  正在播的歌不同步"——媒体键会被抢占系统当前会话的 WeSing/浏览器/直播伴侣截走);SMTC 快照每秒
  无条件重发防丢帧漂移;新增 `bgm_vol` 周期回读把 PC 上手动改的音量反向同步到手机。详见
  `live-remote/DEV_LOG.md` 二·补。**K歌整合已全面接入并持续打磨**:手动曲库
  导入器 + 托管 K歌播放器子进程 + 点歌队列/播放控制 WS API + **主窗口曲库管理页(勾选加歌单/编辑歌名/播放切歌/
  搜索防抖/Live筛选/勾选排序/可见行复用)**;
  跨重启缓存(MIDI 场景/音量/Studio显隐/音准线显隐/字体/歌单)存 `state_cache.json`。
  **点歌逻辑打磨(2026-07-15)**:空队列点第一首也不自动开唱(`k_enqueue` 空闲时只 `load` 载入开头暂停),
  与"唱完切下首暂停"一致,首歌待唱期间 BGM 顶着、主播手动按播放开唱。
  唱完或跳过最后一首时用 `unload` 释放当前音频。普通暂停、待唱和隐藏窗口仍保留音频。播放器内部存储 int16 双轨，生产者按块转 float32，见[无声压测](karaoke-player/README.md#音频内存与无声压测)。
  **曲库导入**通过主窗口「管理 → 扫描导入」手动发起，从两端读取缓存
  (PC 缓存 `library.scan_pc` + 手机全民K歌 `mobile_import.scan_phone`,adb 拉取 + `mobile_convert.py` 子进程解密)
  → 去重 → **多选可编辑表格**（`import_results.py` 共用一个行内编辑框修改歌名和歌手）→ 勾选入库(`library.import_candidate`)。
  电脑缓存和各手机的候选、勾选及改名草稿按来源隔离，保留至重新扫描该来源或关闭窗口。试听准备与入库共用 `_import_io_lock`，清单保存由 `library._save_manifest` 串行执行。
  扫描窗口使用 `ttk.Notebook` 组织双页签。「全民 K 歌 · 带音准」读取电脑或手机缓存。
  「QQ 音乐 · 无音准」支持扫码登录、在线搜索、试听和勾选，**确认入库时才**
  下载 FLAC 原唱 + 逐字歌词、ffmpeg 转 PCM、**Demucs 分离出伴奏**、写四件套（空 `.note`）。见上『三·QQ音乐 导入』
  与 `qqmusic_import.py`。去重复用 `library.manifest()`;凭据/暂存在 `config.QQ_CRED_PATH/QQ_STAGING_DIR`。
  **礼物菜单(2026-08-05)**:绿幕左侧竖排"礼物→权益"引导条(抖音礼物图标 + 自定义文字,如 🎈点歌/🍰插队)。
  `gifts.py` 抓抖音 `webcast/gift/list?aid=1128`(匿名可取)→ 缓存目录 + 按需下图标(`config.GIFT_*`)。主窗口
  「管理 → 礼物配置」可选礼物、填文字和排序，经 `gifts` 管道指令同步播放器。使用 `gifts_toggle` 或 `G` 切换显隐，鼠标可拖动礼物条。
  「管理 → 绿幕样式」分礼物菜单、滚动歌单、歌词、点歌榜、送礼飘屏五页。服务与播放器共用 `green_screen_style.py` 的默认样式和布局。确认「恢复全部默认」会重置五页样式、标题和画布内拖动位置，保留显隐、门槛、内容、票数和窗口桌面位置。启动或重置时按 `layout_revision` 识别旧坐标回报。
  点歌榜使用 `vote_scale` 和 JSON 单行字符串 `vote_title`、`vote_subtitle`。仅播放器把绿幕榜单歌名限制为前 5 个字，计票、看板和排歌保留完整歌名。
  播放器回报歌单和礼物条的显隐与位置，服务存入 `state_cache.json`。歌单可在播放器内竖直拖动，歌词锚定底部。
  送礼飘屏开关在 `state_cache.json` 的 `gift_fly_enabled`，门槛在 `desktop_panel.singing_protection.fly_threshold`，位置在 `fly_pos`。动效复用播放器绘制时钟，`gift_fly_layer.py` 管理队列，`gift_fly_art.py` 缓存单条图层。
- **LiveRemote**:安卓原生 App（Compose）。电脑直播模式下，在演唱页切换声卡场景，遥控页提供 MIDI 归位或 VST3 状态、评论点歌、送礼飘屏和五个显隐开关（Studio One、滚动歌单、悬浮绿幕、音准线、礼物菜单）。
  电脑直播底栏依次为演唱、队列、待唱和遥控。待唱按份数显示红点，移除前须二次确认。QQ 音乐悬浮球在这四页均可使用。演唱和队列均可打开点歌抽屉，支持搜索和触底分页。**演唱页音准块高亮对齐 PC(2026-07-15):
  白底=未唱、`clipRect` 裁青=已唱,"唱过染色没唱是白"**;演唱↔BGM 联动(开唱暂停 QQ音乐、
  停唱缓冲 2s 恢复,BGM 悬浮面板有联动总开关,走服务端有方向的 `bgm play/pause` 幂等指令)。
  **按钮按压手感**统一在 `Common.kt` 的 `noRippleClick`:弹性缩放(按下 0.96/松手回弹 spring)+ 淡高亮 +
  轻触感三层叠加,缩放的 `graphicsLayer` 前置到链最外层包住整枚按钮(含底色)。
  **注意:改了手机端功能需重新 `assembleDebug` + adb 装机才生效**。
  **手机直播模式(2026-10-11)**:首启选模式(`cfg.mode`);`RemoteViewModel` 是薄门面,按模式持有 `backend/RemoteBackend`
  (原逻辑)或 `backend/LocalBackend`(本机引擎 + 本地队列,语义镜像 pc-service)。曲库同步 `sync/SyncManager` 走
  `GET /library/manifest` + `GET /song/{mid}/pcm/{acc|vocal}`(明文 PCM、Range 续传,**密钥不出 PC**),存
  `<外部私有目录>/library/<mid>/`(卸载即清空;~17 GB 不压缩)。引擎 `audio/`:Kotlin 移植 audiotsm WSOLA(JVM 单测对照
  `tools/gen_wsola_vectors.py` 生成的向量)+ mmap 两轨 + AudioTrack 生产者线程;**引擎不申请/不响应音频焦点**——
  手机模式 BGM 联动走**媒体会话直控**(`bgm/BgmMediaControl`,需「通知使用权」,`BgmSessionListener` 是权限锚点)——**QQ音乐 不理会音频焦点
  LOSS_TRANSIENT**(真机实测),焦点只作辅助。`BgmFocusLinker` 只恢复联动暂停的音乐，无分应用音量时停唱后等 2 秒再恢复。焦点丢失回调故意忽略。
  **BGM 音量走 vivo 分应用音量**(`bgm/BgmAppVolume`:公开 API `AudioManager.setParameters("appMediaVol_<pkg>=0..15")`,读回解析
  `Settings.System.app_individual_mediavol_saved_string`,直接写该字串无效),开唱 0.7 s 渐降→暂停、停唱立即播放并 2 s 渐入;仅 vivo 可用。
  真机自测 `audio/EngineSelfTest`(adb intent)。观众看不到歌词是已知取舍。**手机模式点歌次数独立从 0 计,不与 PC 同步**。
  **DBS 二代声卡红外遥控(2026-10-19)**:`ir/IrBlaster` + `assets/ir_codes.json`(NEC 扩展,地址按发送顺序 0B 0F,32 键命令字节全录,
  用 QUNDA 解码仪取码:电路 6121=NEC,数据码末位是重复计数);手机模式下有红外发射器才展示遥控页和演唱页红外快捷行（原音/唱歌互斥、闪避、静音）。
  vivo 吞 Debug 日志,发射日志用 Log.i。
- **karaoke-player**:已从单曲 Demo 演进为多曲直播字幕源。**KTV 双行错开歌词(经典 KTV 双色描边:未唱白底黑边/
  已唱蓝底白边+黑 keyline)+ 压扁音准线**、
  竖屏 3:4 窗、绿幕抠图、实时升降调、原唱/伴奏、`Q` 字体循环、`P` 音准线显隐、**`O`+`Ctrl+↑↓` 顶端滚动歌单**、
  手机音量键同步(感知曲线)。热键/IPC/缓存详见 [karaoke-player/README.md](karaoke-player/README.md)。
  **播放器显示**:①歌名/歌手显示采用入库保存值(`meta.json` 清洗+改名后),非 QRC 原文;
  ②未演唱态（载入待唱）隐藏歌词、音准线和标题卡（`_ever_played` 标志），滚动歌单、礼物菜单、点歌榜和送礼飘屏仍按各自开关绘制。
  ③窗口桌面位置记忆(拖动记住,显隐/服务重启后恢复到关闭时位置;`_saved_pos` + STATE `win_x/win_y` +
  pc-service `state_cache.json`,拉起时 `pos x y` 下发);④歌词+圆点换**经典 KTV 双色描边**(未唱白底黑边/
  已唱蓝底白边,外圈黑 keyline 保绿幕边界;`_outlined` 分层描边 `OW_BLACK=6/OW_WHITE=4`),圆点倒计时改**逐个消失
  + 开唱前空一拍**(slot=lead/(n+1));顶端滚动歌单也统一成未唱歌词款(白底黑描边,名间隔减半);⑤音准线
  加粗描边看齐歌词、**起唱竖线改音高游标**(白亮点+光晕,y 随音符上下滑动、无音符落底);⑥**开头标题卡**
  (开唱后前奏中居中显 歌名/原唱/演唱:主播名,渐隐后出歌词+音准线;演唱者来自主窗口「管理 → 演唱者」中的 `performer`,缓存+IPC 下发)。
  **手机版接入(2026-07-26)**:新增 `mobile_convert.py`——手机全民K歌三件套(hex-QRC / hex-`.oke` /
  QMCv1 加密 `.tkm`)→ PC 四件套(伴奏/原唱按 note 中置能量自动判);`assets.load_notes` 已能直接解 `.oke`。
  **QQ音乐 源(2026-07-26)**:`assets._qrc_decrypt`/`library._qrc_meta` 新增**明文 QRC XML 分支**
  (识别 `<?xml`/`<QrcInfos`/`LyricContent=` 直接返回)——QQ音乐 歌词经 API 已解密成明文,直接落盘 `.qrc`
  即可读;QQ音乐 歌无音高,写**空 `.note`**(`load_notes` 返回空→不显音准线)。导入编排在 pc-service 侧。
  **礼物菜单(2026-08-05;08-06 去底板)**:绿幕左侧竖排礼物引导条,`G` 键显隐、鼠标单独拖动(命中检测 vs
  拖整窗)、尺寸/描边粗细/间距/描边颜色可调。每个礼物预合成卡片(图标+自定义文字),**无底板,各自描一圈边**(取内容剪影填描边色、
  8 向偏移画一圈,等价歌词黑 keyline;彩色半透明礼物 PNG/白字裸贴绿会留绿边,emoji 走剪影也能描边),
  描边色**不透明**(opaque 绿幕干净,淡化靠选浅灰);`_build_gift_pix` 缓存、`paintEvent` 只 blit;内容/显隐/位置/
  样式经 IPC(`gifts`/`gifts_show`/`gift_pos`/`gift_scale`/`gift_outline`/`gift_gap`/`gift_color`) 下发。服务保存内容和样式，显隐和位置按播放器 `STATE` 回读更新。
  **做 K歌 大功能前先读根 [KARAOKE_SYSTEM.md](KARAOKE_SYSTEM.md)。**

> 更细的历史与踩坑记录在各子项目 README 及 `live-remote/DEV_LOG.md`。
