// PC Control — Media: ядро скрипта в контексте страницы (world: MAIN).
// Перехватывает обработчики navigator.mediaSession, setPositionState и HTMLMediaElement.play()
// на document_start, выбирает адаптер для текущего сайта, отправляет состояние и выполняет команды.
(() => {
  'use strict';
  if (window.__pccMediaBridge) return;
  window.__pccMediaBridge = true;
  // Совместимость с прежним флагом (защита от повторной инжекции)
  window.__pccYtmBridge = true;

  let TAG = 'pcc-ytm-v1';
  // Одноразовое получение случайного тега от content.js на document_start (до скриптов сайта),
  // чтобы сторонние скрипты на странице не могли подделывать сообщения postMessage
  window.addEventListener('__pcc_init_v2', (ev) => {
    if (ev && typeof ev.detail === 'string' && ev.detail.length >= 16) TAG = ev.detail;
  }, { once: true });
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const $ = (sel, root = document) => {
    try {
      return root ? root.querySelector(sel) : null;
    } catch (e) {
      return null;
    }
  };
  const $$ = (sel, root = document) => {
    try {
      return root ? Array.from(root.querySelectorAll(sel)) : [];
    } catch (e) {
      return [];
    }
  };
  const clean = (s) => String(s || '').replace(/[\u0000-\u001f\u007f]/g, ' ').replace(/\s+/g, ' ').trim();
  const runsText = (t) => (!t ? '' : clean(t.simpleText || (t.runs || []).map((r) => r.text).join('')));
  const thumbOf = (t) => {
    const arr = t && t.thumbnails;
    return arr && arr.length ? arr[arr.length - 1].url || '' : '';
  };
  const dataOf = (el) => (el && (el.data || (el.__data && el.__data.data))) || null;
  const attrText = (el) => (el ? clean(el.getAttribute('aria-label') || el.getAttribute('title') || '') : '');

  function safeUrl(u) {
    const s = String(u || '').trim();
    if (!s) return '';
    if (/^https?:\/\//i.test(s) || /^data:image\/[a-z0-9.+-]+;base64,/i.test(s)) return s.slice(0, 2048);
    if (s.startsWith('//')) return ('https:' + s).slice(0, 2048);
    return '';
  }

  function parseTime(str) {
    const m = clean(str).match(/(\d+):(\d{2})(?::(\d{2}))?/);
    if (!m) return 0;
    if (m[3] !== undefined) return Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
    return Number(m[1]) * 60 + Number(m[2]);
  }

  function formatTime(sec) {
    const n = Math.floor(Number(sec) || 0);
    if (!isFinite(n) || n <= 0) return '';
    const h = Math.floor(n / 3600);
    const m = Math.floor((n % 3600) / 60);
    const s = n % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  async function waitFor(fn, ms) {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      try {
        if (fn()) return true;
      } catch (e) {}
      await sleep(100);
    }
    return false;
  }

  function click(el) {
    if (!el) return false;
    try {
      el.click();
      return true;
    } catch (e) {
      return false;
    }
  }

  function setNativeRangeValue(input, val) {
    if (!input) return false;
    try {
      const desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
      if (desc && desc.set) desc.set.call(input, String(val));
      else input.value = String(val);
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    } catch (e) {
      return false;
    }
  }

  function clickBarRatio(el, ratio) {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    if (!r || r.width <= 0) return false;
    const clamped = Math.max(0, Math.min(1, ratio));
    const x = r.left + r.width * clamped;
    const y = r.top + r.height / 2;
    const opts = { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0, buttons: 1 };
    try {
      if (typeof PointerEvent === 'function') {
        el.dispatchEvent(new PointerEvent('pointerdown', opts));
      }
      el.dispatchEvent(new MouseEvent('mousedown', opts));
      if (typeof PointerEvent === 'function') {
        el.dispatchEvent(new PointerEvent('pointerup', Object.assign({}, opts, { buttons: 0 })));
      }
      el.dispatchEvent(new MouseEvent('mouseup', Object.assign({}, opts, { buttons: 0 })));
      el.dispatchEvent(new MouseEvent('click', Object.assign({}, opts, { buttons: 0 })));
      return true;
    } catch (e) {
      return false;
    }
  }

  function sendKey(key) {
    try {
      const target = document.activeElement && document.activeElement !== document.body ? document.activeElement : document;
      target.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
      target.dispatchEvent(new KeyboardEvent('keyup', { key, bubbles: true, cancelable: true }));
      return true;
    } catch (e) {
      return false;
    }
  }

  // ---------- перехват navigator.mediaSession (до загрузки скриптов сайта) ----------
  const msHandlers = {};
  let msPosState = null;
  let msPosAt = 0;

  try {
    const ms = navigator.mediaSession;
    if (ms && ms.setActionHandler) {
      const origAction = ms.setActionHandler.bind(ms);
      ms.setActionHandler = function (action, handler) {
        msHandlers[action] = handler || null;
        return origAction(action, handler);
      };
    }
    if (ms && ms.setPositionState) {
      const origPos = ms.setPositionState.bind(ms);
      ms.setPositionState = function (state) {
        try {
          if (state && typeof state === 'object' && isFinite(state.duration)) {
            msPosState = {
              duration: Math.max(0, Number(state.duration) || 0),
              position: Math.max(0, Number(state.position) || 0),
              playbackRate: state.playbackRate === undefined ? 1 : (Number(state.playbackRate) || 0),
            };
            msPosAt = Date.now();
          } else if (state === null || state === undefined) {
            msPosState = null;
          }
        } catch (e) {}
        return origPos(state);
      };
    }
  } catch (e) {}

  function callMs(action, details) {
    const h = msHandlers[action];
    if (typeof h !== 'function') return false;
    try {
      h(Object.assign({ action }, details || {}));
      return true;
    } catch (e) {
      return false;
    }
  }

  function getMsHandlers() {
    return Object.keys(msHandlers).filter((k) => typeof msHandlers[k] === 'function');
  }

  function getMsPlaybackState() {
    try {
      return (navigator.mediaSession && navigator.mediaSession.playbackState) || 'none';
    } catch (e) {
      return 'none';
    }
  }

  function getMsMeta() {
    try {
      const md = navigator.mediaSession && navigator.mediaSession.metadata;
      if (!md) return { title: '', artist: '', album: '', thumbnail: '' };
      let thumb = '';
      if (md.artwork && md.artwork.length) {
        // Предпочитаем наибольшую обложку, если указаны sizes
        let best = md.artwork[md.artwork.length - 1];
        let bestArea = 0;
        for (const a of md.artwork) {
          if (!a || !a.src) continue;
          const m = String(a.sizes || '').match(/(\d+)\s*x\s*(\d+)/i);
          const area = m ? Number(m[1]) * Number(m[2]) : 1;
          if (area >= bestArea) {
            bestArea = area;
            best = a;
          }
        }
        thumb = safeUrl(best && best.src);
      }
      return {
        title: clean(md.title),
        artist: clean(md.artist),
        album: clean(md.album),
        thumbnail: thumb,
      };
    } catch (e) {
      return { title: '', artist: '', album: '', thumbnail: '' };
    }
  }

  function getMsPosition() {
    if (!msPosState) return null;
    const playing = getMsPlaybackState() === 'playing';
    let pos = msPosState.position;
    if (playing && msPosAt > 0 && msPosState.playbackRate > 0) {
      pos += ((Date.now() - msPosAt) / 1000) * msPosState.playbackRate;
    }
    if (msPosState.duration > 0) pos = Math.min(pos, msPosState.duration);
    return { position: Math.max(0, pos), duration: msPosState.duration };
  }

  // ---------- отслеживание HTMLMediaElement (включая off-DOM new Audio()) ----------
  const trackedMedia = new Set();
  const mediaPlayTimes = new WeakMap();
  const hookedMedia = new WeakSet();

  function hookMediaEvents(el) {
    if (!el || hookedMedia.has(el)) return;
    hookedMedia.add(el);
    try {
      ['play', 'pause', 'seeked', 'volumechange', 'durationchange', 'loadedmetadata', 'ended'].forEach((ev) => {
        el.addEventListener(ev, soon, { passive: true });
      });
    } catch (e) {}
  }

  try {
    const origPlay = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      try {
        trackedMedia.add(this);
        mediaPlayTimes.set(this, Date.now());
        hookMediaEvents(this);
        if (trackedMedia.size > 24) {
          for (const m of trackedMedia) {
            if (m !== this && (m.ended || (!m.currentSrc && !m.src))) trackedMedia.delete(m);
          }
        }
      } catch (e) {}
      return origPlay.apply(this, arguments);
    };
  } catch (e) {}

  function findActiveMedia() {
    const candidates = new Set($$('video, audio'));
    for (const m of trackedMedia) candidates.add(m);
    let best = null;
    let bestScore = -1;
    for (const el of candidates) {
      if (!el) continue;
      hookMediaEvents(el);
      const hasSrc = !!(el.currentSrc || el.src || el.readyState >= 1);
      if (!hasSrc) continue;
      let score = 0;
      if (!el.paused && !el.ended) score += 1000;
      if (!el.muted && el.volume > 0) score += 200;
      if (isFinite(el.duration) && el.duration > 5) score += 100;
      if (el.currentTime > 0) score += 50;
      const playedAt = mediaPlayTimes.get(el) || 0;
      score += (playedAt % 1e7) / 1e6;
      if (score > bestScore) {
        bestScore = score;
        best = el;
      }
    }
    return best;
  }

  // ---------- выбор адаптера ----------
  const ctx = {
    $, $$, clean, sleep, waitFor, parseTime, formatTime, safeUrl,
    click, setNativeRangeValue, clickBarRatio, sendKey,
    callMs, getMsMeta, getMsPosition, getMsPlaybackState, getMsHandlers,
    findActiveMedia, runsText, thumbOf, dataOf, attrText,
  };

  const factory = window.__pccMediaAdaptersFactory;
  try {
    delete window.__pccMediaAdaptersFactory;
  } catch (e) {}

  const adapters = typeof factory === 'function' ? factory(ctx) : [];
  const host = location.hostname.toLowerCase();
  const adapter = adapters.find((a) => {
    try {
      return a.match(host, location.pathname);
    } catch (e) {
      return false;
    }
  });
  if (!adapter) return;

  // ---------- отправка состояния ----------
  let lastQueueSig = '';
  let lastQueueSentAt = 0;
  let lastSent = '';
  let lastSentAt = 0;

  function post(msg) {
    window.postMessage({ __pcc: TAG, dir: 'to-ext', msg }, location.origin);
  }

  function sanitizeQueue(items) {
    if (!Array.isArray(items)) return [];
    return items.slice(0, 500).map((it) => ({
      title: clean(it && it.title).slice(0, 300),
      artist: clean(it && it.artist).slice(0, 200),
      duration: clean(it && it.duration).slice(0, 20),
      thumbnail: safeUrl(it && it.thumbnail),
      video_id: clean(it && it.video_id).slice(0, 64),
    }));
  }

  function buildState(forceQueue) {
    let raw = {};
    try {
      raw = adapter.getState() || {};
    } catch (e) {
      raw = { status: 'idle', title: '' };
    }
    const queueItems = sanitizeQueue(raw.queue);
    const sig = queueItems.map((t) => t.video_id || t.title).join('|');
    const pos = isFinite(Number(raw.position)) && Number(raw.position) >= 0 ? Number(raw.position) : 0;
    const dur = isFinite(Number(raw.duration)) && Number(raw.duration) >= 0 ? Number(raw.duration) : 0;
    const vol = isFinite(Number(raw.volume)) ? Math.max(0, Math.min(100, Math.round(Number(raw.volume)))) : 100;

    const st = {
      service: adapter.id,
      service_name: adapter.name,
      service_color: adapter.color || '#ff0033',
      service_priority: adapter.priority || 10,
      capabilities: adapter.capabilities || {},
      status: ['playing', 'paused', 'ended', 'idle'].includes(raw.status) ? raw.status : 'idle',
      ad: !!raw.ad,
      is_live: !!raw.is_live,
      title: clean(raw.title).slice(0, 300),
      artist: clean(raw.artist).slice(0, 200),
      album: clean(raw.album).slice(0, 200),
      thumbnail: safeUrl(raw.thumbnail),
      video_id: clean(raw.video_id).slice(0, 64),
      playlist_id: clean(raw.playlist_id).slice(0, 128),
      position: pos,
      duration: dur,
      volume: vol,
      muted: !!raw.muted,
      volume_ok: raw.volume_ok !== false,
      repeat: raw.repeat || null,
      shuffle: typeof raw.shuffle === 'boolean' ? raw.shuffle : null,
      liked: typeof raw.liked === 'boolean' ? raw.liked : null,
      queue_current_index: Number.isInteger(raw.queue_current_index) ? raw.queue_current_index : -1,
      queue_len: queueItems.length,
      queue_source: clean(raw.queue_source).slice(0, 120),
      ts: Date.now(),
    };

    const now = Date.now();
    if (forceQueue || sig !== lastQueueSig || now - lastQueueSentAt > 15000) {
      st.queue = queueItems;
      lastQueueSig = sig;
      lastQueueSentAt = now;
    }
    return st;
  }

  function sendState(force) {
    const st = buildState(force);
    const cmp = JSON.stringify(Object.assign({}, st, { position: Math.round(st.position / 3), ts: 0 }));
    const now = Date.now();
    if (!force && !st.queue && cmp === lastSent && now - lastSentAt < 2000) return;
    lastSent = cmp;
    lastSentAt = now;
    post({ type: 'state', state: st });
  }

  let debounce = null;
  function soon() {
    clearTimeout(debounce);
    debounce = setTimeout(() => sendState(false), 150);
  }

  setInterval(() => {
    findActiveMedia();
    sendState(false);
  }, 1000);

  // Следим за изменениями состояния воспроизведения в DOM
  try {
    const mo = new MutationObserver(soon);
    const startObs = () => {
      if (document.documentElement) {
        mo.observe(document.documentElement, {
          subtree: true,
          attributes: true,
          attributeFilter: ['selected', 'play-button-state', 'aria-checked', 'aria-pressed'],
        });
      }
    };
    if (document.documentElement) startObs();
    else document.addEventListener('DOMContentLoaded', startObs, { once: true });
  } catch (e) {}

  // ---------- приём команд от content.js ----------
  window.addEventListener('message', async (ev) => {
    if (ev.source !== window || ev.origin !== location.origin) return;
    const d = ev.data;
    if (!d || d.__pcc !== TAG || d.dir !== 'to-page' || !d.msg || d.msg.type !== 'cmd') return;
    const cmd = d.msg;
    if (typeof cmd.action !== 'string') return;
    if (cmd.action === 'refresh') {
      sendState(true);
      if (cmd.id !== null && cmd.id !== undefined) {
        post({ type: 'result', id: cmd.id, ok: true, message: 'ok' });
      }
      return;
    }
    let reply;
    try {
      const extra = (await adapter.execute(cmd)) || {};
      reply = Object.assign({ type: 'result', id: cmd.id, ok: true, message: 'ok' }, extra);
    } catch (e) {
      reply = { type: 'result', id: cmd.id, ok: false, message: String((e && e.message) || e) };
    }
    post(reply);
    setTimeout(() => sendState(true), 250);
  });
})();
