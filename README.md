# zhibo —— 直播工具集

作者自用的一套直播(唱歌)辅助系统。核心场景:一个人直播唱歌,用全民K歌出伴奏/评分,用 Studio One +
声卡处理人声,人有时要离开电脑。围绕这个场景有两套独立又相关的系统:

```
┌─────────────────────────────────────────────────────────────┐
│  直播遥控系统                                                  │
│  [安卓 App: LiveRemote] --WiFi/WebSocket--> [PC服务: live-remote]      │
│   (电脑直播模式;另有手机直播模式:曲库同步到手机后本机放伴奏)       │
│                                                  ├─ MIDI / VST3 ↔ Studio One 声卡场景 │
│                                                  └─ SMTC(winrt)/pycaw → QQ音乐 BGM │
├─────────────────────────────────────────────────────────────┤
│  自制K歌播放器                                                 │
│  [karaoke-player] 从PC版WeSing扒歌词/音高/伴奏 → 自渲染 → 直播伴侣 │
└─────────────────────────────────────────────────────────────┘
```

## 子项目

| 目录 | 是什么 | 技术栈 | 文档 |
|---|---|---|---|
| [`live-remote/`](live-remote/) | Windows 控制台、曲库管理、网页遥控、直播后台服务和可选的 Studio One 插件 | Python / Tk / FastAPI + WebSocket / C++ | [README](live-remote/README.md) · [VST3 桥接](live-remote/studio-bridge/README.md) · [DEV_LOG](live-remote/DEV_LOG.md) |
| [`LiveRemote/`](LiveRemote/) | 安卓 App:电脑直播=全屏遥控/点歌/看词;手机直播=本机播伴奏(曲库从电脑同步,离线可用) | Kotlin / Compose | [README](LiveRemote/README.md) |
| [`karaoke-player/`](karaoke-player/) | 自制干净歌词/音高/伴奏播放器 | Python / PySide6 + sounddevice | [README](karaoke-player/README.md) |

> 命名坑:`live-remote`(小写,PC 服务)和 `LiveRemote`(驼峰,安卓 App)是两个不同项目,别搞混。

## 两套系统的关系

- **直播遥控系统**支持电脑和手机切换声卡场景、控制直播窗口。Windows 控制台可收成贴边悬浮球，托盘右键可显隐控制台、打开设置或退出。在「设置」中可选择伴奏和试听输出、QQ 音乐音量控制设备，并配置换机后的曲库路径。
  Studio One 默认沿用 MIDI 端口与轨道映射。要直接同步混音台静音状态，可在聊天、湿唱、干唱、喇叭四条通道分别加载对应插件，再到「设置 → Studio One」选择「VST3 插件」并保存。该模式无需 loopMIDI。
  控制台「管理」可直接打开曲库、扫描导入、绿幕样式、礼物配置、演唱者和设置。桌面工具和独立试听窗统一采用深色界面，常用快捷键见 [电脑端操作说明](live-remote/README.md#5-使用-windows-主窗口)。
  安卓 App 提供演唱、队列和遥控三个页签。手机直播模式在手机本机播放伴奏(整库明文 PCM 同步到手机,
  pc-service 边读边解密下发),歌词/音准线给主播自己看,QQ音乐 联动走音频焦点;电脑直播模式原样保留。
- **自制K歌播放器**:解决直播间歌词显示问题(原来投屏抠图效果差)。**已整合进 live-remote 中枢、多曲可用**:
  曲库管理(勾选加歌单/编辑/搜索)、KTV 双行歌词 + 压扁音准线(由白染蓝)、竖屏 3:4 绿幕窗、字体循环、
  顶端滚动歌单、音准线显隐,状态跨重启缓存。

各子项目详情、运行方式、技术决策见各自 README。跨项目的环境与协作规则见 [`CLAUDE.md`](CLAUDE.md)。

## 整合目标方案

K歌播放器接管伴奏+歌词后,手机将变成全屏遥控+点歌台、pc-service 当唯一中枢的**整合系统**,总体设计与
分阶段路线图见 [`KARAOKE_SYSTEM.md`](KARAOKE_SYSTEM.md)(**动手做 K歌 相关的大功能前先读它**)。

## ☕ 请作者喝杯奶茶

这套系统是我一个人一行行踩坑磨出来的——从扒歌词解密、音准线渲染,到声卡路由、手机遥控,全是深夜直播
之余的心血。如果它帮到了你,或者你单纯觉得这个项目有意思,欢迎微信扫码赞赏一下,金额随意,一块钱也是爱 ❤️

你的支持是我继续更新、修 bug、写文档的最大动力!

<p align="center">
  <img src="docs/donate-qrcode.png" alt="微信赞赏码" width="300">
</p>

> 当然,点个 ⭐ Star 同样让我开心一整天!
