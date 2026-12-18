// 基于 Hh-huan/dy-bot 的 extension/content/inject.js 改写，许可证见 vendor/LICENSE。
/**
 * MAIN world 注入脚本：在页面创建 WebSocket 之前替换构造函数，
 * 旁路监听抖音直播的弹幕推送（webcast/im/push/v2），仅在当前指定直播间解码。
 *
 * 注意：只读监听，不修改、不阻塞页面原有消息；页面自身的心跳 / 签名逻辑保持不变。
 */
(() => {
  const MARK = '__dyLiveCompanionHooked__';
  if (window[MARK]) return;
  Object.defineProperty(window, MARK, { value: true, configurable: false });

  const NativeWebSocket = window.WebSocket;
  if (typeof NativeWebSocket !== 'function') return;

  const isDanmakuSocket = (url) => /^wss:\/\/[\w.-]+\.douyin\.com\/webcast\/im\/push\//i.test(url);

  // 只交付图片 CDN 的 HTTPS 链接。这里不发起请求，宿主下载前仍需再次核验。
  function publicImage(value) {
    if (typeof value !== 'string' || value.length > 2048 || !value.startsWith('https://')
        || /[^\x21-\x7e]|[\\#]/.test(value)) return '';
    try {
      const url = new URL(value);
      if (url.username || url.password || url.port || url.pathname === '/') return '';
      return /(^|\.)(douyinpic|douyincdn|byteimg|pstatp|douyinstatic|byted-static)\.com$/i.test(url.hostname)
        ? url.href : '';
    } catch { return ''; }
  }

  function displayUser(user) {
    const result = {id: user?.id || '', nickname: user?.nickname || ''};
    if (!user) return result;
    const badges = [...new Set(user.badges.map(publicImage).filter(Boolean))].slice(0, 6);
    // 直播页先排等级和粉丝团，再显示管理员等其他标识。
    const order = url => /grade/i.test(url) ? 0 : /fans[-_]?club/i.test(url) ? 1 : 2;
    if (badges.length) result.badges = badges.sort((a, b) => order(a) - order(b));
    if (user.payLevel > 0) result.payLevel = user.payLevel;
    const payIcon = publicImage(user.payIcon);
    if (payIcon) result.payIcon = payIcon;
    if (user.fansClub) {
      const {name, level, status} = user.fansClub;
      result.fansClub = {name: name.slice(0, 64), level, status};
      const icon = publicImage(user.fansClub.icon);
      if (icon) result.fansClub.icon = icon;
    }
    return result;
  }

  // 普通评论可能只下发 [表情名]。只取互动区标明表情名的图片。
  // DOM 只用作表情图来源，正文、身份、顺序一律以推送为准。
  const stickers = new Map();
  const tokenPattern = /\[[^\[\]\r\n]{1,40}\]/g;
  const selector = '.webcast-chatroom___item [class*="webcast-chatroom___content"] img[alt]';
  const waiting = new Map();
  const known = new Set();
  let observer;
  let expiry;

  // 宿主已把直播页的目录交给看板。命中的普通表情无需等网页排版，也不再扫描聊天区。
  window.chrome?.webview?.addEventListener?.('message', ({data}) => {
    if (!inRoom() || !Array.isArray(data?.knownStickers)) return;
    for (const key of data.knownStickers.slice(0, 480)) {
      if (typeof key !== 'string' || key.length > 42 || known.size >= 480) continue;
      known.add(key);
      waiting.delete(key);
    }
    if (observer) updateStickers();
  });
  function capture(img) {
    if (!img.matches?.(selector)) return;
    const name = img.alt?.trim();
    if (!name || name.length > 42) return;
    const url = publicImage(img.currentSrc) || publicImage(img.src);
    if (!url) return;
    const key = name.startsWith('[') ? name : '[' + name + ']';
    stickers.set(key, url);
    if (stickers.size > 256) stickers.delete(stickers.keys().next().value);
  }

  function updateStickers() {
    const found = [];
    const now = Date.now();
    for (const [text, deadline] of waiting) {
      const image = stickers.get(text);
      if (image) found.push({text, image});
      if (image || now >= deadline || !inRoom()) waiting.delete(text);
    }
    // 补图是单独的展示更新，没有发言人和消息 ID，不产生新评论或新礼物。
    while (found.length) notify({event:{type:'emotes', emotes:found.splice(0, 10)}});
    if (!waiting.size && observer) {
      observer.disconnect();
      observer = null;
      clearInterval(expiry);
    }
  }

  function fillEmotes(event, icons) {
    const tokens = [...new Set(event.content.match(tokenPattern) || [])].filter(t => !known.has(t)).slice(0, 16);
    if (typeof document === 'undefined' || !tokens.length) return;
    const complete = () => {
      for (const t of tokens) {
        if (icons.size < 16 && !icons.has(t) && stickers.has(t)) icons.set(t, stickers.get(t));
      }
      return icons.size >= 16 || tokens.every(t => icons.has(t));
    };
    if (complete()) return;
    // 等待期间观察器已持续收集新增表情，刷同一批未知表情时不必逐条重扫整个页面。
    if (!observer) {
      for (const img of document.querySelectorAll(selector)) capture(img);
      if (complete() || typeof MutationObserver === 'undefined') return;
    }
    for (const text of tokens) {
      if (!icons.has(text) && !waiting.has(text) && waiting.size < 128)
        waiting.set(text, Date.now() + 30000);
    }
    // 首次进房时网页排版可能较晚。只在有表情待补时共用一个观察器，正文立即交付。
    if (!observer) {
      observer = new MutationObserver(records => {
        for (const record of records) {
          if (record.type === 'attributes') capture(record.target);
          for (const el of record.addedNodes) {
            if (el.nodeType !== 1) continue;
            capture(el);
            if (el.childElementCount)
              for (const img of el.querySelectorAll('img[alt]')) capture(img);
          }
        }
        updateStickers();
      });
      observer.observe(document, {subtree:true, childList:true, attributes:true, attributeFilter:['alt','src']});
      expiry = setInterval(updateStickers, 2000);
    }
  }

  function prepare(event, icons) {
    try {
      if (event.content.includes('[')) fillEmotes(event, icons);
      if (icons.size) {
        event.emotes = Array.from(icons, ([text, image]) => ({text, image}));
        if (JSON.stringify(event).length > 32000) delete event.emotes;
      }
    } catch { /* 网页改版时保留原文 */ }
  }

  // 仅本窗口顶层指定房间。原始二进制、连接地址和其他消息不交给宿主。
  let chain = Promise.resolve();
  let notified = false;
  let activeSocket = null;
  let lastOnline, onlineObserver, onlineTimer, onlineHeader;
  function reportOnline(count) {
    if (!notified || !inRoom() || !Number.isSafeInteger(count) || count < 0 ||
        count > 2147483647 || lastOnline === count) return;
    lastOnline = count;
    notify({event:{type:'online', count}});
  }

  // 人数推送可能很迟才到。先读取官网“在线观众 · 数字”这一小段，再只观察标题变化。
  // 只交付人数，排除累计观看、榜单分值及观众资料，不读取评论正文。
  function readOnline() {
    if (!onlineHeader?.isConnected) return;
    let node = onlineHeader, label = '';
    for (let i = 0; node && i < 4; i++, node = node.nextElementSibling) {
      label += node.textContent.trim();
      const hit = label.match(/^在线观众[·•]([0-9]{1,10}|[0-9]{1,3}(?:,[0-9]{3}){1,3})人?$/);
      if (hit) {
        reportOnline(Number(hit[1].replace(/,/g, '')));
        break;
      }
    }
  }

  function watchOnline() {
    if (!includeActivity || !notified || !inRoom() || typeof document === 'undefined' ||
        !document.evaluate || typeof MutationObserver === 'undefined') return;
    if (!onlineHeader?.isConnected) {
      onlineObserver?.disconnect();
      onlineHeader = document.evaluate('//div[normalize-space(text())="在线观众"]',
        document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
      if (onlineHeader?.parentElement) {
        onlineObserver = new MutationObserver(readOnline);
        onlineObserver.observe(onlineHeader.parentElement, {childList:true, characterData:true, subtree:true});
        readOnline();
      }
    }
    // 标题暂未创建时再查找，已绑定则仅低频检查它是否被整块替换。
    onlineTimer = setTimeout(watchOnline, onlineHeader ? 15000 : 2500);
  }

  function stopOnline() {
    if (onlineTimer != null) clearTimeout(onlineTimer);
    onlineObserver?.disconnect();
    onlineTimer = onlineObserver = onlineHeader = lastOnline = undefined;
  }

  function handleData(socket, data) {
    if (!inRoom() || !data) return;
    chain = chain.then(async () => {
      if (!inRoom()) return;
      let bytes;
      if (data instanceof ArrayBuffer) bytes = new Uint8Array(data);
      else if (ArrayBuffer.isView(data)) bytes = new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
      else if (typeof Blob === 'function' && data instanceof Blob) bytes = new Uint8Array(await data.arrayBuffer());
      else return;
      const { events } = await decodeFrame(bytes);
      if (!inRoom()) return;
      activeSocket = socket;
      if (!notified) {
        notified = true;
        notify({status:'connected'});
        try { watchOnline(); } catch { /* 标题改版时仍可用人数推送 */ }
      }
      for (const e of events) {
        if (includeActivity && e.type === 'stats') {
          if (e.method === 'WebcastRoomUserSeqMessage') reportOnline(e.stats.online);
          else if (e.method === 'WebcastRoomStatsMessage' && /在线/.test(e.stats.text))
            readOnline();
          continue;
        }
        const activity = includeActivity && (e.type === 'like' || e.type === 'follow');
        if (!inRoom() || (!activity && e.type !== 'gift' && e.type !== 'chat')) continue;
        // 全场总赞数更新没有发起人，不能冒充单个观众的点赞。
        if (activity && !e.user?.nickname && (!e.user?.id || e.user.id === '0')) continue;
        const event = {type:e.type, id:e.id, ts:e.ts, user:displayUser(e.user)};
        if (e.type === 'chat') {
          if (e.user?.isAdmin) event.user.isAdmin = true;
          event.content = e.content;
          const icons = new Map();
          for (const item of e.emotes || []) {
            const image = publicImage(item.image);
            if (image && item.text.length <= 80) icons.set(item.text, image);
            if (icons.size === 16) break;
          }
          prepare(event, icons);
        } else if (e.type === 'gift') {
          event.gift = {id:e.gift.id, name:e.gift.name, count:e.gift.count, completed:e.gift.completed};
          if (e.gift.groupId && e.gift.groupId !== '0') event.gift.groupId = e.gift.groupId;
          if (Number.isSafeInteger(e.gift.diamondCount) && e.gift.diamondCount >= 0)
            event.gift.diamondCount = e.gift.diamondCount;
          const image = publicImage(e.gift.image);
          if (image) event.gift.image = image;
        } else if (e.type === 'like') {
          event.like = {count:e.like.count};
        }
        notify({event});
      }
    }).catch(() => notify({status:'decode_error'}));
  }

  function WrappedWebSocket(url, protocols) {
    const socket = protocols === undefined ? new NativeWebSocket(url) : new NativeWebSocket(url, protocols);
    if (isDanmakuSocket(String(url))) {
      try {
        socket.addEventListener('message', (event) => handleData(socket, event.data));
        socket.addEventListener('close', () => {
          // 断开也排队，先收完最后一条异步解压的礼物，再更新连接状态。
          chain = chain.then(() => {
            if (activeSocket !== socket) return;
            activeSocket = null;
            notified = false;
            stopOnline();
            notify({status:'disconnected'});
          });
        });
      } catch {
        /* ignore */
      }
    }
    return socket;
  }

  WrappedWebSocket.prototype = NativeWebSocket.prototype;
  for (const key of ['CONNECTING', 'OPEN', 'CLOSING', 'CLOSED']) {
    try {
      Object.defineProperty(WrappedWebSocket, key, { value: NativeWebSocket[key] });
    } catch {
      /* ignore */
    }
  }
  try {
    Object.setPrototypeOf(WrappedWebSocket, NativeWebSocket);
  } catch {
    /* ignore */
  }

  window.WebSocket = WrappedWebSocket;
})();
