# 直播遥控系统

Windows 控制台、安卓 App 和网页使用同一个直播后台服务。服务通过 MIDI 切换 Studio One 声卡场景，控制绿幕歌词和曲库，并为手机和网页提供 QQ 音乐播放与音量控制。

```
[安卓 App / 网页] --局域网 WebSocket--> [电脑后台服务] --MIDI--> Studio One
[Windows 控制台] --本机控制指令-------> [电脑后台服务] --SMTC / pycaw--> QQ 音乐
                                                  \--管道 IPC--> 绿幕播放器
```

> QQ音乐 的播放/暂停/切歌走 **SMTC 会话有方向控制**(winrt 子进程按 AUMID 锁定 QQ音乐 自己的
> 会话),不再模拟无方向的全局媒体键——后者会被路由到抢占系统当前会话的 App(WeSing/浏览器/
> 直播伴侣),曾是"手机控 BGM 时好时坏、正在播的歌不同步"的根因。详见 `DEV_LOG.md` 二·补。

---

## 一、电脑后台服务(pc-service)

### 1. 安装依赖
```powershell
cd pc-service
python -m pip install -r requirements.txt
```

### 2. 准备音频设备

接好声卡或耳机。只用伴奏和歌词时可以关闭 MIDI。需要 Studio One 场景切换时，先安装 loopMIDI，
创建一个虚拟输出端口，例如 `loopMIDI Port`。已有其他端口也可直接选择。

### 3. Studio One 映射

在 Studio One 的外部设备中添加 **Mackie Control**，把「接收自」设为电脑端的 MIDI 发送端口。
如需回传，请另建一个端口，选为 Studio One 的「发送到」和电脑端的「MIDI 回传」。默认关闭回传。
Mackie 当前一组的第 1–8 轨对应静音音符 16–23。首次使用、切换轨道组或更换映射时，
先在混音台解除四条目标轨的静音，再在设置里执行「静音记录归位」。这一步只重置记录，不发 MIDI。

### 4. 运行
```powershell
python server.py
```
启动后终端会打印:
```
手机浏览器测试网页:  http://192.168.x.x:8765
App WebSocket 地址:  ws://192.168.x.x:8765/ws
```
Windows 首次启动会打开「直播遥控」控制台。单击托盘图标把它带回前台，右键菜单提供控制台显隐、设置和退出。
控制台、设置、曲库等工具窗口和独立的歌词、试听窗口共用托盘的蓝色声波图标。任务栏按「直播遥控」应用归组。若使用自定义图标，将 `ico.ico` 放到 `pc-service` 目录并重启电脑端即可。
也可以双击 `pc-service/run_server.bat`。启动脚本优先使用本地或已激活的虚拟环境，然后尝试 Python 启动器和 PATH。

#### 托盘右键 → 设置

| 页面 | 可以调整 | 生效时间 |
|---|---|---|
| 声音输出 | K 歌伴奏、导入试听、试听音量、QQ 音乐音量所控制的播放设备 | 伴奏下次载歌、试听下次打开，QQ 音乐在当前音量操作结束后更新 |
| Studio One | MIDI 发送及可选回传端口、通道 1–16、聊天 / 湿唱 / 干唱 / 喇叭各自的轨道 | 保存后重连，四轨必须互不重复，闭麦作用于这四轨 |
| 本机路径 | 永久曲库、全民 K 歌缓存 `Res`、手机导入用的 `adb.exe` | 重启服务后一起生效，不移动歌曲。曲库和缓存应使用不同的目录 |

- 初次启动的伴奏优先用 `PLAYBACK 1/2 (ROUTIST R2)`，其他电脑自动跟随 Windows 默认播放设备。试听默认跟随系统，音量 40%。建议选择独立耳机。R2 的 `PLAYBACK 3/4` 用于麦克风监听，默认模式会拦截向它播放，手动指定前请核对路由。
- 按「刷新设备」重新枚举本机 WASAPI 播放设备和 MIDI 端口，未保存的选择会保留。指定设备离线或重名时不会按编号猜测。请在 Windows 为同名设备改名，接好后刷新并保存。重新点击播放可重试失败的伴奏。
- 如果 Studio One 页提示「MIDI 回传未连接」，发送端仍可切场景，静音状态暂用本地记录。接好回传端口，点「刷新设备」和「保存设置」重连。若混音台状态与记录不一致，按上面的步骤归位。
- QQ 音乐的实际播放输出在 QQ 音乐或 Windows 音量合成器中修改。这里选择要调音量的设备，自动模式只查找 QQ 音乐自己的播放会话。更改外部路由后可刷新并保存来重新连接。
- 「恢复本页默认」只重置当前页草稿，确认后按「保存设置」写入 `%LOCALAPPDATA%\LiveRemote\settings.json`。设备与路径留在电脑本机，手机和网页无需修改。已有 D 盘曲库沿用原位置，新电脑默认使用 `%USERPROFILE%\Music\KaraokeLibrary`。
  手动选择的路径会固定保存，即使它与当前默认位置相同。恢复本页默认并保存后，程序会在下次启动时重新查找默认路径。
- 需要在重启时保留暂停歌曲，可用 `python server.py --resume-paused <mid> <毫秒位置>`。只恢复已有曲目，保持暂停，不计为再次点歌。普通启动仍从空队列开始。

### 5. 使用 Windows 主窗口

- **直播**显示 MIDI 连接与当前声卡场景，可切换场景，并通过拨动开关控制绿幕歌词、Studio One 和礼物菜单。
- **管理**提供「曲库管理」「扫描导入」「礼物配置」「绿幕样式」和「设置演唱者」。「局域网遥控」的「刷新」读取活动网卡的 IPv4，打开网页和复制地址会随之更新。读取失败时保留上一个地址，并显示可重试的状态。
- 主控制台使用固定的紧凑尺寸，可拖动位置。曲库等工具窗有各自的最小尺寸，仍可放大；再次点击已打开的工具会带回原窗口，保留正在编辑的内容。
- 「置顶」在顶部服务状态右侧。点标题栏的叉号或按 Esc 会收成悬浮球，拖动主窗口贴边也可收起。悬停或点击悬浮球会淡入控制台，鼠标离开后淡出。自动收起时将鼠标移回控制台可恢复展开。关闭 Windows 动画效果时直接切换。
- 带「控」字的悬浮球可自由拖动，拖到屏幕边缘附近松手会自动吸附。位置跨重启保存。右键圆球选择「退出悬浮」可恢复普通窗口。托盘「隐藏控制台」会隐藏面板和圆球，退出程序需确认，默认选「否」。

桌面布局和交互在 `desktop_panel.py`，窗口定位、贴边和悬浮球在 `desktop_window.py`，DPI 与工具窗尺寸在 `desktop_dpi.py`。曲库列表由 `library_canvas.py` 负责绘制和处理行内输入。

### 6. 使用网页遥控台
手机连**同一个 WiFi**，用浏览器打开上面的 `http://192.168.x.x:8765`。网页遥控台支持声卡场景、Studio One 和绿幕歌词显隐、
K 歌伴奏播放和切歌，以及 QQ 音乐播放、切歌和音量调节。页面收到电脑状态后开放控制，断线时暂停操作并自动重连，也可手动重连。

归位前先在 Studio One 解除 4 条人声通道的静音，再在页面确认。

> QQ 音乐需要先建立播放会话。首次使用时若无法调节音量，请先在 QQ 音乐中播放一首歌，再检查所选设备。
>
> **稳定性(2026-07-14)**:server.py 启动即**全局禁用 comtypes 的 GC 自动 Release**
> (`_compointer_base.__del__` → no-op)。QQ音乐 暂停/切歌后 pycaw 的会话/设备 COM 指针会悬空,
> GC 触发 `Release()` 曾造成反复闪退(`_ctypes.pyd c0000005`)与堆静默损坏(`ucrtbase c0000409`),
> 开曲库管理窗(建大量 tk 控件触发 GC)/点歌开唱(BGM 渐变刷会话)最易命中。现在所有 COM 包装
> 故意泄漏不释放(单个几十字节,常驻服务可接受)。取证与细节见 `DEV_LOG.md` 2026-07-14 条目。

---

## 二、安卓 LiveRemote

- 电脑直播模式通过 `ws://192.168.x.x:8765/ws` 控制电脑服务，手机直播模式同步曲库后可在本机播放伴奏。使用说明见 [LiveRemote README](../LiveRemote/README.md)。

### WebSocket 协议
```jsonc
// App → 电脑
{"cmd":"scene","id":5}              // 切场景
{"cmd":"bgm","action":"next"}       // next / prev / playpause / play / pause
                                    // play、pause 有方向且幂等(已在目标状态则不动),供手机
                                    // "演唱↔BGM 联动"用——playpause 无方向,状态一过期就会打反
{"cmd":"bgm_vol","value":40}        // 音量 0-100

// 电脑 → App
{"type":"state","scene":5,"bgm_vol":40,"studio_connected":true}
```

---

## 三、K歌播放器托管 + 自动曲库(阶段一,已接入)

pc-service 现在也是**电脑端 K歌中枢**(总体方案见根 [`../KARAOKE_SYSTEM.md`](../KARAOKE_SYSTEM.md)):

- **托管 K 歌播放器**：服务启动时拉起隐藏且暂停的播放器。主窗口和 WebSocket 的 `player_toggle` 走播放器后台 FIFO，Qt 自己显隐并用 `VIS:0/1` 回报。如果播放器已退出，第一次显示歌词会拉起它。服务模式下 ESC 隐藏歌词，播放和音频引擎继续运行。
- **曲库导入**从「管理 → 扫描导入」打开，分为「K歌(带音准)」和「QQ(无音准)」两个页签。
  - **「K歌(带音准)」页签** = 全民K歌**缓存扫描**(控件移进本页签)。**来源二选一**(2026-07-26):顶部「扫描来源」单选 `电脑缓存 / 手机全民K歌`,**一次只扫一端**(避免两端数据互相干扰);选手机才启用设备下拉/扫码连接。打开默认电脑模式、不自动扫描,点『重新扫描』才扫。**检索框**(2026-07-26):按歌名/歌手过滤扫描结果(200ms 防抖,隐藏不匹配行、**保留勾选/改名不重建**);**结果按缓存时间(`mtime`)倒序**(最近缓存的在最上;候选带 `mtime`,扫完 `_resort_rows` 排序)。
  - **「QQ(无音准)」页签(2026-07-26 新增)** = **QQ音乐 登录态 API 在线搜索**导入(`qqmusic_import.py`)。补"特殊版只在 QQ音乐 有"的歌。顶栏:登录状态 + 登录类型(QQ/微信/QQ音乐App)+ 登录·退出 + 搜索框;结果表每行 `[☐ 默认不勾选 | 歌名 Entry | 歌手 Entry | 时长 | QQ | ▶试听]`。**已入库的歌也列出但整行置灰、标「已入库」、禁勾选/编辑/试听**(2026-07-26,`in_library` 标记;`search` 不再跳过已入库、只标记)。**扫码登录一次**(二维码内嵌显示,`login.get_qrcode`+轮询,凭据存 `config.QQ_CRED_PATH`,复用/过期重扫);**▶试听**=worker 里 `prepare(preview=True)` **只下原唱片段**到暂存 → 复用 `_preview` 子进程使用单独的试听输出和音量;**确认入库时才** `prepare()`:下 `SongFileType.FLAC` 无损原唱(明文)+ `lyric.get_lyric(qrc=True)` 逐字歌词,ffmpeg 转 PCM,**再用 Demucs 从原唱人声分离出伴奏**(2026-07-28 起弃用 QQ 的 `SpecialSongFileType.ACCOM`——它对 Live/特殊版常返回另一版原唱、仍带人声不可靠;未装 demucs 才降级两轨都用原唱占位),写四件套(**减 `.note`**,QQ音乐 无音高→无音准线)→ `library.import_candidate` 入库。**关键:有会员权限时非加密音质直接返回明文、无需 ekey/QMCv2 解密**(踩坑详见 DEV_LOG 第十八节)。下同的 PC/手机双端扫描说明:
  - **双端来源**:①PC 版 WeSing 缓存 `D:\WeSingCache\WeSingDL\Res`(`library.scan_pc()`);②**手机版全民K歌**(`mobile_import.py`:adb 读 `Android/data/.../files/{qrc,note,obbligato}`)。手机侧 **song↔tkm 靠 mtime 就近配对**(每条 tkm 归属 mtime 最近的 qrc 所属歌;只缓存了歌词没下伴奏的歌自动跳过,不误抢邻曲 tkm)。
  - **手机扫描"列表先出、转码后置"(2026-07-26 优化)**:原来 `scan_phone` 在扫描时就对每首新歌拉几MB tkm + `mobile_convert.py` 子进程解密转码(ffmpeg 解整首 + 写~100MB PCM),几秒一首,"只想看列表也要等半天"。现**列表阶段只拉小小的 qrc 解出歌名/歌手**(每首~0.1s,增量显示;实测手机上千缓存里 110 首候选 4.5s 出全);**音频解密转码推迟到真正入库/试听**(`convert_phone_song`,~2.2s/首,只做勾选的那几首;试听转过的入库直接复用暂存不重转)。新歌候选带 `needs_convert` + `phone`{serial,qname,oke,tkms} 文件引用供后置转换。
  - **扫描窗口**默认选择电脑缓存，点「重新扫描」才开始。切到手机来源时，后台枚举 ADB 设备，可从下拉列表切换设备或用「📶 扫码连接」配对。扫描期间显示进度，结果边读取边追加，每次最多绘制 12 行。每行可勾选、编辑歌名或歌手并试听，试听走托盘中选择的试听输出。底部可全选、全不选、重新扫描、确认入库或关闭。
  - **无线 ADB 扫码连接**:「📶 扫码连接」弹二维码(`WIFI:T:ADB;S:<name>;P:<code>;;`),手机『开发者选项→无线调试→用二维码配对设备』扫码;主机后台经 `adb mdns services` 发现配对服务 → `adb pair` → 找 `_adb-tls-connect` → `adb connect`,成功即刷新设备下拉并选中新机、自动重扫(`mobile_import.make_pair_payload/wait_and_pair`,依赖 `qrcode`)。
  - **入库**:`library.import_candidate(cand, 歌名, 原唱, swap)` 只入勾选项——源目录由候选决定(PC=Res;手机=暂存),用户编辑的歌名/歌手覆盖(置 `named=True` 防 `_remigrate` 覆盖),`swap` 对调 `_accompany/_kongsinger.pcm`;完成后 `_on_lib_change()` 推手机和滚动歌单。
  - `library.start()` 只在启动**同步载清单 + 后台跑一次 `_remigrate`**(旧脏标题清洗),不再周期轮询。
  - **歌名清洗 + 手动改名**:歌名取自 QRC 的 `[ti:]`,但 WeSing 对 KTV/用户上传版本常填脏(带 `-歌手-ktv` 后缀,甚至整段是内部数字ID如成都的 `2422569`)。干净歌名只在 `KSongsDataInfo.dat`,但那是 AES 级强加密(解不动,见 DEV_LOG)。故:①`_clean_title` 去后缀/版本括号救回带垃圾后缀的(`鼓楼-赵雷-ktv`→`鼓楼`);②`_is_junk_title` 判纯数字/空标题为救不回,标 `needs_name=True`,入库通知提示"点此改名";③启动 `_remigrate` 用新规则重刷旧条目(幂等,**跳过 `named` 手动命名的不覆盖**)。
  - **改名入口**:**每首入库通知都可点**——点气泡即弹该歌的两栏(歌名/歌手)编辑框(`_last_import_mid` 记当前通知对应的歌,不再串到上一首);或从主窗口「管理」打开**曲库管理窗**。保存走 `library.rename()`(更新 `library.json`+`meta.json`+内存清单,标 `named=True`,推手机)。
- **曲库管理**：在主窗口「管理」中打开。每行可加入滚动歌单、修改歌名、播放或删除；删除需二次确认。实时显示与手机和网页共用服务状态。
  - 列表按完整匹配结果设置滚动条，只绘制屏幕上可见的行及少量缓冲行。滚动时复用这些行，可直接拖动滚动条到任意位置。
  - 搜索按歌名或歌手匹配，停顿 200 ms 后更新。Live 筛选按歌名是否含 `live` 判定，忽略大小写。按歌单勾选状态排序时，组内仍按入库时间倒序，勾选或取消后下次刷新才重新排序。
  - 方向键可选歌，Tab 可切换行内操作。鼠标滚动后再操作键盘时，请先选中当前可见的歌曲。
  - **托盘刷新**：pystray-win32 缓存菜单句柄。`refresh_tray()` 合并待处理的刷新，通过 `WM_TRAY_REFRESH` 交给托盘线程。右键菜单展开时延后重建，关闭后再更新主窗口显隐文案。气泡点击通过同一消息循环转发给改名窗口。
  - **Windows 界面**：Studio One 显隐由独立工作线程顺序执行。主窗口和各工具窗共用常驻 Tk 线程，主窗口隐藏时暂停状态刷新。扫描结果和礼物列表分批创建控件。扫描窗默认电脑模式，切到手机模式时后台枚举 adb。礼物目录和图标在后台加载。
- 设备、曲库和缓存路径在托盘「设置」管理。手机端缓存结构与转换参数见 `config.py`。
- **投屏(scrcpy)已移除**:改为本机 K歌歌词窗口(绿幕抠图进直播伴侣),不再自动无线投屏。

### K歌 API(手机点歌/控制 · 阶段②-2,已接入)
pc-service 把播放器 IPC 接进 WebSocket,并加曲库列表/点歌队列(供手机 App)。

- **`GET /library`** → `{count, songs:[{mid,title,artist,plays,key}]}`(曲库列表,供点歌页;曲库变化时 WS 会推状态,手机重拉;`key`=每曲默认调,2026-10-11 加)。
- **手机直播模式曲库下发(2026-10-11,`phone_sync.py`,在 StaticFiles 挂载前注册)**:
  - **`GET /library/manifest`** → `{version, count, setlist_count, songs:[{mid,title,artist,key,plays,has_notes,setlist_pos,acc_size,acc_mtime,vocal_size,vocal_mtime,lyr_mtime}]}`
    (缺任一 PCM 的歌不列;手机据尺寸/mtime 增量同步)。**`setlist_pos`(2026-10-20)**=该曲在 PC 歌单(曲库管理页勾选,
    `STATE["setlist"]`)里的勾选次序,-1=未勾选;`register(app, get_setlist=lambda: STATE["setlist"])` 注入、phone_sync 不 import server。
    手机端**只读镜像**(落 meta.json),供同步页「导出歌单」按次序复制歌名到剪贴板;手机不会改 PC 歌单。
  - **`GET /song/{mid}/pcm/{acc|vocal}`** → 伴奏/原唱 **明文 PCM**(s16le 立体声 44100):`StreamingResponse` 包同步生成器**边读边解 XOR**
    (1 MiB 块、Python 大整数整块异或 ≥150 MB/s,密钥相位=绝对偏移%256,**密钥不出 PC**),支持 `Range: bytes=S-[E]`(206 + `Content-Range`,
    416 越界),`Accept-Ranges/Content-Length` 齐全。两条路由都是同步 `def`,FastAPI 跑线程池,不堵事件循环。
    手机 140 首 ≈ 17 GB 不压缩直传;**别边直播边同步**(与播放器同盘争 IO)。
- **`GET /song/{mid}/karaoke`** → `{mid, lines:[{start,end,chars:[{text,start,dur}]}], notes:[{start,dur,pitch}], chorus:[[s,e]...]}`
  (某首歌的**逐字歌词**(QRC 解析,绝对 ms)+ **音高线**(`.note`,pitch 归一化 0..1),供**演唱页卡拉OK渲染**;
  手机在正唱歌切换时拉一次。解析见 `karaoke_data.py`,复用 `tripledes`(不引 numpy),按 mid 缓存;支持 WeSing
  加密 QRC 与 QQ音乐 **明文 QRC XML**(2026-08-06 补,与播放器 `assets._qrc_decrypt` 保持镜像)。404=无此歌 QRC)。
  **`chorus`** = 副歌区间 `[[起ms,止ms],...]`,读自 `<曲库>/<mid>/meta.json` 的 `chorus` 键(**手动标注**,无则空;
  原供已移除的自动切镜状态机,现暂无消费方,保留字段)。
- **WebSocket 命令**(App→电脑,`server.py` 转成播放器 IPC / 队列操作):
  ```jsonc
  {"cmd":"kqueue_add","mid":"..."}   // 点歌入队；空闲时载入首歌并暂停，等主播开唱
  {"cmd":"kqueue_remove","idx":0}    // 删队列第 idx 首
  {"cmd":"kqueue_move","from":2,"to":0} // 重排(长按拖动/置顶)
  {"cmd":"kqueue_next"}              // 切下一首
  {"cmd":"kqueue_clear"}             // 清空队列
  {"cmd":"kplay"} {"cmd":"kpause"} {"cmd":"kplaypause"}
  {"cmd":"kkey","semi":2}            // 升降调(绝对半音)
  {"cmd":"kvocal","on":true}         // 原唱/伴奏
  {"cmd":"kvol","value":70}          // 伴奏音量 0-100(手机音量键百分比同步)
  {"cmd":"kseek","ms":90000}         // 定位
  {"cmd":"kshow"} {"cmd":"khide"} {"cmd":"player_toggle"}  // 歌词窗显隐
  ```
- **WS 状态推送**(电脑→App,`{"type":"state",...}` 里 K歌字段):`now`(正在唱 `{mid,title,artist}` 或 null)、
  `queue`(`[{mid,title,artist}]`)、`k_playing`/`k_pos`/`k_dur`(ms)/`k_key`/`k_vocal`/`k_vol`(0-100)/
  `k_title`/`k_artist`、`player_visible`、`lib_count`。**唱完切下一首开头暂停(不自动连播)**:`server.py` 的
  `_player_reader` 解析播放器 `STATE`,检测到当前歌播放结束(`pos≥dur-800` 且由播转停)→ `k_advance_paused()`
  只 `load` 队列下一首(归位到 0、暂停,等主播手动开唱);队列空则清空当前曲(`now=null`)。歌曲间歇 BGM
  由手机端"演唱↔BGM 联动"自动恢复(缓冲 2s,可在手机 BGM 悬浮面板关闭联动)。手动 `kqueue_next` 仍立即开唱。
  **空队列点第一首也不自动开唱(2026-07-15)**:`k_enqueue` 在 `_now_mid is None` 时只 `load`(载入开头暂停),
  不再 `k_play_next()`(load+play)——与"唱完切下首暂停"一致,首歌载入待唱期间 BGM 顶着,主播按播放键才开唱。
  配合播放器"未演唱态不显歌词/音准线"(见 karaoke-player),观众在开唱前只看到纯绿,不会提前露出待唱那首的词/音高。
- **WS 慢连接隔离**：每个连接独立发送状态。服务端把同一帧完整状态编码一次，指令处理提交快照后立即继续读取指令。
  首帧仍独立发送，发送拥堵的连接最多保留最近四帧待发状态；其他手机或网页照常接收更新。
  在 `pc-service` 目录运行 `python -m unittest discover -s tests` 可验证慢连接隔离、状态顺序、设置保存、MIDI 映射和 QQ 音乐会话隔离。在 `karaoke-player` 目录执行同一命令可验证音频输出、进度、PCM 解码和图标继承。
- **QQ 音乐控制与隔离**。SMTC 找不到 QQ 音乐时清空上一首的显示并忽略控制，避免切到其他播放器。
  `qq_audio.py` 只在活动播放设备上搜索音量会话。手动指定设备时按完整名称唯一匹配，自动模式优先使用活动会话。
  对腾讯共用的 `MediaSDK_Server.exe` 还要核查父进程链。恢复和切歌时只暂时静音匹配的 QQ 会话，保留原本已静音的状态。
  不调整 Windows 设备总音量或录音设备。播放、暂停与切歌共用一个音量工作线程，滑条设为 0 也会保留。
  渐变期间或暂停后，手机重连不会把渐弱产生的临时零音量记为用户设置。托盘退出时会限时等待切歌或恢复播放的临时静音解除。
  渐弱暂停后最多等 400 毫秒，仅当原会话已停止输出且音量仍为零时恢复它先前的音量。仍在播放、已失效或已被手动调高的会话会跳过。
- **跨重启持久缓存**:声卡场景 + 通道静音记录 + 演唱音量 + **Studio One 显隐** + **音准线显隐** + **歌词字体**
  + **顶端歌单(内容/显隐/位置)** + **礼物菜单(选中礼物+文字/显隐/位置)** + **K歌播放器窗口桌面位置** + **演唱者(主播名)**存 `pc-service/state_cache.json`
  (gitignore),变更即原子写盘,服务重启时恢复
  (静音记录只恢复不发 MIDI;`k_vol`/`pitch_visible`/`k_font`/`setlist*`/`player_x,player_y`/`performer` 在拉起
  播放器后下发一次(`vol`/`pitch`/`font`/`setlist`/`setlist_show`/`setlist_y`/`pos x y`/`performer`);`studio_visible`
  恢复时若上次是隐藏则重新 `hide()`,可见则不动免抢焦点)。播放器窗口位置随其 `STATE` 的 `win_x/win_y` 回读
  (纯 PC 侧信息,不推手机)。App 连接首帧以后端 `k_vol` 为准反向同步手机媒体音量。
- **演唱者(主播名)**:`STATE["performer"]`(默认"八门官上"),主窗口「管理」中的「设置演唱者」可改
  (`_open_performer_dialog`),保存即存盘 + `_player_send("performer <名>")` 下发。播放器开头标题卡"演唱:<名>"用。
- **顶端滚动歌单**:曲库管理页勾选框把歌加入 `STATE["setlist"]`(mid 列表),`set_setlist_member` 更新+存盘+
  `_push_setlist`(mid→歌名 JSON)推给播放器顶端滚动字幕;播放器 `O`(显隐)/`Ctrl+↑↓`(位置)经 STATE 回读
  写盘。仅曲库页勾选 + 播放器键盘,无手机 UI。
- **音准线显隐遥控**:WS `{"cmd":"pitch_toggle"}` → pc-service 翻转 `STATE["pitch_visible"]`、发 `pitch 0/1`
  给播放器、存盘、广播;手机遥控页"窗口开关"区在"K歌歌词"下加了"音准线 显示/隐藏"开关(pc-service 对音准线
  是权威源,不从播放器 STATE 回读,避免启动竞态)。
- **礼物菜单(2026-08-05)**:播放器绿幕**左侧竖排"礼物→权益"引导条**(抖音礼物图标 + 自定义文字,如
  🎈点歌 / 🍰插队),引导观众打赏。链路三段:①**目录抓取** `gifts.py` 抓抖音 `webcast/gift/list?aid=1128`
  (匿名可取,`data.gifts[]` 含 id/name/diamond_count/icon)→ 缓存 `gift_cache/gifts_catalog.json` + 按需下图标
  PNG 到 `gift_cache/icons/`,离线优先。②**配置窗**:主窗口「管理」中的「礼物配置」(单实例,`_gift_root`)——左目录搜索
  勾选(点「＋加入」)、右已选可**填自定义文字 + ↑↓排序 + ✕删**。保存后写入 `STATE["gifts"]` 和本地缓存，后台解析图标后经 `gifts <json>` 推送最新配置。
  ③**显隐/位置/样式**:WS `{"cmd":"gifts_toggle"}` 翻 `STATE["gifts_visible"]` 发
  `gifts_show 0/1`;播放器 `G` 键显隐、**鼠标单独拖动**礼物条(命中检测)、样式(尺寸/描边宽/间距/描边色)在
  下述「绿幕样式控制」窗调。显隐和位置由播放器回报，样式由服务保存。拉起播放器时恢复设置。
  手机遥控页"窗口开关"区加"礼物菜单 显示/隐藏"、Windows 主窗口「直播」提供礼物菜单开关。**绿幕:礼物图/
  文字各自描一圈边(剪影法,描边色不透明可选),不用底板**(彩色半透明 PNG/白字裸贴绿会留绿边,见 karaoke-player
  README「关键技术决策」;初版用不透明底板,08-06 改剪影描边去黑底)。
- **绿幕样式控制窗(2026-08-06)**:主窗口「管理」中的「绿幕样式」(单实例,`_style_root`,`_open_style_window`)——统一调
  **礼物菜单 / 歌单 / 歌词**三块的样式:礼物(尺寸/描边宽/间距/描边色)、**歌单**(字号/描边宽/描边色/**左右边距**)、
  **歌词**(字号/描边宽/描边色/**左右边距**)。滑块拖动时预览，松手或选色时保存。点「恢复默认」后需在确认框选「是」，
  才会一次恢复并保存这 12 项样式。出厂值来自 `karaoke-player/green_screen_style.py`，服务和独立播放器共用。恢复范围为这 12 项样式。
  **左右边距 = 离窗口两侧距离**(歌单/歌词都是水平居中组件,边距即居中带宽度)。**歌单竖直位置改
  播放器内鼠标拖动**(仅纵向、上不越顶下不压歌词,横向固定居中;命中检测,`setlist_y` 经 STATE 回读缓存);歌词固定底部。
- **伴奏音量走感知曲线**:手机媒体音量%→伴奏增益用**平方曲线**(增益=（%/100)²,见 karaoke-player
  `audio_engine._gain_for`),低档位真正变小(最小档由线性 -23dB 降到 -46dB)、控制更细。
