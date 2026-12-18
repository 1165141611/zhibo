const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { gzipSync } = require('node:zlib');
const { execFileSync } = require('node:child_process');
const { runInNewContext } = require('node:vm');
const { setImmediate: nextTurn } = require('node:timers/promises');

// 在内存中解析两个 ES 模块的相对引用，不修改原始源码或项目的模块类型。
const source = file => readFileSync(join(__dirname, '../dy_view/vendor', file), 'utf8');
const moduleUrl = js => 'data:text/javascript;base64,' + Buffer.from(js).toString('base64');
const decoder = import(moduleUrl(source('douyin.js').replace('./protobuf.js', moduleUrl(source('protobuf.js')))));

function quietPage(origin, pathname, main = true) {
  const window = { MediaStreamTrackGenerator: class {}, WebSocket: class {} };
  window.top = main ? window : {};
  const listeners = {};
  class HTMLVideoElement {
    paused = false;
    autoplay = true;
    pauses = 0;
    pause() { this.paused = true; this.pauses++; }
  }
  const document = { addEventListener(type, handler, capture) {
    if (type === 'DOMContentLoaded') return;
    assert.equal(capture, true);
    listeners[type] = handler;
  } };
  const socket = window.WebSocket;
  runInNewContext(readFileSync(join(__dirname, '../dy_view/quiet.js'), 'utf8'), {
    window, location: { origin, pathname }, document, HTMLVideoElement,
  });
  assert.equal(window.WebSocket, socket);
  return { window, listeners, video: new HTMLVideoElement() };
}

test('仅收互动在个人主页、登录页、非直播路径和子框架不生效', () => {
  for (const [origin, path, main] of [
    ['https://www.douyin.com', '/user/self'], ['https://www.douyin.com', '/123'],
    ['https://live.douyin.com', '/login'], ['https://live.douyin.com', '/123/other'],
    ['https://live.douyin.com', '/123', false],
  ]) {
    const { window, listeners } = quietPage(origin, path, main);
    assert.ok(window.MediaStreamTrackGenerator);
    assert.deepEqual(listeners, {});
  }
});

test('仅收互动限制自解码播放，暂停网页视频，不影响推送和其它元素', () => {
  const { window, listeners, video } = quietPage('https://live.douyin.com', '/123/');
  assert.equal(window.MediaStreamTrackGenerator, undefined);
  for (const name of ['loadedmetadata', 'play', 'playing']) {
    listeners[name]({ target: {} });
    listeners[name]({ target: video });
  }
  assert.equal(video.autoplay, false);
  assert.equal(video.preload, 'none');
  assert.equal(video.pauses, 1);
  video.paused = false;
  listeners.play({ target: video });
  assert.equal(video.pauses, 2);
});

// 只构造测试所需的整数、文本和嵌套消息，所有内容均为合成数据。
function varint(value) {
  const bytes = [];
  let n = BigInt(value);
  while (n >= 128n) {
    bytes.push(Number(n & 127n) | 128);
    n >>= 7n;
  }
  return [...bytes, Number(n)];
}

const integer = (field, value) => [...varint(field * 8), ...varint(value)];
function bytes(field, value) {
  const data = Buffer.from(value);
  return [...varint(field * 8 + 2), ...varint(data.length), ...data];
}

const user = id => [...integer(1, id), ...bytes(3, '同名听众')];
const message = (method, body) => bytes(1, [...bytes(1, method), ...bytes(2, body)]);
const chat = (id, text) => message('WebcastChatMessage', [...bytes(2, user(id)), ...bytes(3, text)]);
const gift = id => message('WebcastGiftMessage', [
  ...integer(5, 3), ...bytes(7, user(id)), ...integer(9, 1), ...bytes(12, bytes(16, '测试花束')),
]);

for (const gzip of [false, true]) {
  test((gzip ? 'gzip' : '未压缩') + '帧保留中文、表情和同名观众的不同 64 位标识', async () => {
    const { decodeFrame } = await decoder;
    const a = 2n ** 60n + 1n;
    const b = a + 1n;
    assert.equal(Number(a), Number(b)); // 若误用 Number，这两个观众会被合并。
    const text = '想听《测试曲》🎤';
    const payload = Buffer.from([...gift(a), ...chat(a, text), ...chat(b, '我也想听')]);
    const frame = Uint8Array.from(bytes(8, gzip ? gzipSync(payload) : payload));
    const { events, unknown } = await decodeFrame(frame);
    assert.deepEqual(unknown, []);
    assert.deepEqual(events.map(e => e.type), ['gift', 'chat', 'chat']);
    assert.deepEqual(events.map(e => e.user.nickname), Array(3).fill('同名听众'));
    assert.deepEqual(events.map(e => e.user.id), [String(a), String(a), String(b)]);
    assert.equal(events[0].gift.name, '测试花束');
    assert.equal(events[0].gift.count, 3);
    assert.equal(events[0].gift.completed, true);
    assert.equal(events[1].content, text);
  });
}

// 只调用 Python 的拼装函数。虚拟页面没有网络 API，套接字只记录测试端的操作。
const makeBundle = room => execFileSync(process.env.PYTHON || 'python', [
  '-B', '-X', 'utf8', '-c', 'import sys; from mate_dy_view import bundle; print(bundle(sys.argv[1]))', room,
], { cwd: join(__dirname, '..'), encoding: 'utf8', windowsHide: true });
const bundle = makeBundle('123456');

function page(pathname, origin = 'https://live.douyin.com', topLevel = true, script = bundle, document,
              MutationObserver) {
  const messages = [], sent = [], sockets = [];
  const location = { origin, pathname };
  class FakeSocket extends EventTarget {
    constructor(url) { super(); sockets.push(url); }
    send(data) { sent.push(data); }
    receive(data) { this.dispatchEvent(new MessageEvent('message', { data })); }
  }
  const window = { WebSocket: FakeSocket, location, chrome: { webview: {
    postMessage: value => messages.push(value),
    addEventListener(type, fn) { if (type === 'message') this.hostMessage = fn; },
  } } };
  window.top = topLevel ? window : {};
  runInNewContext(script, { window, location, document, MutationObserver, setInterval, clearInterval,
                           setTimeout, clearTimeout, XPathResult: {FIRST_ORDERED_NODE_TYPE: 9},
                            URL, TextDecoder, Blob, ArrayBuffer, Uint8Array,
                            Response, DecompressionStream });
  return { window, messages, sent, sockets, FakeSocket };
}

const cdn = 'https://p11-webcast.douyinpic.com/test/';
const icon = path => bytes(1, cdn + path);
const emote = data => bytes(4, bytes(8, bytes(1, data)));

test('正文中的网页表情按名称补图，忽略昵称徽章及不存在的图片', async () => {
  const document = {querySelectorAll: () => [
    {matches:()=>true, alt:'捂脸', src:cdn+'face.png'}, {matches:()=>true, alt:'[比心]', src:cdn+'love.png'},
    {matches:()=>false, alt:'[捂脸]', src:cdn+'grade.png'},
  ]};
  const { window, messages } = page('/123456', undefined, true, bundle, document);
  const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
  socket.receive(Uint8Array.from(bytes(8, chat(123n, '点歌[捂脸][比心]🎵'))));
  await nextTurn();
  const event = messages.find(m => m.event).event;
  assert.equal(event.content, '点歌[捂脸][比心]🎵');
  assert.deepEqual(Array.from(event.emotes, item => item.image), [cdn+'face.png', cdn+'love.png']);
});

test('表情目录命中立即传递评论，不扫描网页或等待补图', async () => {
  let scans = 0;
  const document = {querySelectorAll: () => { scans++; return []; }};
  const { window, messages } = page('/123456', undefined, true, bundle, document);
  window.chrome.webview.hostMessage({data:{knownStickers:['[比心]', '[捂脸]']}});
  const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
  socket.receive(Uint8Array.from(bytes(8, chat(123n, '[捂脸][比心]🦔'))));
  await nextTurn();
  assert.equal(messages.find(m => m.event).event.content, '[捂脸][比心]🦔');
  assert.equal(scans, 0);
  socket.receive(Uint8Array.from(bytes(8, chat(124n, '[其他]'))));
  await nextTurn();
  assert.equal(scans, 1);
});

test('连续未知表情只扫描一次，增量补图后仍可开启下一轮', async () => {
  let scans = 0, observe;
  class Watch {
    constructor(fn) { observe = fn; }
    observe() {}
    disconnect() { observe = null; }
  }
  const document = {querySelectorAll: () => { scans++; return []; }};
  const { window, messages } = page('/123456', undefined, true, bundle, document, Watch);
  const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
  for (let i = 1; i <= 1000; i++)
    socket.receive(Uint8Array.from(bytes(8, chat(BigInt(i), i % 2 ? '[看]' : '[听]'))));
  await nextTurn();
  assert.equal(messages.filter(m => m.event?.type === 'chat').length, 1000);
  assert.equal(scans, 1);
  const img = {matches:()=>true, alt:'看', src:cdn+'look.png'};
  observe([{addedNodes:[{nodeType:1, childElementCount:1, querySelectorAll:()=>[img]}]}]);
  window.chrome.webview.hostMessage({data:{knownStickers:['[听]']}});
  assert.equal(observe, null);
  assert.equal(messages.filter(m => m.event?.type === 'emotes').length, 1);
  socket.receive(Uint8Array.from(bytes(8, chat(1001n, '[新]'))));
  await nextTurn();
  window.chrome.webview.hostMessage({data:{knownStickers:['[新]']}});
  assert.equal(scans, 2);
  assert.equal(observe, null);
});

test('表情图片晚于推送出现时保留顺序并回收观察器', async () => {
  const document = {querySelectorAll: () => []};
  let observe, ended = false;
  class Watch {
    constructor(fn) { observe = fn; }
    observe() {}
    disconnect() { ended = true; }
  }
  const { window, messages } = page('/123456', undefined, true, bundle, document, Watch);
  const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
  socket.receive(Uint8Array.from(bytes(8, chat(123n, '[看]测试'))));
  socket.receive(Uint8Array.from(bytes(8, chat(567n, '稍后'))));
  await nextTurn();
  assert.deepEqual(messages.filter(m => m.event).map(m => m.event.content), ['[看]测试', '稍后']);
  observe([{addedNodes:[{nodeType:1, matches:()=>true, alt:'[看]', src:cdn+'look.png', querySelectorAll:()=>[]}]}]);
  await nextTurn();
  assert.equal(ended, true);
  const events = messages.filter(m => m.event).map(m => m.event);
  assert.deepEqual(events.map(e => e.type), ['chat', 'chat', 'emotes']);
  assert.equal(events[2].emotes[0].image, cdn+'look.png');
});

async function displayEvents(...items) {
  const { window, messages, sent } = page('/123456');
  const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
  socket.receive(Uint8Array.from(bytes(8, items.flat())));
  await nextTurn();
  assert.deepEqual(sent, []);
  return JSON.parse(JSON.stringify(messages.filter(m => m.event).map(m => m.event)));
}

test('评论栏接收观众点赞和关注，丢弃全场汇总、分享及进房，忽略已关注状态', async () => {
  const actor = [...user(2n ** 60n + 1n), ...bytes(21, icon('grade.png')), ...bytes(22, integer(3, 1))];
  const social = (action, count, share = 0) => message('WebcastSocialMessage', [
    ...bytes(2, actor), ...integer(4, action), ...integer(6, count), ...integer(3, share),
  ]);
  const result = await displayEvents(
    message('WebcastLikeMessage', [...integer(2, 7), ...integer(3, 5000), ...bytes(5, actor)]),
    message('WebcastLikeMessage', integer(3, 5007)),
    social(1, 0), social(3, 10), social(0, 1, 2), social(0, 1), social(0, 0),
    message('WebcastMemberMessage', bytes(2, actor)), chat(1n, '关注了主播'));
  assert.deepEqual(result.map(e => e.type), ['like', 'follow', 'follow', 'chat']);
  assert.deepEqual(result[0].like, {count:7});
  assert.equal(result[0].user.id, String(2n ** 60n + 1n));
  assert.deepEqual(result[1].user.badges, [cdn + 'grade.png']);
  assert.equal(result[1].social, undefined);
});

test('只报告实时在线人数变化，不带榜单、累计观看或人气值', async () => {
  const stats = n => message('WebcastRoomUserSeqMessage', [
    ...bytes(2, bytes(2, user(123n))), ...integer(6, 300), ...integer(7, 1000),
    ...(n === undefined ? [] : integer(3, n)),
  ]);
  const events = await displayEvents(stats(4), stats(4), stats(),
    message('WebcastRoomStatsMessage', [...bytes(4, '累计观看 3000 人'), ...integer(9, 3000)]),
    stats(0), stats(3));
  assert.deepEqual(events, [4, 0, 3].map(count => ({type:'online', count})));
});

test('网页标题先到可显示人数，断线时停止监听，重连后同一人数可以再发', async () => {
  let callback, stopped = 0;
  const value = {textContent: '12', nextElementSibling:{textContent:'999'}};
  const header = {textContent:'在线观众', isConnected:true, parentElement:{},
                  nextElementSibling:{textContent:'·',nextElementSibling:value}};
  class Observer {
    constructor(fn) { callback = fn; }
    observe(node) { assert.equal(node, header.parentElement); }
    disconnect() { stopped++; }
  }
  const document = {evaluate: () => ({singleNodeValue:header})};
  const {window, messages} = page('/123456', undefined, true, bundle, document, Observer);
  const sent = () => messages.filter(m => m.event?.type === 'online').map(m => m.event.count);
  for (let i=0;i<2;i++) {
    const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
    try {
      socket.receive(Uint8Array.from(bytes(8, chat(1n, '好'))));
      await nextTurn();
      if (i===0) {
        value.textContent = '1,235';
        callback();
        callback();
      }
    } finally {
      socket.dispatchEvent(new Event('close'));
      await nextTurn();
    }
  }
  assert.deepEqual(sent(), [12,1235,1235]);
  assert.equal(stopped, 2);
});

test('只传礼物的明确单价，不取粉丝票、数量或用户累计消费，未知与免费分开', async () => {
  const priced = n => message('WebcastGiftMessage', [
    ...integer(3, 500), ...integer(5, 3), ...bytes(7, user(12n)),
    ...bytes(12, [...integer(5, 12), ...bytes(16, '花'), ...(n === undefined ? [] : integer(12, n))]),
  ]);
  const events = await displayEvents(priced(8), priced(9), priced(0), priced());
  assert.deepEqual(events.map(e => e.gift.diamondCount), [8,9,0,undefined]);
  assert.deepEqual(events.map(e => e.gift.count), [3,3,3,3]);
});

test('点亮粉丝团的三个 ID 分别保留，只有编号也能显示名称，不按同名推价', async () => {
  const sent = (id, detail) => message('WebcastGiftMessage', [
    ...integer(2, id), ...bytes(7, user(1n)), ...(detail ? bytes(12, detail) : []),
  ]);
  const events = await displayEvents(
    sent(6937), sent(6938, bytes(16, ' 礼物 ')), sent(0, integer(5, 6939)),
    sent(6937, bytes(16, '别的礼物')), sent(6937, integer(5, 6939)), sent(2n ** 60n + 1n));
  assert.deepEqual(events.map(e => [e.gift.id, e.gift.name]), [
    ['6937', '点亮粉丝团'], ['6938', '点亮粉丝团'], ['6939', '点亮粉丝团'],
    ['6937', '别的礼物'], ['', '礼物'], ['1152921504606846977', '礼物'],
  ]);
  assert.ok(events.every(e => e.gift.count === 1 && !('diamondCount' in e.gift)));
});

test('分组标识按 64 位字符串保留，不能把组号当成礼物数量', async () => {
  const id = 2n ** 60n + 1n;
  const [first, second, third] = await displayEvents(...[id, id + 1n, 0n].map(group =>
    message('WebcastGiftMessage', [...integer(4, 2), ...bytes(7, user(1n)), ...integer(11, group)])));
  assert.equal(first.gift.count, 2);
  assert.equal(first.gift.groupId, String(id));
  assert.equal(second.gift.groupId, String(id + 1n));
  assert.equal(third.gift.groupId, undefined);
});

test('评论和礼物保留勋章顺序及等级，粉丝团仅传展示字段，不传头像和用户资料', async () => {
  const who = [
    ...user(123n), ...bytes(5, '签名不转发'), ...bytes(9, icon('avatar.png')),
    ...bytes(21, icon('grade.png')), ...bytes(21, icon('badge.png')), ...bytes(21, icon('badge.png')),
    ...bytes(23, [...integer(6, 18), ...bytes(19, icon('grade.png'))]),
    ...bytes(24, bytes(1, [
      ...bytes(1, '音乐之友'), ...integer(2, 9), ...integer(3, 1),
      ...bytes(4, bytes(1, [...integer(1, 1), ...bytes(2, icon('club.png'))])),
    ])),
  ];
  const [answer, sent] = await displayEvents(
    message('WebcastChatMessage', [...bytes(2, who), ...bytes(3, '音乐🎵')]),
    message('WebcastGiftMessage', [
      ...integer(5, 3), ...bytes(7, who), ...integer(9, 1),
      ...bytes(12, [...bytes(1, icon('gift.webp')), ...integer(5, 456), ...bytes(16, '测试花束')]),
    ]));
  assert.deepEqual(answer.user, {
    id:'123', nickname:'同名听众', payLevel:18, payIcon:cdn + 'grade.png',
    badges:[cdn + 'grade.png', cdn + 'badge.png'],
    fansClub:{name:'音乐之友', level:9, status:1, icon:cdn + 'club.png'},
  });
  assert.deepEqual(answer.user, sent.user);
  assert.deepEqual(sent.gift, {id:'456', name:'测试花束', count:3, completed:true, image:cdn + 'gift.webp'});
  assert.equal(answer.content, '音乐🎵');
});

test('普通与表情评论按本条用户属性识别管理员，不混入禁言、认证和其他互动', async () => {
  const actor = attr => [...user(1n), ...bytes(32, attr)];
  const admin = actor(integer(2, 1));
  const superAdmin = actor(integer(3, 1));
  const ordinary = [...actor([...integer(1, 1), ...integer(2, 0), ...integer(3, 0)]),
                    ...integer(12, 1), ...bytes(21, icon('badge.png'))];
  const result = await displayEvents(
    message('WebcastChatMessage', [...bytes(2, admin), ...bytes(3, '点歌')]),
    message('WebcastEmojiChatMessage', [...bytes(2, superAdmin), ...bytes(5, '🎵')]),
    message('WebcastChatMessage', [...bytes(2, ordinary), ...bytes(3, '管')]),
    message('WebcastEmojiChatMessage', [...bytes(2, user(1n)), ...bytes(5, '🎵')]),
    message('WebcastLikeMessage', [...integer(2, 1), ...bytes(5, admin)]));
  assert.deepEqual(result.map(e => e.user.isAdmin), [true, true, undefined, undefined, undefined]);
  assert.deepEqual(result[1].user, {id:'1', nickname:'同名听众', isAdmin:true});
  assert.equal(result[1].content, '🎵');
});

test('保留混排表情原文、图片映射和纯贴纸的替代文字', async () => {
  const plain = '🎤[捂脸] 来一首[鼓掌]';
  const [mixed, sticker, fallback] = await displayEvents(
    message('WebcastChatMessage', [
      ...bytes(2, user(1n)), ...bytes(3, plain),
      ...bytes(22, [...emote(icon('face.png')), ...emote(icon('clap.webp'))]),
    ]),
    message('WebcastEmojiChatMessage', [
      ...bytes(2, user(2n)), ...bytes(4, [
        ...bytes(2, '{0:image}'), ...emote([...icon('heart.png'), ...bytes(8, bytes(4, '[爱心]'))]),
      ]),
    ]),
    chat(3n, '[微笑]🎤'));
  assert.equal(mixed.content, plain);
  assert.deepEqual(mixed.emotes, [{text:'[捂脸]', image:cdn + 'face.png'}, {text:'[鼓掌]', image:cdn + 'clap.webp'}]);
  assert.equal(sticker.content, '[爱心]');
  assert.deepEqual(sticker.emotes, [{text:'[爱心]', image:cdn + 'heart.png'}]);
  assert.equal(fallback.content, '[微笑]🎤');
  assert.equal(fallback.emotes, undefined);
});

test('外站链接和异常图片地址不能传给看板，仍可读取文本', async () => {
  const bad = [
    'http://p1.douyinpic.com/a', 'https://douyinpic.com.example.invalid/a', 'https://evildouyinpic.com/a',
    'https://test@p1.douyinpic.com/a', 'https://p1.douyinpic.com:123/a', 'file:///test',
    cdn + '#x', cdn + 'x y', cdn + 'a'.repeat(2050),
  ];
  const [event] = await displayEvents(message('WebcastChatMessage', [
    ...bytes(2, [...user(1n), ...bad.flatMap(url => bytes(21, bytes(1, url)))]),
    ...bytes(3, '[保留]'), ...bytes(22, emote(bytes(1, bad[0]))),
  ]));
  assert.deepEqual(event.user, {id:'1', nickname:'同名听众'});
  assert.equal(event.emotes, undefined);
  assert.equal(event.content, '[保留]');
});

test('个人主页登录时不监听，点击进入数字直播间才绑定当页房间', async () => {
  const auto = makeBundle('');
  for (const p of [page('/user/self', 'https://www.douyin.com', true, auto),
                   page('/123', 'https://other.invalid', true, auto),
                   page('/abc123', undefined, true, auto),
                   page('/123/other', undefined, true, auto),
                   page('/123', undefined, false, auto)]) {
    assert.equal(p.window.WebSocket, p.FakeSocket);
    assert.deepEqual(p.messages, []);
  }
  const { window, messages } = page('/987654/', undefined, true, auto);
  const socket = new window.WebSocket('wss://synthetic.douyin.com/webcast/im/push/v2/');
  const frame = Uint8Array.from(bytes(8, chat(123n, '歌名')));
  socket.receive(frame);
  await nextTurn();
  assert.equal(messages.filter(m => m.event).length, 1);
  window.location.pathname = '/999999';
  socket.receive(frame);
  await nextTurn();
  assert.equal(messages.filter(m => m.event).length, 1);
});

test('拼装脚本只在指定房间的顶层网页运行', () => {
  for (const p of [page('/999999'), page('/123456', 'https://example.invalid'),
                   page('/123456', undefined, false)]) {
    assert.equal(p.window.WebSocket, p.FakeSocket);
    assert.deepEqual(p.messages, []);
    assert.deepEqual(p.sockets, []);
  }
});

test('拼装脚本只接收页面消息，普通和 gzip 帧的礼物与评论共用精确标识', async () => {
  const { window, messages, sent, sockets } = page('/123456/');
  assert.deepEqual(sockets, []);
  const url = 'wss://synthetic.douyin.com/webcast/im/push/v2/';
  const socket = new window.WebSocket(url);
  const unrelated = new window.WebSocket('wss://example.invalid/webcast/im/push/v2/');
  const id = 2n ** 60n + 1n;
  const data = Buffer.from([...gift(id), ...chat(id, '请唱《测试曲》🎵')]);
  const plain = Uint8Array.from(bytes(8, data));
  unrelated.receive(plain);
  socket.receive(plain.buffer);
  socket.receive(Uint8Array.from(bytes(8, gzipSync(data))));
  const events = () => messages.filter(m => m.event).map(m => m.event);
  for (let i = 0; i < 200 && events().length < 4; i++) {
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.deepEqual(messages.filter(m => m.status).map(m => m.status), ['ready', 'connected']);
  assert.deepEqual(events().map(e => e.type), ['gift', 'chat', 'gift', 'chat']);
  assert.deepEqual(events().map(e => e.user.id), Array(4).fill(String(id)));
  assert.equal(events()[2].gift.count, 3);
  assert.equal(events()[3].content, '请唱《测试曲》🎵');

  window.location.pathname = '/999999';
  socket.receive(plain);
  await nextTurn();
  assert.equal(events().length, 4);
  assert.equal(sockets.length, 2);
  assert.deepEqual(sent, []);
});

test('最后一条压缩礼物早于断开通知，重连后恢复连接状态', async () => {
  const { window, messages, sent } = page('/123456');
  const url = 'wss://synthetic.douyin.com/webcast/im/push/v2/';
  const first = new window.WebSocket(url);
  const frame = Uint8Array.from(bytes(8, gzipSync(Buffer.from(gift(123n)))));
  first.receive(new Blob([frame]));
  first.dispatchEvent(new Event('close'));
  const second = new window.WebSocket(url);
  second.receive(frame);
  for (let i = 0; i < 200 && messages.length < 6; i++) {
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.deepEqual(messages.map(m => m.status || m.event.type),
                   ['ready', 'connected', 'gift', 'disconnected', 'connected', 'gift']);
  assert.deepEqual(sent, []);
});
