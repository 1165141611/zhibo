# zhibo · Agent 导航

项目协作规则、设备约束及验证习惯统一写在 [CLAUDE.md](CLAUDE.md)。先读该文件和[项目首页](README.md)，再按改动范围查看对应文档。历史排障记录见 [DEV_LOG](live-remote/DEV_LOG.md)，当前行为以代码和各端使用说明为准。

**代用户启动或重启正式电脑端时，必须通过当前桌面的资源管理器独立启动。** 在仓库根目录执行 `python -X utf8 live-remote/pc-service/launch_desktop.py`，按[电脑端启停规则](CLAUDE.md#电脑端启停)核对进程归属。不要从 Codex、终端或后台任务直接拉起常驻的 `server.py`。

| 要改的功能 | 从这里开始 |
|---|---|
| Windows 场控、直播伴侣预览、评论与收礼 | [使用流程](live-remote/README.md#单屏看播windows可独立运行) · [事件、会话、缓存与离线测试](live-remote/pc-service/dy_view/README.md) |
| Windows 控制台、网页遥控、Studio One | [电脑服务](live-remote/README.md) · [VST3 桥接](live-remote/studio-bridge/README.md) |
| 绿幕歌词、歌单、给观众看的礼物菜单 | [播放器与 IPC](karaoke-player/README.md) · [系统架构](KARAOKE_SYSTEM.md) |
| 安卓电脑直播或手机直播模式 | [安卓说明](LiveRemote/README.md) · [界面规范](LiveRemote/UI_SPEC.md) |
| 直播异常 | [按现象排查](.claude/skills/troubleshoot-live/SKILL.md) |

场控从 `live-remote/pc-service/mate_stage.py` 的 `StageControl` 追踪。评论原文、收礼明细和在线人数留在电脑，不进入手机遥控的 `/ws`。安卓「待唱」通过版本通知按需拉取[待唱摘要](live-remote/pc-service/dy_view/README.md#待唱顺序与手机同步)。用合成消息验证解析、合并、计数和绘图，避免在直播中为测试重启服务、切换音轨或要求观众送礼。
