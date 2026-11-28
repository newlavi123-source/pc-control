'use strict';

const $ = (id) => document.getElementById(id);

$('ver').textContent = 'v' + chrome.runtime.getManifest().version;

function render(s) {
  const conn = $('conn');
  conn.className = 'row';
  let text;
  if (!s) {
    text = 'Фоновый скрипт не отвечает';
    conn.classList.add('bad');
  } else if (s.tabCount === 0) {
    text = 'Откройте любой поддерживаемый сервис';
    conn.classList.add('warn');
  } else if (s.wsState === 'connected') {
    text = 'Подключено к PC Control';
    conn.classList.add('ok');
  } else if (s.wsState === 'connecting') {
    text = 'Подключение к PC Control…';
    conn.classList.add('warn');
  } else {
    text = 'PC Control не найден — запущен ли сервер? ' + (s.lastError ? '(' + s.lastError + ')' : '');
    conn.classList.add('bad');
  }
  $('connText').textContent = text;

  const tr = $('track');
  tr.textContent = '';
  if (s && s.active && s.active.title) {
    const head = document.createElement('div');
    head.className = 'track-head';
    const b = document.createElement('b');
    b.textContent = (s.active.status === 'playing' ? '▶ ' : '❚❚ ') + s.active.title;
    const pill = document.createElement('span');
    pill.className = 'svc-pill';
    pill.style.background = s.active.serviceColor || '#ff0033';
    if (s.active.service === 'yandex-music' || s.active.service === 'tidal') pill.style.color = '#111';
    pill.textContent = s.active.serviceName || 'Media';
    head.append(b, pill);
    const a = document.createElement('span');
    a.className = 'muted';
    a.textContent = s.active.artist || '';
    tr.append(head, a);
  } else {
    const m = document.createElement('span');
    m.className = 'muted';
    m.textContent = s && s.tabCount > 0 ? 'Ожидание воспроизведения…' : 'Нет активного плеера';
    tr.append(m);
  }

  const list = $('tabList');
  list.textContent = '';
  if (s && Array.isArray(s.tabs) && s.tabs.length > 1) {
    list.style.display = 'grid';
    for (const tab of s.tabs) {
      const btn = document.createElement('button');
      btn.className = 'tab-item' + (tab.active ? ' active' : '');
      const dot = document.createElement('span');
      dot.className = 'tab-dot';
      dot.style.background = tab.serviceColor || '#888';
      const ttl = document.createElement('span');
      ttl.className = 'tab-title';
      ttl.textContent = (tab.status === 'playing' ? '▶ ' : '') + tab.serviceName + ': ' + tab.title;
      btn.append(dot, ttl);
      btn.addEventListener('click', () => {
        chrome.runtime.sendMessage({ type: 'select-tab', tabId: tab.tabId }).then(refresh);
      });
      list.append(btn);
    }
  } else {
    list.style.display = 'none';
  }

  if (s && document.activeElement !== $('port')) $('port').value = s.port;
}

function refresh() {
  chrome.runtime.sendMessage({ type: 'popup-status' }).then(render).catch(() => render(null));
}

chrome.permissions.contains({ origins: ['https://*/*', 'http://*/*'] }).then((has) => {
  $('allSites').checked = !!has;
}).catch(() => {});

$('allSites').addEventListener('change', async (ev) => {
  const want = ev.target.checked;
  try {
    if (want) {
      const granted = await chrome.permissions.request({ origins: ['https://*/*', 'http://*/*'] });
      ev.target.checked = !!granted;
    } else {
      await chrome.permissions.remove({ origins: ['https://*/*', 'http://*/*'] });
    }
    await chrome.runtime.sendMessage({ type: 'sync-universal' });
  } catch (e) {
    ev.target.checked = !want;
  }
});

$('injectCur').addEventListener('click', async () => {
  const btn = $('injectCur');
  btn.disabled = true;
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id) return;
    const res = await chrome.runtime.sendMessage({ type: 'inject-tab', tabId: tab.id });
    btn.textContent = res && res.ok ? 'Готово' : 'Нельзя';
    setTimeout(() => { btn.textContent = 'Подключить'; btn.disabled = false; refresh(); }, 1000);
  } catch (e) {
    btn.disabled = false;
  }
});

$('save').addEventListener('click', async () => {
  const p = Number($('port').value);
  if (!Number.isInteger(p) || p < 1024 || p > 65535) {
    $('port').focus();
    return;
  }
  await chrome.storage.local.set({ port: p });
  setTimeout(refresh, 600);
});
$('retry').addEventListener('click', () => {
  chrome.runtime.sendMessage({ type: 'reconnect' }).finally(() => setTimeout(refresh, 800));
});
$('openYtm').addEventListener('click', () => chrome.tabs.create({ url: 'https://music.youtube.com/' }));
$('openSpotify').addEventListener('click', () => chrome.tabs.create({ url: 'https://open.spotify.com/' }));
$('openYandex').addEventListener('click', () => chrome.tabs.create({ url: 'https://music.yandex.ru/' }));

refresh();
setInterval(refresh, 1500);
