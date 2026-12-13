// 只在看播窗口的直播间顶层页生效。个人主页、登录页面和子框架保持原状。
(() => {
  if (window !== window.top || location.origin !== 'https://live.douyin.com' ||
      !/^\/[0-9]{1,24}\/?$/.test(location.pathname)) return;

  // 播放器支持自行解码再合成视频轨道。即使暂停 video，这条路径仍可能在下载。
  // 在播放器选择播放方式前禁用该能力，让它走宿主能过滤的普通媒体请求。
  delete window.MediaStreamTrackGenerator;

  // 保持互动区正常排版，播放器内部的加载动画不再产生重绘。
  const cover = () => {
    if (!document.head) return;
    const style = document.createElement('style');
    style.textContent = `
      .__livingPlayer__ .pip-anchor { position: relative; background: #10141e; }
      .__livingPlayer__ .LivePlayer_LivingPlayer,
      .__livingPlayer__ .LivePlayer_LivingPlayer * {
        visibility: hidden !important;
        animation: none !important;
        transition: none !important;
      }
      .__livingPlayer__ .pip-anchor::after {
        content: '仅收互动 · 画面请看单屏看板';
        position: absolute; inset: 0; display: grid; place-items: center;
        color: #a5b3c9; font: 16px "Microsoft YaHei UI", sans-serif; pointer-events: none;
      }`;
    document.head.appendChild(style);
  };
  if (document.head) cover();
  else document.addEventListener('DOMContentLoaded', cover, {once:true, capture:true});

  const pause = ({ target }) => {
    if (!(target instanceof HTMLVideoElement)) return;
    target.autoplay = false;
    target.preload = 'none';
    if (!target.paused) target.pause();
  };
  for (const event of ['play', 'playing', 'loadedmetadata']) {
    document.addEventListener(event, pause, true);
  }
})();
