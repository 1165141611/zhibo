# zhibo —— 直播工具集

作者自用的一套直播(唱歌)辅助系统。核心场景:一个人直播唱歌,用全民K歌出伴奏/评分,用 Studio One +
声卡处理人声,人有时要离开电脑。围绕这个场景有两套独立又相关的系统:

```
┌─────────────────────────────────────────────────────────────┐
│  直播遥控系统                                                  │
│  [安卓 App: LiveRemote] --WiFi/WebSocket--> [PC服务: live-remote]      │
│   (电脑直播模式;另有手机直播模式:曲库同步到手机后本机放伴奏)       │
│                                                  ├─ MIDI → Studio One 声卡场景 │
│                                                  └─ SMTC(winrt)/pycaw → QQ音乐 BGM │
├─────────────────────────────────────────────────────────────┤
│  自制K歌播放器                                                 │
│  [karaoke-player] 从PC版WeSing扒歌词/音高/伴奏 → 自渲染 → 直播伴侣 │
└─────────────────────────────────────────────────────────────┘
```

## 子项目

| 目录 | 是什么 | 技术栈 | 文档 |
|---|---|---|---|
| [`live-remote/`](live-remote/) | PC 后台遥控服务(声卡场景 + BGM 控制) | Python / FastAPI + WebSocket | [README](live-remote/README.md) · [DEV_LOG](live-remote/DEV_LOG.md) |
| [`LiveRemote/`](LiveRemote/) | 安卓 App:电脑直播=全屏遥控/点歌/看词;手机直播=本机播伴奏(曲库从电脑同步,离线可用) | Kotlin / Compose | [README](LiveRemote/README.md) |
| [`karaoke-player/`](karaoke-player/) | 自制干净歌词/音高/伴奏播放器 | Python / PySide6 + sounddevice | [README](karaoke-player/README.md) |
| [`experiments/karaoke-led-prototype/`](experiments/karaoke-led-prototype/) | 两版《成都》的伴奏/音准/歌词灯效对比实验(不接正式服务) | Python / FastAPI + WebSocket + BLE | [README](experiments/karaoke-led-prototype/README.md) |

> 命名坑:`live-remote`(小写,PC 服务)和 `LiveRemote`(驼峰,安卓 App)是两个不同项目,别搞混。

## 两套系统的关系

- **直播遥控系统**:让你直播时能离开电脑,用手机切声卡场景、控背景音乐。PC 端已完成;安卓 App 已到原生
  三页签(演唱/队列/遥控),持续打磨。**2026-10-11 加手机直播模式**:手机声卡直播时 App 本机放伴奏(整库明文 PCM 同步到手机,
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
