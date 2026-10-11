# 成都灯效对比原型

这是一个独立的本地实验，用同一首《成都》的普通版与 Live 版对比六套灯效。它复用 `karaoke-player` 的歌曲读取和音频播放能力，但**不接入、不修改 `live-remote` 正式服务**。网页即开即用，不需要 Node.js、打包器或前端构建。

## 能做什么

- 固定对比两首测试素材：
  - `000Xx4FN2qI3ql`：成都，含音准数据。
  - `002C9S4Q2Eqres`：成都[live][-1]，不含音准数据。
- 普通版只提供三套方案：音高极光、声动灯笼、成都叙事。
- Live 版只提供三套方案：舞台呼吸、现场脉冲、歌词双色。
- 播放、暂停、停止、拖动进度及最大亮度控制。
- 没有真灯也能完整查看 RGBCW 虚拟灯管和分析数据。
- 可选连接一台 SS LED BLE 灯具；断开、停止或关闭联动时恢复连接前原色。

## 安装

使用项目约定的 Python 3.13，不要使用 Windows PATH 中的 Microsoft Store 占位版：

```powershell
cd E:\bianchengwenjian\cursor\zhibo\experiments\karaoke-led-prototype
C:\Users\11651\AppData\Local\Programs\Python\Python313\python.exe -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

BLE 是可选能力。`bleak` 未安装或本机没有蓝牙时，后端会把 BLE 标记为不可用，音频分析和网页预览仍可正常使用。

## 环境变量

| 变量 | 默认值 | 用途 |
|---|---|---|
| `KARAOKE_LIBRARY` | `D:\KaraokeLibrary` | 曲库根目录，必须包含上述两个 MID 的歌曲目录 |
| `KARAOKE_LED_PORT` | `8770` | 直接运行 `server.py` 时的 HTTP/WebSocket 端口 |
| `SSLED_BLE_ADDRESS` | 空 | 可选的灯具 BLE 地址；不设置时可在网页扫描并选择 |

PowerShell 示例：

```powershell
$env:KARAOKE_LIBRARY = "D:\KaraokeLibrary"
$env:SSLED_BLE_ADDRESS = "你的灯具地址"  # 可省略
.\.venv\Scripts\python.exe server.py
```

也可以双击 `run.bat`：它优先使用本目录 `.venv`，否则使用仓库约定的 Python 路径，监听 `127.0.0.1:8770` 并自动打开浏览器：

```text
http://127.0.0.1:8770/
```

网页会连接 `ws://当前网页主机/ws`，断线后自动重连。若要在同一局域网的手机上操作，需要明确允许局域网访问并监听所有网卡：

```powershell
.\.venv\Scripts\python.exe -m uvicorn server:app --host 0.0.0.0 --port 8770
```

随后在手机打开 `http://电脑局域网IP:8770/`。只在可信局域网内这样运行；本原型没有登录鉴权。

## 六套方案

含音准的普通版：

- **音高极光**（`pitch-aurora`）：按本曲实际音域把平滑音高映射为琥珀—青—蓝紫，RMS 和 5 秒音符密度控制强弱。
- **音频灯笼**（`audio-lantern`）：不使用音准线，RMS/onset 推动暖白、琥珀、红橙起伏，作为两种数据路线的基准。
- **章节叙事**（`narrative`）：按全曲章节、重复唱段、长间奏和尾奏做缓慢转场。

无音准的 Live 版：

- **舞台呼吸**（`stage-breath`）：歌词句相位与 RMS 共同驱动暖白、琥珀的慢呼吸。
- **现场脉冲**（`live-pulse`）：经过局部峰值和 500ms 冷却的 onset 触发红橙、洋红脉冲。
- **歌词双色**（`lyric-duotone`）：演唱段在靛蓝、青之间过渡，间奏回到暖白、琥珀，重复唱段适度提亮。

后端会校验方案与歌曲类型，不允许把音准方案用于无音准歌曲，反之亦然。

## 音频与灯具安全

- 音频输出只按名称查找 Windows WASAPI 的 **`PLAYBACK 1/2`**。
- 找不到 `PLAYBACK 1/2` 时会拒绝加载歌曲，绝不回退到默认设备，更不会向 **`PLAYBACK 3/4`** 输出；后者是麦克风监听链路，误用可能回授炸麦。
- BLE 一次只维护一个灯具连接。切换灯具前先点“断开并恢复”。
- 首次连接会握手并读取灯具原 RGBCW（查询丢包时最多重试 3 次），再用该颜色预热连接约 3 秒；预热完成后状态才变为 `connected`。
- “灯效联动”只决定是否向真灯发送帧，不影响虚拟预览。
- 关闭灯效联动、点击“恢复原色”、点击“停止并恢复灯”或“断开并恢复”，都会尝试写回连接前读取的原色。
- 进程正常退出时也会尝试恢复原色；不要用强制杀进程代替网页中的停止/断开操作。

## 网页面板说明

服务端每 250ms 广播一次状态和分析帧。网页只对播放时间做本地平滑推进，RMS、低频、onset、音准/歌词等分析值始终显示服务端真实帧，不会自行补值。RGBCW 预览中，冷白按偏蓝白混合，暖白按偏黄白混合；通道能量同时影响灯管亮度和辉光。

加载歌曲需要解密伴奏并进行整曲 4Hz 离线分析，首次操作可能需要等待。加载期间按钮会锁定，避免重复提交。进度拖动会节流发送，并在松手时发送最终位置。

## 故障排查

### 网页一直显示“等待重连”

确认服务已运行、访问的端口正确，并直接刷新页面。浏览器开发者工具若提示 WebSocket 失败，检查 Windows 防火墙和启动命令监听地址；手机访问时不能使用手机自己的 `127.0.0.1`。

### 加载歌曲报“曲库中不存在”

检查 `KARAOKE_LIBRARY`，并确认以下目录都存在：

```text
%KARAOKE_LIBRARY%\000Xx4FN2qI3ql
%KARAOKE_LIBRARY%\002C9S4Q2Eqres
```

### 报“未找到 WASAPI 输出设备 PLAYBACK 1/2”

先打开 ROUTIST R2/声卡驱动，确认 Windows 能枚举名称含 `PLAYBACK 1/2` 的 WASAPI 输出端点，再重启原型。不要把设备索引或默认输出改成 `PLAYBACK 3/4`。

### BLE 不可用或扫描不到

确认已安装 `bleak`、Windows 蓝牙已开启且灯具未被其他应用占用。扫描只保留名称包含 `RGB`、`ST` 或 `SS LED` 的设备。部分 Windows BLE 地址只有扫描后才能正确使用，优先从网页设备列表连接。

### 连接停在“预热中”或出现 ACK/握手超时

让灯具靠近电脑，退出其他灯控 App，给灯管断电重开，先点“断开并恢复”，再重新扫描连接。预热会持续约 3 秒；期间不要重复点击连接。若原始 `ssled_ble.py inspect` 探针也收不到 `HANDSHAKE`，说明当前灯管只在广播但应用层未响应，需先用原 App 唤醒或重启灯管，不应绕过原色查询直接盲写。

### 灯色没有恢复

保持灯具通电和蓝牙连接，点击“恢复原色”后再断开。若连接已意外丢失，后端无法向离线灯具写回原色，需要先恢复连接；错误原因会显示在 BLE 详情中。

## 测试

纯单元测试不会打开真实声卡或访问 BLE：

```powershell
cd E:\bianchengwenjian\cursor\zhibo\experiments\karaoke-led-prototype
.\.venv\Scripts\python.exe -m pytest -q
```

前端不需要构建。若本机安装了 Node.js，可做 JavaScript 静态语法检查：

```powershell
node --check .\static\app.js
```

本目录只是灯效方案实验场。确认方案前不要把它挂入直播流程，也不要接到 `live-remote` 的正式 PC 服务。
