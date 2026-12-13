# 独立看播窗口

[单屏看播使用说明](../../README.md#单屏看播windows可独立运行)中列出了启动方法。只在自己的直播间或明确获准的房间使用。

- 上游为 [Hh-huan/dy-bot，版本 c1114d9](https://github.com/Hh-huan/dy-bot/tree/c1114d9cb671b10a7e5c39a07d6d6e674f33624f)。`vendor/douyin.js` 和 `vendor/protobuf.js` 来自该版本的 `extension/app/core/`，保留 [MIT 许可](vendor/LICENSE)。
- `receive.js` 改编自上游的 `extension/content/inject.js`，在当前窗口指定房间内处理网页已有的直播推送。只向本机宿主提交评论、礼物、点赞和关注所需字段，不转发完整消息帧、连接地址或登录信息。不加载回复模块，不使用上游 webhook。
- 控制台和独立看板把观众点赞与新关注显示在左栏。连续点赞只合并相邻、同一匿名观众标识且间隔不超过 3 秒的消息。忽略进房、分享、全场点赞汇总和用户资料中的已有关注关系。命令行输出仍只含评论和礼物。
- `vendor/douyin.js` 补充了等级、徽章、粉丝团及富文本图片解码。消息身份及原文均以推送为准。开启看板功能后，宿主读取直播页本身加载的公开表情目录。`mate_palette.py` 在交付评论前匹配方括号表情名，优先保留推送自带的图片。目录外的表情仍由 `receive.js` 在 30 秒内从网页互动区补图。补图不增加计数，目录和补图通知均不进入命令行输出。
- `mate_art.py` 用三个后台线程预取允许的 CDN 图片，当前消息优先，不使用浏览器凭据、不跟随重定向。看板按实际字号分批准备图片，常规刷新只重画受影响的行。收起看板仍保留本场内存缓存。动态图按首帧显示。同一图片地址加载失败后，30 秒内不重复请求。命令行 JSON 省略图片地址和临时签名。
- 图片缓存位于 `%LOCALAPPDATA%\LiveRemote\StageArt\v1`，只保存公开图标缩略图和表情名到图片键的索引。缩略图最多 512 张，每张最多 64 KiB。缓存不保存原始链接、登录凭据、观众资料或评论内容。关闭看播窗口后可以删除该目录，下次使用会自动重建。
- `RoomWindow.cs` 负责静音的 WebView2 窗口。默认 `--self` 模式从抖音个人主页进入，使用 `%LOCALAPPDATA%\LiveRemote\DouyinWebView` 常规配置保留登录，关闭密码自动保存。显式指定数字房间号的调试模式仍使用独立的 InPrivate 会话。均不复用系统浏览器配置。程序不主动存储原始事件，命令行显示的昵称和文本仍属于观众数据，请妥善保护。
- 个人主页点击直播头像后可能打开站内浮层。宿主仅从 `https://www.douyin.com/user/self` 的 `live_web_rid` 提取单一数字房间号，转到标准直播页。只有 `https://live.douyin.com/数字` 的顶层页面可传递事件。离开房间时清空记录，切换房间后更换临时匿名密钥。场控页通过本地管道和内存队列管理网页，不经遥控服务网络接口转发。
- 默认开启「仅收互动」。`quiet.js` 仅在直播间顶层页限制播放器生成视频轨道，并在媒体播放时暂停视频。宿主对拉流主机和媒体路径匹配的 HTTP GET、HEAD 返回空响应，保留互动 WebSocket。切换模式会重载同一房间，保留本次已收到的记录，重连期间可能漏收消息。页面资源和互动推送仍有流量，平台变更播放方式时可能需要调整过滤规则。
- 场控页和网页顶部按钮同步看板状态。开启「仅收互动」时，隐藏网页播放器动画，保留评论区渲染。最小化网页可能让抖音暂停插入表情图。点「关闭看板」或按 Esc 后继续接收互动，点「显示网页」恢复看播窗口。独立运行的看板按 Esc 会同时退出看播窗口。
- `build.py` 从 [Microsoft.Web.WebView2 1.0.4370.26](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4370.26) 提取三个运行库，使用固定 SHA256 校验 SDK 包并本地编译，将 `quiet.js` 嵌入窗口程序。更新窗口代码时请先关闭旧的独立窗口。
- 同场按网页 `event.user.id` 关联收礼、点歌。长 ID 以字符串处理。按观众、礼物和连击组号分别记录最高累计量，只统计新增部分，最近 4096 组内的重复结束帧不会再次计数。没有组号时通过结束标记、计数回退或超过 5 秒的间隔判断新组。旧格式缺少结束标记时直接使用事件数量，连续多组或乱序可能导致偏差。
- 礼物字段按两份公开的社区协议定义交叉核对，见 [wwengg/douyin 的 GiftMessage](https://github.com/wwengg/douyin/blob/master/proto/message.proto) 和 [chenggx/douyin-parse-danmu 的 GiftMessage](https://github.com/chenggx/douyin-parse-danmu/blob/main/dy.proto)。第 4 个字段为组数量，第 11 个字段为组号。平台协议更新后需要复查。

在 `pc-service` 目录测试，无需登录或访问直播间。

```powershell
python -X utf8 -m unittest discover -s tests -p "test_mate_*.py"
node --test tests/test_dy_view.cjs
```
