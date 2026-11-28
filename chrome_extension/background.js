// PC Control — Media: фоновый скрипт (Service Worker MV3).
// Держит WebSocket к помощнику PC Control (ws://127.0.0.1:<порт>), выбирает активную
// медиавкладку среди всех открытых стриминговых сервисов, пересылает состояние и команды.
'use strict';

const DEFAULT_PORT = 5017;
const EXT_VERSION = chrome.runtime.getManifest().version;
const KEEPALIVE_MS = 20000;
const UNIVERSAL_SCRIPT_ID = 'pcc-universal-media';

let keepaliveTimer = null;
let bridgePort = DEFAULT_PORT;
let ws = null;
let wsState = 'disconnected';
let lastError = '';
let reconnectTimer = null;
let backoff = 1000;
let activeTabId = null;
let pinnedTabId = null;

/** tabId -> {port, state, updatedAt, playingAt, dirty, queueFresh, lastQueue} */
const tabs = new Map();
/** id команды -> {timer, tabId} */
const pending = new Map();

chrome.storage.local.get({ port: DEFAULT_PORT }).then((v) => {
  bridgePort = Number(v.port) || DEFAULT_PORT;
});
chrome.storage.onChanged.addListener((ch) => {
  if (ch.port) {
    bridgePort = Number(ch.port.newValue) || DEFAULT_PORT;
    backoff = 1000;
    if (ws) ws.close();
    else connect();
  }
});

// Поддержка опционального универсального режима («Все сайты»)
async function syncUniversalScript() {
  try {
    const hasAll = await chrome.permissions.contains({ origins: ['https://*/*', 'http://*/*'] });
    const existing = await chrome.scripting.getRegisteredContentScripts({ ids: [UNIVERSAL_SCRIPT_ID + '-main', UNIVERSAL_SCRIPT_ID + '-iso'] });
    if (hasAll && existing.length < 2) {
      if (existing.length) {
        await chrome.scripting.unregisterContentScripts({ ids: existing.map((s) => s.id) }).catch(() => {});
      }
      await chrome.scripting.registerContentScripts([
        {
          id: UNIVERSAL_SCRIPT_ID + '-main',
          matches: ['https://*/*', 'http://*/*'],
          js: ['adapters.js', 'page.js'],
          world: 'MAIN',
          runAt: 'document_start',
          allFrames: false,
        },
        {
          id: UNIVERSAL_SCRIPT_ID + '-iso',
          matches: ['https://*/*', 'http://*/*'],
          js: ['content.js'],
          runAt: 'document_start',
          allFrames: false,
        },
      ]);
    } else if (!hasAll && existing.length) {
      await chrome.scripting.unregisterContentScripts({ ids: existing.map((s) => s.id) }).catch(() => {});
    }
  } catch (e) {}
}
syncUniversalScript();

function wsSend(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    try {
      ws.send(JSON.stringify(obj));
      return true;
    } catch (e) {}
  }
  return false;
}

function hasUsableTabs() {
  for (const t of tabs.values()) {
    if (t.state && t.state.title && t.state.status !== 'idle') return true;
  }
  return tabs.size > 0;
}

function connect() {
  if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return;
  if (!hasUsableTabs()) return;
  clearTimeout(reconnectTimer);
  reconnectTimer = null;
  wsState = 'connecting';
  let sock;
  try {
    sock = new WebSocket(`ws://127.0.0.1:${bridgePort}`);
  } catch (e) {
    lastError = String(e);
    scheduleReconnect();
    return;
  }
  ws = sock;
  sock.onopen = () => {
    wsState = 'connected';
    lastError = '';
    backoff = 1000;
    clearInterval(keepaliveTimer);
    keepaliveTimer = setInterval(() => {
      if (ws === sock) wsSend({ type: 'ping' });
    }, KEEPALIVE_MS);
    forwardActive(true);
  };
  sock.onmessage = (ev) => {
    let m;
    try {
      m = JSON.parse(ev.data);
    } catch (e) {
      return;
    }
    if (m && typeof m === 'object' && m.type === 'cmd' && typeof m.action === 'string') {
      routeCommand(m);
    }
  };
  sock.onerror = () => {
    lastError = 'PC Control не отвечает на порту ' + bridgePort;
  };
  sock.onclose = () => {
    if (ws === sock) {
      ws = null;
      clearInterval(keepaliveTimer);
      keepaliveTimer = null;
    }
    wsState = 'disconnected';
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  if (reconnectTimer || tabs.size === 0) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, backoff);
  backoff = Math.min(backoff * 2, 15000);
}

function pickActiveTab() {
  if (pinnedTabId !== null) {
    const pt = tabs.get(pinnedTabId);
    if (pt && pt.state && pt.state.title && pt.state.status !== 'idle') return pinnedTabId;
    if (!pt) pinnedTabId = null;
  }
  let best = null;
  for (const [id, t] of tabs) {
    if (!t.state || !t.state.title || t.state.status === 'idle') continue;
    const isPlaying = t.state.status === 'playing';
    // Играющая вкладка всегда выше паузы; среди равных побеждает последняя игравшая,
    // а при отсутствии истории воспроизведения — сервис с более высоким приоритетом
    const prio = Number(t.state.service_priority) || 10;
    const score =
      (isPlaying ? 1e14 : 0) +
      (t.playingAt || 0) * 10 +
      prio * 1e6 +
      (t.updatedAt || 0) / 1000;
    if (!best || score > best.score) best = { id, score };
  }
  return best ? best.id : null;
}

function forwardActive(force) {
  const id = pickActiveTab();
  const changed = id !== activeTabId;
  activeTabId = id;
  const t = id !== null ? tabs.get(id) : null;
  if (t && t.state && (force || changed || t.dirty)) {
    const st = Object.assign({}, t.state, { ext_version: EXT_VERSION });
    // При смене активной вкладки/сервиса всегда отправляем актуальную очередь (даже пустую []),
    // чтобы сервер не держал старую очередь от предыдущего сервиса
    if (changed || force || t.queueFresh) {
      if (!Array.isArray(st.queue)) st.queue = Array.isArray(t.lastQueue) ? t.lastQueue : [];
    } else {
      delete st.queue;
    }
    t.dirty = false;
    t.queueFresh = false;
    wsSend({ type: 'state', state: st });
  } else if (changed && !t) {
    // Все медиавкладки перешли в idle — очищаем состояние на сервере
    wsSend({ type: 'state', state: { status: 'idle', title: '', queue: [], ext_version: EXT_VERSION } });
  }
}

function activeServiceLabel(t) {
  return (t && t.state && t.state.service_name) || 'медиаплеер';
}

function routeCommand(m) {
  // Для команды `add` (добавление трека YouTube Music по video_id) предпочитаем открытую вкладку YTM
  let targetId = activeTabId;
  if (m.action === 'add') {
    const cur = targetId !== null ? tabs.get(targetId) : null;
    if (!cur || !cur.state || cur.state.service !== 'youtube-music') {
      for (const [id, tab] of tabs) {
        if (tab.state && tab.state.service === 'youtube-music') {
          targetId = id;
          break;
        }
      }
    }
  }
  const t = targetId !== null ? tabs.get(targetId) : null;
  if (!t || !t.port) {
    wsSend({ type: 'result', id: m.id, ok: false, code: 'not_delivered', message: 'Вкладка медиаплеера не открыта' });
    return;
  }
  const svcName = activeServiceLabel(t);
  const timer = setTimeout(() => {
    pending.delete(m.id);
    wsSend({ type: 'result', id: m.id, ok: false, code: 'timeout', message: `${svcName} не ответил` });
  }, 7000);
  pending.set(m.id, { timer, tabId: targetId, svcName });
  try {
    t.port.postMessage(m);
  } catch (e) {
    clearTimeout(timer);
    pending.delete(m.id);
    wsSend({ type: 'result', id: m.id, ok: false, code: 'not_delivered', message: `Вкладка ${svcName} недоступна` });
  }
}

chrome.runtime.onConnect.addListener((port) => {
  if ((port.name !== 'pcc-media' && port.name !== 'ytm') || !port.sender || !port.sender.tab) return;
  if (port.sender.id !== chrome.runtime.id) return;
  const tabId = port.sender.tab.id;
  tabs.set(tabId, {
    port,
    state: null,
    updatedAt: Date.now(),
    playingAt: 0,
    dirty: false,
    queueFresh: false,
    lastQueue: [],
  });
  connect();

  port.onMessage.addListener((msg) => {
    const t = tabs.get(tabId);
    if (!t || !msg || typeof msg !== 'object') return;
    if (msg.type === 'state' && msg.state && typeof msg.state === 'object') {
      msg.state.tab_id = tabId;
      if (Array.isArray(msg.state.queue)) {
        t.lastQueue = msg.state.queue;
        t.queueFresh = true;
      }
      t.state = msg.state;
      t.updatedAt = Date.now();
      if (msg.state.status === 'playing') {
        t.playingAt = Date.now();
        // Если пользователь запустил воспроизведение в другой вкладке, снимаем ручную фиксацию
        if (pinnedTabId !== null && pinnedTabId !== tabId) pinnedTabId = null;
      }
      t.dirty = true;
      if (!ws) connect();
      forwardActive(false);
    } else if (msg.type === 'result') {
      const p = pending.get(msg.id);
      if (p) {
        clearTimeout(p.timer);
        pending.delete(msg.id);
        wsSend(msg);
      }
    }
  });

  port.onDisconnect.addListener(() => {
    const t = tabs.get(tabId);
    if (t && t.port === port) tabs.delete(tabId);
    if (pinnedTabId === tabId) pinnedTabId = null;
    for (const [id, p] of pending) {
      if (p.tabId === tabId) {
        clearTimeout(p.timer);
        pending.delete(id);
        wsSend({
          type: 'result',
          id,
          ok: false,
          code: 'interrupted',
          message: `Вкладка ${p.svcName || 'медиаплеера'} закрылась во время команды`,
        });
      }
    }
    if (tabs.size === 0) {
      activeTabId = null;
      if (ws) ws.close();
    } else {
      forwardActive(true);
    }
  });
});

// Окно настроек (popup)
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!sender || sender.id !== chrome.runtime.id || !msg || typeof msg !== 'object') return false;

  if (msg.type === 'popup-status') {
    const active = activeTabId !== null ? tabs.get(activeTabId) : null;
    const mediaTabs = [];
    for (const [id, t] of tabs) {
      if (!t.state) continue;
      if (!t.state.title && t.state.status === 'idle') continue;
      mediaTabs.push({
        tabId: id,
        active: id === activeTabId,
        pinned: id === pinnedTabId,
        service: t.state.service || 'web',
        serviceName: t.state.service_name || 'Медиа',
        serviceColor: t.state.service_color || '#ff0033',
        title: t.state.title || '',
        artist: t.state.artist || '',
        status: t.state.status || 'idle',
      });
    }
    sendResponse({
      wsState,
      lastError,
      port: bridgePort,
      tabCount: tabs.size,
      activeTabCount: mediaTabs.length,
      tabs: mediaTabs,
      active: active && active.state ? {
        tabId: activeTabId,
        title: active.state.title,
        artist: active.state.artist,
        status: active.state.status,
        service: active.state.service || 'youtube-music',
        serviceName: active.state.service_name || 'YouTube Music',
        serviceColor: active.state.service_color || '#ff0033',
      } : null,
    });
    return false;
  }

  if (msg.type === 'select-tab') {
    const tid = Number(msg.tabId);
    if (tabs.has(tid)) {
      pinnedTabId = tid;
      forwardActive(true);
      sendResponse({ ok: true });
    } else {
      sendResponse({ ok: false });
    }
    return false;
  }

  if (msg.type === 'reconnect') {
    backoff = 1000;
    if (ws) ws.close();
    else connect();
    sendResponse({ ok: true });
    return false;
  }

  if (msg.type === 'inject-tab') {
    const tid = Number(msg.tabId);
    if (!Number.isInteger(tid)) {
      sendResponse({ ok: false, error: 'Некорректная вкладка' });
      return false;
    }
    (async () => {
      try {
        await chrome.scripting.executeScript({ target: { tabId: tid }, world: 'MAIN', files: ['adapters.js', 'page.js'] });
        await chrome.scripting.executeScript({ target: { tabId: tid }, files: ['content.js'] });
        sendResponse({ ok: true });
      } catch (e) {
        sendResponse({ ok: false, error: String((e && e.message) || e) });
      }
    })();
    return true;
  }

  if (msg.type === 'sync-universal') {
    syncUniversalScript().then(() => sendResponse({ ok: true })).catch(() => sendResponse({ ok: false }));
    return true;
  }

  return false;
});
