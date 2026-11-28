// PC Control — Media: посредник между страницей (page.js) и фоновым скриптом (background.js).
(() => {
  'use strict';
  if (window.__pccMediaContentBridge) return;
  window.__pccMediaContentBridge = true;

  let TAG = 'pcc-ytm-v1';
  try {
    const buf = new Uint8Array(16);
    crypto.getRandomValues(buf);
    TAG = 'pcc-' + Array.from(buf, (b) => b.toString(16).padStart(2, '0')).join('');
    window.dispatchEvent(new CustomEvent('__pcc_init_v2', { detail: TAG }));
  } catch (e) {}
  let port = null;
  let dead = false;
  let connectedAt = 0;

  function connect() {
    if (dead) return;
    connectedAt = Date.now();
    try {
      port = chrome.runtime.connect({ name: 'pcc-media' });
    } catch (e) {
      dead = true; // расширение перезагружено/удалено — старый скрипт больше не нужен
      return;
    }
    port.onMessage.addListener((m) => {
      if (m && typeof m === 'object' && m.type === 'cmd' && typeof m.action === 'string') {
        window.postMessage({ __pcc: TAG, dir: 'to-page', msg: m }, location.origin);
      }
    });
    port.onDisconnect.addListener(() => {
      port = null;
      if (Date.now() - connectedAt > 2000) connect();
      else setTimeout(connect, 1000);
    });
    window.postMessage({ __pcc: TAG, dir: 'to-page', msg: { type: 'cmd', action: 'refresh', id: null } }, location.origin);
  }

  window.addEventListener('message', (ev) => {
    if (ev.source !== window || ev.origin !== location.origin) return;
    const d = ev.data;
    if (!d || d.__pcc !== TAG || d.dir !== 'to-ext' || !d.msg || typeof d.msg !== 'object') return;
    const t = d.msg.type;
    if (t !== 'state' && t !== 'result') return;
    if (!port) connect();
    try {
      if (port) port.postMessage(d.msg);
    } catch (e) {
      port = null;
    }
  });

  connect();
})();
