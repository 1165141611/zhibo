# LiveRemote —— 直播K歌手机端(原生 Kotlin / Jetpack Compose)

直播K歌系统的**手机歌房遥控台**,**两种模式**(首启选择,设置页可切):
- **电脑直播**(原有):局域网连 PC 中枢(pc-service),给**主播本人**看卡拉OK逐字字幕+音准线、
  点歌管队列、切声卡场景、控 QQ音乐 背景音乐。人可以离开电脑。
- **手机直播**(2026-10-11 新增):**本机播放伴奏**(AUX 进声卡,另一台手机开抖音推流),曲库先从电脑同步到本机,
  之后可离线独立点歌、播放。歌词和音准线跟随本机引擎时钟，背景音乐联动以本机媒体会话为主、音频焦点为辅。

> 属于 `zhibo` 直播项目子项目。总览见 [../README.md](../README.md);跨项目规则见 [../CLAUDE.md](../CLAUDE.md)。
> 整合大方案见根 [`../KARAOKE_SYSTEM.md`](../KARAOKE_SYSTEM.md);配套 PC 端在 [`../live-remote/`](../live-remote/)。

## 页面与操作

电脑直播底栏依次是「演唱」「队列」「待唱」「遥控」。手机直播保留「演唱」和「队列」，仅在设备有红外发射器时显示「遥控」。

1. **演唱**是默认页，显示逐字歌词、音准线，可升降调、切换伴奏和原唱、前后跳 5 秒。电脑直播可切换五个声卡场景。手机直播支持红外时显示原音、唱歌、闪避和静音四个快捷键。
2. **队列**可点歌、长按拖动重排等待歌曲、播放下一首或结束本首。
3. **待唱**汇总送礼达标后点歌的观众清单，可与电脑同步移除整份待唱。
4. **遥控**在电脑直播时提供 MIDI 长按归位或 VST3 连接与场景状态、评论点歌榜、送礼飘屏，以及 Studio One、滚动歌单、悬浮绿幕、音准线和礼物菜单的显隐开关。手机直播时这里是 DBS 二代声卡的红外面板。

各页都有可拖动的 **BGM 悬浮球**，点开可控制背景音乐和演唱联动。打开设置、同步页或点歌抽屉时暂时隐藏。

**「礼物菜单」**控制绿幕上给观众看的礼物引导条。原始评论、收礼明细和在线人数只在电脑[单屏看板](../live-remote/README.md#单屏看播windows可独立运行)查看。手机可看送礼点歌的待唱清单，投票和送礼点歌均不会自动把歌加入队列。

演唱页可直接打开点歌抽屉，关闭后留在原页。连点加歌时可用空格组合歌名和歌手关键词，列表会在键盘上方保留可滚动区域。
电脑模式仅在 WebSocket 接受点歌请求后提示已发送，手机模式在本地入队后提示已加入。等待队列按可视范围渲染，拖动期间预览顺序，松手才提交。清空需确认，当前歌曲继续保留。

电脑直播时，WebSocket 客户端连接 `ws://<电脑IP>:8765/ws`，曲库走 `GET /library`。详见[电脑端 K 歌 API](../live-remote/README.md#karaoke-api)。

**设计规范(开发基准):** [`UI_SPEC.md`](UI_SPEC.md)(配色/字体/圆角/组件/交互/字段映射)。
原型与说明:`../UI design/App prototype development plan/`。最初 brief:[`UI_DESIGN.md`](UI_DESIGN.md)(历史留存)。

> 早期安卓端用 `OverlayService` 把 WebView 叠在手机版 WeSing 上。现在两种模式都使用全屏原生 Compose，无需 scrcpy 投屏。

### 待唱（电脑直播）

1. 在电脑「场控」打开抖音网页、进入直播间并等到已连接。在「互动设置 → 礼物门槛」设置送礼点歌的门槛。手机连上电脑后，打开底栏 **待唱**。
2. 每份达标送礼在该观众首次有效点歌后出现，按达标送礼时间先后排列。昵称旁显示送礼时间。再点歌会在同一份中追加备选，后续独立达标的礼物可另成一份。红色徽标显示待唱份数，清单为空时隐藏。
3. 点右侧 **移除**，核对昵称、时间和歌曲后再点 **确认移除**。电脑确认后同步移除整份，当前演唱和播放队列不变。确认期间若该份补歌、已被移除或手机重连，会提示重新核对。如果确认刚发出时清单发生变化，手机保留电脑返回的新清单并提示核对，旧确认不会自动移除新内容。

手机断开电脑或切换模式时清空内存中的清单。重连后重新同步，旧版电脑服务会显示升级提示。待唱内容不写入手机存储。电脑服务的 `/ws` 只为待唱额外通知版本号，手机在版本变化或重连时通过 `GET /pending-songs` 读取完整清单，包含短昵称、时间、备选歌名和必要的操作字段。使用时请连接可信局域网。

连续补歌时，手机会先显示已收到的快照，再拉取最新一版。网络故障时保留上次已确认的清单，提示自动重试并暂停移除。重试间隔从 0.6 秒逐步加到最多 8 秒，等待期间收到多个新版时只重试最新一版。

### 评论点歌（电脑直播）

1. 在电脑「管理 → 曲库管理」勾选歌单，在「场控」进入直播间并等到「已连接」。手机连上电脑后，进入 **遥控 → 评论点歌**，打开 **开启点歌榜**。旧版电脑服务没有该功能时，遥控页保留原有布局。
2. 观众在评论区发歌名投票。每条最多一票，每人每首每轮最多三票。命中电脑端[点歌排除词](../live-remote/README.md#送礼点歌与复盘)或被演唱保护拦截的评论不计票。手机显示轮次、状态、第一名和后续队列，投票明细和票数留在电脑。关掉开关会收起榜单、暂停收票，重新打开可继续本轮。已截止的榜单重新打开时仍保持截止。
3. 有第一名时点 **截止投票** 冻结结果，再点 **设为下一首** 才会安排榜首曲目。已有当前曲时，榜首排在后续队列最前面。空闲时直接载入榜首并保持暂停，在「演唱」或「队列」可查看当前曲。「后续队列」只列出当前曲之后的歌。
4. 点 **重置开新轮** 并确认，会清空本轮票数和每人每首的投票额度，按电脑当前歌单自动开榜。已排好的下一首保留。场控未连接或歌单为空时不能开新轮，仍可查看已有榜单并截止投票。

手机与电脑断开时操作禁用，电脑继续计票，重连后同步。电脑场控与直播间断开时暂停计票，同房重连后可继续。关闭看播网页、离房、切房或重启电脑服务会清空本轮。手机直播模式不提供评论点歌榜。

### 送礼飘屏（电脑直播）

1. 手机连上电脑后，在 **遥控 → 送礼飘屏** 打开开关。可以提前开启，未进房时会提示「等待抖音网页连接」。
2. 在电脑 **场控** 打开抖音网页并进入直播间，等到已连接。打开「悬浮绿幕」即可看到符合门槛的新礼物动画。无需打开单屏看板、点歌榜或静态礼物菜单。
3. 在电脑 **场控 → 互动设置 → 礼物门槛** 设置飘屏门槛，在 **管理 → 绿幕样式 → 送礼飘屏** 调整样式并模拟送礼。模拟功能只在电脑提供。

手机开关与电脑场控同步。手机与电脑断开时开关禁用，重连后按电脑状态显示。切换电脑后，旧连接迟到的状态和断线通知会被忽略。手机直播模式和旧版电脑服务不显示此项。飘屏协议只同步开关、抖音网页连接状态和操作令牌，送礼点歌的待唱清单单独获取。

## 手机直播模式(2026-10-11)

**场景**:手机声卡直播——一台手机跑本 App 放伴奏(3.5mm/USB-C **有线** AUX 进声卡;蓝牙延迟会让歌词超前),另一台手机开抖音推流。
电脑不在现场也能用:曲库事先同步到本机。**取舍**:抖音推的是摄像头画面,**观众看不到歌词**,歌词/音准线只给主播自己看(提词器)。

**架构(后端抽象)**:UI 不变,`RemoteViewModel` 变薄门面,按模式持有一个 `backend/KaraokeBackend`:
- `RemoteBackend` = 原 ViewModel 主体原样搬入(WS/归约/乐观锁/全部指令),PC 专有指令(场景/窗口/BGM 传输/连接)不进接口,
  门面用 `as? RemoteBackend` 转发。手机模式隐藏电脑连接横幅和电脑端控制，按本机硬件、媒体会话及权限显示相应操作。
- `LocalBackend` = `audio/LocalEngine` + `local/LocalLibrary` + 本地队列。**队列语义镜像 pc-service**:点歌空闲时载入暂停不自动开唱、
  ⏭=载入并播、唱完→下一首载入暂停/清空、载歌下发默认调(本地覆盖 `key_<mid>` 优先,否则 PC 清单 `key`)。`connected` 恒 true。
  长按演唱页调式胶囊 = 把当前调存为这首默认调。
- `AppState.mode` + `isPhone/hasScenes/hasRemoteTab/hasBgmTransport` 能力标志;模式存 `cfg.mode`(`pc|phone`),null → `ModeSelectScreen`。

**本地曲库** `local/LocalLibrary`:`<外部私有目录>/library/<mid>/{acc.pcm, vocal.pcm, karaoke.json, meta.json}`。PCM 为**明文** s16le 立体声
44100(pc-service 下发时边读边解 XOR,**密钥不出 PC**);`karaoke.json` 就是 `/song/{mid}/karaoke` 的原文(共用 `model/LyricsJson.parseKaraokeJson`);
`meta.json` 最后写=完整标记,含 PC 侧 `acc_size/acc_mtime/vocal_*/lyr_mtime` 供增量比对,另存 `setlist_pos`(PC 歌单勾选次序,-1=未勾选;
**只读镜像**,`setlistTitles()` 按次序出歌名)。点歌次数/调式覆盖在 SharedPreferences `local_lib`;
**点歌次数手机端独立从 0 计、不与 PC 同步**(作者定,2026-10-11;`plays_seed` 只是快照不参与计数)。
**卸载/清数据即清空**(重同步≈10 分钟);`backup_rules`/`data_extraction_rules` 已排除该目录。

**同步** `sync/SyncManager` + `SyncScreen`(设置页「同步曲库 →」):拉 `/library/manifest` → 逐歌比对 → 单连接顺序下载 `/song/{mid}/pcm/{acc|vocal}`
(`.part` + `.part.json{size,mtime}`,`Range: bytes=N-` 续传,收 200 则重来;长度校验后 rename)+ `karaoke.json` → 写 meta。取消保留 .part;
PC 已删的歌只列出、按钮删;同步前查空间。140 首 ≈ 17 GB,WiFi 20–40 MB/s ≈ 8–15 分钟。**开播前同步完**,别边直播边同步。
**导出歌单(2026-10-20)**:「开始同步」下方「导出歌单到剪贴板(N 首)」——把上次同步时 PC 勾选的歌单歌名**一行一个、按电脑勾选次序**
复制到剪贴板(`RemoteViewModel.exportSetlist` → `LocalLibrary.setlistTitles`),**歌名去掉方括号注释**(`成都[live][-1]`→`成都`,
半角 `[]`/全角 `【】` 都删,`LocalLibrary.cleanTitle`),完成 Toast「已复制 N 首」,空则 Toast 提示先在电脑勾选再同步。
Toast 层已挪到 `MainActivity` 根 Box 最后绘制,压在设置/同步/抽屉覆盖层之上(原先被全屏同步页盖住看不见)。清单里仅
`setlist_pos` 变化也会重写 meta(metaOnly),所以电脑改完勾选再点一次同步即可刷新,不用重下音频。手机端只读、不改 PC 歌单。

**音频引擎** `audio/`(纯 Kotlin,无 NDK):
- `Wsola.kt` 逐跳等价移植 Python audiotsm WSOLA(`L=1024,S=512,tolerance=512`,周期 Hann,`H=int(512*speed)` 保留截断语义,**逐声道独立 delta 搜索**),
  线性缓冲+arraycopy 平移替代环形缓冲;`Resampler.kt` 逐行移植 PC `audio_engine.py` 的向量化线性插值;`PitchPipeline.kt` **拉模型**
  (输出不够才喂恰好一跳,余量有界;PC 的推模型 rbuf 会随截断误差无限增长)。`semi==0` 直通。
- `PcmSource.kt`:两轨 **mmap**(`FileChannel.map`),不进 Java 堆;切轨=换引用;越界补零。
- `LocalEngine.kt`:一条生产者线程独占 `AudioTrack`(MODE_STREAM / float / 300 ms 缓冲 / 阻塞 write 自然限速),控制线程只改 `gen/base/semi/vocal/playing`,
  生产者见 gen 变化 `pause+flush` 重建管线(切调/seek/切轨=当前输出位置硬切,同 PC)。**不申请、不响应音频焦点**(App 抢焦点是为了让 QQ音乐 暂停,伴奏绝不因焦点丢失而停)。
  播完:全部写出后等混音器排空再发 `onEnded`,**排空等待有超时**(剩余帧时长 + 600 ms;歌尾瞬间切轨时新代只剩几帧,head 可能永远追不上
  written,不设超时会 playing 卡 true 不触发 ended——2026-10-11 真机踩坑);结束后位置钉在歌尾(`endedFlag`),再按播放从头来(同 PC)。
- **位置时钟(修掉 PC 端歌词超前漂移)**:`srcFrame(o) = base + (H−512) + o·factor·H/512`,o=本代混音器已消费帧(`playbackHeadPosition−headBase`)−输出延迟
  (默认 130 ms = vivo V2408A 实测 `getTimestamp` 130–147 ms,播放中每秒 EMA 校正)。残差=WSOLA 对齐偏移 ∈ ±512 帧(≤11.6 ms),随调式有恒定偏向但**有界不累积**(PC 的 `base+out` 会累积到 0.5 s)。
  **注意自测里"相对墙钟的漂移"是预期的**:`int(512·speed)` 截断让音频本身慢 0.1–0.2%(−2 调 ≈ −1.2 ms/s、+7 调 ≈ −2.2 ms/s),时钟跟音频不跟墙钟。
- 播放头:`rememberEnginePlayhead(clock,…)` 每帧直读引擎时钟,无需驯化;仍只在绘制作用域读(性能红线不变)。音量键不拦截,媒体音量即伴奏音量(增益 1.0)。
- 有歌在台上/同步中 `FLAG_KEEP_SCREEN_ON`。

**BGM 联动**(手机模式,`bgm/`):**主路径是媒体会话直控**——实测 QQ音乐 对音频焦点的 `LOSS_TRANSIENT` 不理会(焦点栈显示已通知、
会话仍 PLAYING,2026-10-11 vivo V2408A),与 PC 端"媒体键不可靠 → SMTC 会话有方向控制"同一结论。
- `BgmSessionListener`:空实现的 `NotificationListenerService`,只作权限锚点——用户授「通知使用权」后 App 才能
  `MediaSessionManager.getActiveSessions` 读到其它 App 的会话。授权入口在 BGM 悬浮面板「去授权」(跳系统设置),回前台 `onResume` 自动重查;
  调试机可 `adb shell cmd notification allow_listener com.example.liveremote/.bgm.BgmSessionListener`。
- `BgmMediaControl`:按 `MUSIC_PACKAGES`(QQ音乐 优先,网易云/酷狗/酷我备选,否则任一有播放态的会话)挑 `MediaController`,
  提供有方向 `pauseIfPlaying/play/pause/next/prev` + 歌名/播放态回读(`registerCallback`),状态经 `LocalBackend.setBgmSession` 进 `AppState`
  (`bgmSession/bgmGranted/bgmPlaying/bgmTitle/bgmArtist`),悬浮面板因此能显示"小行迹 - 赵雷"并有上/下一首。
- `BgmFocusLinker` 开唱时申请 `AUDIOFOCUS_GAIN_TRANSIENT` 辅助暂停，并通过 `pauseIfPlaying()` 记录是否由联动暂停。
  停唱后只恢复由联动暂停的音乐。支持分应用音量时立刻渐入，否则等待 2 秒再恢复。手动切换播放或暂停时 `userTookOver()` 取消当次恢复。
  焦点丢失回调故意忽略。ViewModel 的 `interlockBgm` 边沿检测两模式共用,PHONE 分支转给 linker。
- 无音量渐变时的真机验证结果为开唱后 QQ 音乐立即暂停，停唱约 2 秒后恢复，缓冲内再开唱会取消恢复。QQ 音乐原本暂停时不会自动播放。
- **BGM 音量(vivo 分应用音量,`BgmAppVolume`,2026-10-11 逆向)**:Android 标准 API 无按 App 调音量,但 vivo 系统音量面板
  (`SystemUIPlugin` 的 `VivoVolumeDialogImpl`)就是用**公开 API** `AudioManager.setParameters("appMediaVol_<包名>=<0..15>")` 下发的,
  由 `vivo-media.jar` 的 `VivoAudioVolumePolicy.setMediaVolumeForApp` 接收并持久化到 `Settings.System.app_individual_mediavol_saved_string`
  (`VIVO_MEDIA_VOL_INDIVIDUAL:pkg=v;…`,未出现的包 = 满格 15)。普通 App 只需 `MODIFY_AUDIO_SETTINGS`(普通权限)。
  **读回走设置字串**(`getParameters` 对这些键返回空,面板用隐藏方法);**直接写设置字串不生效**(只是持久化)。系统面板的滑块不随我们
  的写入联动,但声音确实变。据此复刻 PC 端联动:①BGM 面板在手机模式显示**音量滑块**(满格 = **8/15**,`SLIDER_MAX`——BGM 不需要太响,量程压在前半段、分辨率更细,数值显示 n/15;`ContentObserver` 回读系统侧手动改动,超出量程的档显示为满格);
  ②开唱 **~0.7 s 渐降到 0 再暂停**;停唱**立刻恢复播放并从 0 用 2 s 渐入回原值**(作者定:不要空等 2 s 再直接放),渐入途中又开唱则中断、
  从当前音量渐降回 0 再暂停(无分应用音量的机型退化为 2 s 后直接播放);③演唱中拖滑块只更新恢复目标;手动点播放/暂停
  (`userTookOver`)立刻恢复音量;④渐降前把原值记进 prefs `bgm_prev_vol`,App 若在演唱中被杀,下次进手机模式 `restorePrevIfAny()` 恢复,
  不会让 QQ音乐 一直静音。仅 vivo 且 `app_volume_adjust_individual=1` 时启用(`supported`),其它机型无滑块、无渐变、只 pause/play。
  真机:开唱 2→0 再 PAUSED;停唱立即 PLAYING 且 2 s 内 0→原值渐入;滑块驱动 QQ音乐 音量。

**验证**:`gradlew :app:testDebugUnitTest --tests "com.example.liveremote.audio.*"`(先 `python tools/gen_wsola_vectors.py` 用 PC audiotsm 生成对照向量,
已 .gitignore)——逐跳 delta 序列、拉伸输出、重采样输出、拉/推模型等价、速度 1 脉冲滞后恰 512 帧。真机无头自测 `audio/EngineSelfTest`:
`adb push acc.pcm vocal.pcm /sdcard/Android/data/com.example.liveremote/files/test/` 后
`adb shell am start -n com.example.liveremote/.MainActivity -a com.example.liveremote.ENGINE_TEST --es dir test --ei key -2 --ei secs 60`,
logcat 看 `wall/pos/drift/lat/hop`(通过:|drift|<30 ms、无欠载、ended 一次)。

## 代码结构

| 路径 | 作用 |
|---|---|
| `ui/theme/` | `Color.kt` 定义配色，`Theme.kt` 定义深色主题和字号。 |
| `net/RemoteClient.kt` | OkHttp 线程解析 WebSocket 消息，主线程按连接标识核验后更新状态。断线后等待 2 秒重连，手动断开或切换电脑会取消旧重连任务。曲库、歌词和待唱通过 HTTP 请求。 |
| `model/PendingSongs.kt`、`net/PendingSongsSync.kt`、`ui/screens/PendingScreen.kt` | 待唱清单校验、版本同步、断线清理、逐份展示与移除确认。 |
| `model/Models.kt` | 数据模型:`Mode`/`AppState`/`Song` 等;`LyricsJson.kt` 卡拉OK JSON 解析(远端/本地共用)。 |
| `model/SongVote.kt`、`ui/screens/SongVoteCard.kt` | 评论点歌榜的控制状态、操作条件和遥控卡片。 |
| `model/GiftFly.kt`、`ui/screens/RemoteScreen.kt` | 送礼飘屏的状态读取、过期操作拦截、遥控开关与场控连接提示。 |
| `RemoteViewModel.kt` | 薄门面:按模式持有后端、聚合 state/library/lyrics/toast、转发指令;演唱↔BGM 联动边沿检测(两模式共用)。 |
| `backend/` | `KaraokeBackend` 接口;`RemoteBackend`(PC 模式,原 ViewModel 主体);`LocalBackend`(手机模式:引擎+本地队列)。 |
| `audio/` | 手机本地引擎:`Wsola`/`Resampler`/`PitchPipeline`(变调管线)、`PcmSource`(mmap)、`LocalEngine`(AudioTrack)、`EngineSelfTest`。 |
| `local/LocalLibrary.kt` | 本机曲库目录/meta/歌词/点歌次数/调式覆盖。 |
| `sync/SyncManager.kt` | 曲库增量同步(Range 续传、进度/速度)。 |
| `ir/IrBlaster.kt` | DBS 声卡红外遥控:读 `assets/ir_codes.json`,NEC 扩展帧生成 + `ConsumerIrManager.transmit`。 |
| `bgm/` | 手机模式 BGM 联动:`BgmSessionListener`(通知使用权锚点)、`BgmMediaControl`(媒体会话直控 QQ音乐)、`BgmAppVolume`(vivo 分应用音量 setParameters + 回读/渐变/兜底)、`BgmFocusLinker`(开唱渐降暂停/停唱恢复渐升编排 + 辅助焦点)。 |
| `MainActivity.kt` | Compose 入口，按 `hasRemoteTab` 控制遥控页，管理模式选择、连接横幅、设置和同步页、悬浮 BGM、亮屏、Toast、自测 intent。 |
| `ui/screens/` | `SingScreen`、`QueueScreen`、`PendingScreen`、`RemoteScreen`、`PickerSheet`、`ModeSelectScreen`、`SettingsScreen`(模式切换)、`SyncScreen`。 |
| `ui/components/IrKeys.kt` | 红外键按钮(三态:未录码/选中/按下闪烁)+ `rememberIrFlash`。 |
| `ui/components/` | `KaraokeStage`(音准线+逐字歌词 Canvas)、`Playhead`(`rememberPlayhead` 驯化版 / `rememberEnginePlayhead` 引擎直读版 + `SmoothProgressBar`)、`BgmFab`(`compact` 手机模式)、通用卡片/胶囊/按钮。 |

> **性能红线(2026-07-13,卡顿排查后立)**:进度/歌词的本地插值用 `rememberPlayhead` 返回的 `State<Int>`,
> **只能在绘制作用域(`Canvas` onDraw)或 `derivedStateOf` 里读 `.value`**。切勿把插值后的进度写回全局
> `AppState`/每帧重建 `st` 传给页面——那会让整棵树 20fps+ 重组,直接卡死 UI 线程(老版就是这么卡的)。
> 详见根 [`../KARAOKE_SYSTEM.md`](../KARAOKE_SYSTEM.md) "性能红线"。
>
> **歌词和音准时间轴**：切歌时用 `KaraokeTimeline` 建索引。排序后的音符用二分定位可见区间，
> 保留从屏幕左侧延伸进来的长音和最小宽度音符，只有旧曲库的乱序音符沿用全量判断。
> 歌词定位保留重叠时取第一条未结束行的规则；同一行缓存文本和字块边界，高亮只更新一段颜色。
> 矮屏上音准区随舞台高度缩小，优先留空间给歌词。用 720 个音符、100 行歌词模拟 4 分钟的 60Hz 播放，
> 每帧供像素过滤的候选音符从 720 个降到平均 19.2 个，逐帧得到相同的可见数量、临近音符状态和歌词行。
>
> **播放头同步策略(2026-07-13 二次修卡顿)**:服务端每 ~500ms 回推的 `k_pos` 带传输延迟+抖动,
> **禁止每拍硬重锚**(老版 `LaunchedEffect(posMs)` 每次回推向后跳几十 ms,歌词高亮一卡一卡)。
> `rememberPlayhead` 现为:**关键节点(开播/暂停/seek/换歌,偏差 >350ms)才硬校正**;平时把偏差
> 折算成 ±10% 内的速率微调(clock slewing),约 1s 内悄悄追平——播放头单调平滑,又不与电脑端漂移。

> **UI/交互约定(2026-07-13)**:
> - **音准线几何一律用 dp**(`KaraokeStage` 里 `DP_PER_SEC=60`/`HEAD_RATIO=0.30`/`NOTE_H_DP=10`,DrawScope 内
>   `.dp.toPx()`)。别用裸设备像素——高 DPI 手机上会又小又挤成一堆散点。音高来自 `GET /song/{mid}/karaoke`
>   的归一化 `pitch∈[0,1]`,渲染再压进 `[0.12,0.88]` 留上下白边(仿 PC ±2 半音)。
> - **音准块高亮对齐 PC 播放器(2026-07-15)**:每块**底色全白(`C.LyricWhite`)=未唱**,落在播放头左侧的部分
>   `clipRect` 裁出来铺**青色(`C.Accent`)=已唱**,正在唱的块青色填到播放头处——即"唱过染色、没唱是白",
>   与电脑绿幕播放器 `_draw_pitch` 同法。旧版"未唱蓝底 `NoteIdle` / 仅当前块白填"已废弃。
> - **按压手感统一在 `noRippleClick`**(`Common.kt`),全 App 按钮通吃,三层叠加做"实体键"效果:
>   ①**弹性缩放**——按下弹到 0.96、松手回弹(spring),是"按下去"的主体现;②`drawWithContent` 叠淡高亮;
>   ③按下瞬间一次极轻触感(`TextHandleMove`)。关键实现:缩放的 `graphicsLayer` **前置**到整条链最外层
>   (`Modifier.graphicsLayer{…}.then(this)`),这样它包住调用方的 `clip/background/内容`,是整枚按钮
>   (含底色描边)一起缩,而非只缩里面的图标/文字——绕开了"graphicsLayer 依赖链中位置、易只缩内容"的坑。
>   graphicsLayer 只改绘制不改测量,前置不打乱布局。
> - **长按确认**用 `HoldToConfirmButton`(如遥控页"归位",按住 2s 进度填满即触发,中途松手取消);
>   触发瞬间中等震动(`LocalHapticFeedback` LongPress)+ 进度条立即清空。MIDI 归位请求发出后，收到电脑端 `scene=null` 才清空选中状态。
> - **电脑声卡场景**以电脑回传的 `scene` 为准。旧版电脑端未提供 `studio_mode` 时默认 MIDI。
>   VST3 模式隐藏归位，`studio_pending` 时显示待确认，仍可改选。`studio_connected` 为假时禁用切换，
>   演唱页提示连接异常，遥控页可查看完整的 `studio_error`。
>   从 VST3 切回 MIDI 后，先在电脑设置页核对映射并确认「静音记录归位」。等待确认时手机禁用场景切换和归位。切换电脑或断开连接会清空上一台的声卡状态。
>   VST3 就绪后，遥控页根据 `studio_muted` 显示已开启的通道或“四路已闭麦”。四个布尔值依次对应聊天、湿唱、干唱、喇叭，`true` 表示静音。
>   同时开启多路时，演唱页标注“多开”，不高亮预设，仍可点选单个场景。旧版未提供完整四路数据时沿用 `scene`。
> - **乐观更新防闪动**。电脑模式的 `RemoteBackend` 对调式、音源、进度、播放和伴奏音量设置 `*LockUntil` 抑制窗(1.2s)，
>   期间忽略服务端对该字段的回推,等播放器把新值上报再放行;配合演唱页 `AnimatedContent` 让调号平滑过渡显示 `+1`。
> - **电脑直播的音量键**。已连接且有当前曲时，`MainActivity.onKeyDown` 拦截音量键，先正常调手机
>   媒体音量(弹系统音量条),再把百分比经 `kvol` 同步给播放器(伴奏音量 = 手机媒体音量百分比);开唱换歌
>   时也会同步一次。空闲/未连接时音量键保持系统默认行为。
>   **例外——连接首帧方向反转(2026-07-13)**:刚连上/重连后第一帧 state,以后端 `k_vol`(服务端有跨重启
>   持久缓存)为准,静默把手机媒体音量设过去,并跳过该帧的换歌 push;之后恢复"手机 → 后端"。
> - **点歌抽屉下拉收起(2026-07-13)**:`PickerSheet` 头部(把手+标题行)可下拉——`Animatable` 存位移,
>   面板用 **lambda 版 `offset{}`**、蒙层淡出用 `graphicsLayer{}`(高频值只在布局/绘制阶段读,拖动零重组,
>   符合性能红线);`draggable` 自带松手速度,下拉超 1/4 高度或快甩(>1500px/s)即收起,否则弹回。
>   手势不挂列表区,避免与 `LazyColumn` 滚动嵌套冲突。
> - **点歌列表按点歌次数倒序(2026-07-16)**:`Song` 加 `plays` 字段(pc-service `/library` 返回,
>   每次点歌 +1 存 `library.json`);`RemoteViewModel.refreshLibrary` 由"按歌名排序"改为**按 `plays`
>   倒序、同次数按歌名升序**——常点的歌浮到点歌抽屉最前。服务端也已按 `plays` 倒序返回,前后一致。
> - **点歌次数可见 + 抽屉开时重拉曲库(2026-08-06)**:此前曲库只在**连接时**拉一次,本场点过的歌
>   服务端次数涨了、手机列表却按旧数据排,看着像"没按次数排序";且次数不可见,大量同次数歌按歌名排
>   也显得乱。现改:①打开点歌抽屉即 `refreshLibrary()` 重拉(次数/排序保持最新);②每行右侧显示
>   "N次"(0 次不显示,免噪音);③点歌成功本地 `plays` 即时 +1(**不重排**,避免正在浏览的列表行
>   跳动,新顺序下次开抽屉生效)。
> - **点歌抽屉触底分页(2026-07-14)**:`PickerSheet` 的 `LazyColumn` 只喂过滤结果的前 `visible` 条
>   (每批 `PICKER_PAGE=60`),`derivedStateOf` 监听"最后可见项进入倒数 6 条"→ 追加一批;追加后若仍在
>   底部附近,`shown.size` 变化会让 effect 重跑继续追加,直到离开底部或全部显示(不会卡在"差几条不加载")。
>   搜索关键词变化时，`remember(terms)` 会重置回首批，末尾有"上滑加载更多 · x/y"提示行。大曲库首开面板/
>   清空搜索不再整表 diff+测量掉帧。
> - **悬浮球位置持久化(2026-07-13)**:`BgmFab` 把球位置按**归一化比例**存 SharedPreferences
>   (`cfg` 的 `fab_rx/fab_ry`),拖动结束写盘;启动时在 remember 初始化块**同步读回**(prefs 早被
>   ViewModel 加载,内存命中)→ 首帧渲染前位置已就绪,启动即上次位置、不跳动。展开面板跟随球位置弹出。
>   球底左右**两枚对称状态点**:右下=BGM 播放状态(绿=播放中/灰=未播放),左下=**演唱联动**状态
>   (绿=已开启/灰=关闭),不展开面板一眼可辨两态。
> - **电脑直播的演唱与 BGM 联动**（2026-07-14）。`RemoteViewModel.interlockBgm` 在开唱时自动暂停 QQ 音乐，停唱
>   **延迟 2s**(`bgmResumeJob` 协程,期间又开唱/手动操作即取消)再自动恢复(仅恢复联动暂停过的)。
>   全程发**有方向且幂等**的 `{"cmd":"bgm","action":"pause"/"play"}`(服务端已在目标状态则不动)——
>   不再用无方向 `playpause`,本地 `bgmPlaying` 过期也打不反方向(旧版"手动暂停 BGM 后自动化失灵"即此)。
>   **联动总开关**在 BGM 悬浮面板底部("演唱联动" Switch),存 `cfg` 的 `bgm_auto_follow`(默认开);
>   关闭即取消待办恢复+清记账,完全不介入。手动 `bgmToggle` 只取消当次待办,下个演唱周期照常联动。
> - **返回键**。由 `App` 的 `BackHandler` 依次处理同步页、设置页和点歌抽屉，优先关闭浮层。
>   否则两次返回才退出(第一次弹"再按一次退出程序",2s 内再按 `finish()`),防误触退到桌面。
> - **演唱页无歌态(2026-07-13)**:`hasSong=false`(队列唱完/空闲)时**不整页替换**——布局保持,声卡快切
>   与悬浮 BGM 照常可用;演唱相关控件(播放/步进/升降调/音源/进度)置灰禁用(`alpha 0.4` +
>   `noRippleClick(enabled=false)`),歌词舞台位置换成 `PickGuide`("去点歌"引导)。空闲时忽略播放器残留的
>   `k_pos/k_dur`(它还载着上一首),进度显示 0:00。配合 PC 端"唱完切下一首开头暂停"(见 live-remote README)。

- `applicationId = com.example.liveremote`,minSdk 26,targetSdk 36,compileSdk 36.1,AGP 9.2.1(内置 Kotlin)。
- Gradle 走国内阿里云镜像(见 `settings.gradle.kts`)。

## 构建/运行

1. Android Studio 打开本目录,Gradle 同步(首次较慢,走镜像 + 下 Compose 依赖)。
2. 在本目录用 JDK 21 运行 `./gradlew :app:assembleDebug` 构建。连接调试设备后可用 `./gradlew :app:installDebug` 安装。
3. 需要遥控或同步曲库时，[启动电脑端服务](../live-remote/README.md#4-运行)，让两台设备处于互通的局域网。在电脑「管理」页查看 IP，默认端口为 8765。
4. 首次启动选择直播模式。点演唱页右上角状态点打开设置，填写电脑 IP。
   - **电脑直播**点「连接」，之后启动会尝试重连已保存的地址。
   - **手机直播**点「同步曲库 →」再点「开始同步」。同步完成后可离线使用，日常播放无需启动电脑服务。

## 实现与验证记录

- **待唱和连接离线回归**在本目录运行 `./gradlew --offline :app:testDebugUnitTest --tests "com.example.liveremote.net.*" :app:assembleDebug`。用合成快照和排队回调覆盖大清单、同版去重、补歌、过期确认、切换电脑、旧连接回调、断线重连、旧服务和持续更新时的网络退避。
- **送礼飘屏离线回归**使用 `./gradlew --offline :app:testDebugUnitTest --tests "com.example.liveremote.model.GiftFlyTest" :app:assembleDebug` 检查进房前预开、断线、字段异常、旧服务、重复操作和过期令牌。无需接入手机或直播间。
- **评论点歌离线回归**在本目录运行 `./gradlew --offline :app:testDebugUnitTest --tests "com.example.liveremote.model.SongVoteTest" :app:assembleDebug`。使用模拟状态验证新旧服务、断线、开榜、截止、排歌和过期令牌，不连接直播间或手机。
- **已落地(2026-07-13)**:据原型用 Compose 实现三页签 + WS 客户端,`assembleDebug` 通过出 APK。
  三页签 + 队列长按拖拽 + 点歌抽屉 + 遥控 + 悬浮 QQ音乐 + 演唱↔BGM 联动 + 设置全实现;
  **演唱页卡拉OK数据已打通**(切歌时拉 `GET /song/{mid}/karaoke` → `KaraokeStage` 渲染逐字高亮 + 音准块 + KTV 圆点)。
- **电脑模式回归项目**包括 WebSocket 状态、播放进度插值、切歌后的歌词和音准、队列拖动重排及 BGM 悬浮球。详见 [整合方案](../KARAOKE_SYSTEM.md)。
- **手机直播模式(2026-10-11,真机 vivo V2408A / Android 16 全部验证通过)**:引擎自测(−2 调/原调/+7 调、切轨、seek、暂停恢复,
  作者 AUX 试听音质 OK,每 1024 帧渲染 2–3 ms);PC 模式回归(连接/点歌/播停/调/seek/原唱/BGM 联动);模式切换双向;
  同步 140 首 13.2 GB 约 7 分钟(26–37 MB/s),取消→续传正确;本地点歌/队列/⏭/空队列清台/默认调(本地覆盖 +2 与 PC 清单 −2)/长按存调/
  BGM 联动(**音频焦点对 QQ音乐 无效 → 改媒体会话直控**,需通知使用权,已真机验证开唱暂停/停唱 2 s 恢复)+ **vivo 分应用音量**
  (`setParameters("appMediaVol_<pkg>=0..15")`,面板滑块 + 开唱渐降/恢复渐升,真机验证);歌尾与"歌尾切轨"两条 ended 路径。真机揪出两个 bug 已修:①`publish{ copy(queue = queue.toList()) }`
  里 `queue` 被接收者 `AppState.queue` 遮蔽(拷了旧队列,队列页永远空)→ 后端列表改名 `pending`;②排空死等(见上引擎节)。
  Compose lambda 里读后端字段时留心与 `AppState` 同名字段遮蔽。
- **DBS 二代声卡红外遥控(2026-10-19 完成,真机全键生效)**:
  - 发射:`ir/IrBlaster` 封装 `ConsumerIrManager`(vivo V2408A `hasIrEmitter()=true`,载波 30/33/36/38/40/56 kHz,NEC 帧 ~108 ms),
    `TRANSMIT_IR` 普通权限;码表 `assets/ir_codes.json`(`addr` 两字节按发送顺序、`keys` 键名→命令字节、`groups` 面板分组行列),
    `necPattern()` 生成 9000/4500 引导 + 32 位(addr0, addr1, cmd, ~cmd,LSB 先行)+ 560 结束 + 40 ms 静默;连发间隔 ≥120 ms。
  - 取码:VS1838B 接麦克风口那条路被 Realtek 的 +30 dB 增益/交流耦合搞得信噪比太差、没解出来(`tools/ir_capture.py` 留作备用);
    最终用 **QUNDA QD-JMY2025 红外解码仪**:显示"电路 6121"= NEC,用户码 0B0F,"数据码"前两位 = 命令字节,末位是重复帧计数(不是数据)。
    七段管字形:8 缺底边 = A、小写 b/d。**地址字节顺序用手机真机试出**:先发 0B 再发 0F 声卡有反应。
  - 全部 32 键已入码表并真机逐键验证:原音 02/唱歌 06/大厅 0A/降噪 03/闪避 1F/音效停止 18;伴奏−01 +05/话筒−43 +40/耳机−15 +09/
    录音−46 +1D/静音 44;混响−0C +5E/高音−0D +1A/低音−07 +1B/话筒增益 0B(遥控器放大镜键);气氛音−08 +5A、气氛0–6 = 1C/42/52/4A/58/16/11
    (遥控器底部 −/0/+ 与数字键);蓝牙 47/48V电源 45。
  - UI:手机模式下**遥控页**变为五组红外面板(`IrKeyButton`,未录码置灰;按下整键青色闪 180 ms `rememberIrFlash` 作发射反馈);
    **演唱页**控制条原声卡场景行换成 原音/唱歌/闪避/静音 四键——原音/唱歌互斥保持选中(`RemoteViewModel.irMode`,红外无法回读,
    只记本 App 最后发出的),闪避/静音只闪一下。`AppState.irAvailable` 控制遥控页签在手机模式是否显示。
  - 调试:`IR_PROBE` intent 仍可用;vivo 会吞 App 的 Debug 级日志,发射日志用 `Log.i`(tag `IrBlaster`/`IrSend`)。
