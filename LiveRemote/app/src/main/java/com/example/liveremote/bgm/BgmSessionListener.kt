package com.example.liveremote.bgm

import android.service.notification.NotificationListenerService

/**
 * 空实现的通知监听服务:Android 只允许"已授通知使用权"的监听器组件读取其它 App 的媒体会话
 * (`MediaSessionManager.getActiveSessions`)。本服务不处理任何通知,仅作为权限锚点,
 * 供 [BgmMediaControl] 定位本机 QQ音乐 的会话并发播放/暂停/切歌。
 * 授权:系统设置 → 通知使用权 → LiveRemote;调试机可 `adb shell cmd notification allow_listener <组件>`。
 */
class BgmSessionListener : NotificationListenerService()
