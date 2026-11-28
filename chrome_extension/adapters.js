// PC Control — Media: адаптеры стриминговых сервисов (world: MAIN).
// Регистрирует фабрику адаптеров до загрузки page.js. Каждый адаптер знает,
// как читать состояние плеера и выполнять команды на своём сервисе,
// опираясь на mediaSession + нативный API страницы + DOM-селекторы (EN/RU) + <audio>/<video>.
(() => {
  'use strict';
  if (window.__pccMediaAdaptersFactory) return;

  const REPEAT_ALL_WORDS = [' all', 'все', 'всі', 'усі', 'alle', 'todo', 'tout', 'wszystk', 'context', 'playlist', 'плейлист', 'список'];
  const REPEAT_ONE_WORDS = [' one', 'один', 'одн', 'eins', ' uno', ' un ', 'jeden', 'jedn', 'track', 'song', 'трек', 'песн', '1'];

  function createAdapters(ctx) {
    const {
      $, $$, clean, sleep, waitFor, parseTime, formatTime, safeUrl,
      click, setNativeRangeValue, clickBarRatio, sendKey,
      callMs, getMsMeta, getMsPosition, getMsPlaybackState, getMsHandlers,
      findActiveMedia, runsText, thumbOf, dataOf, attrText,
    } = ctx;

    // Общий помощник чтения/управления базовым плеером через mediaSession + <audio>/<video>
    function genericTimes(mediaEl) {
      const msPos = getMsPosition();
      let pos = 0;
      let dur = 0;
      if (mediaEl) {
        if (isFinite(mediaEl.currentTime) && mediaEl.currentTime >= 0) pos = mediaEl.currentTime;
        if (isFinite(mediaEl.duration) && mediaEl.duration > 0) dur = mediaEl.duration;
      }
      if (msPos && msPos.duration > 0) {
        if (dur <= 0 || Math.abs(msPos.duration - dur) > 1) dur = msPos.duration;
        if (pos <= 0 || !mediaEl) pos = msPos.position;
      }
      return {
        position: isFinite(pos) && pos >= 0 ? pos : 0,
        duration: isFinite(dur) && dur > 0 && dur < 86400 * 7 ? dur : 0,
      };
    }

    function genericVolume(mediaEl) {
      if (mediaEl && typeof mediaEl.volume === 'number' && isFinite(mediaEl.volume)) {
        return { volume: Math.round(mediaEl.volume * 100), muted: !!mediaEl.muted, volume_ok: true };
      }
      return { volume: 100, muted: false, volume_ok: false };
    }

    function genericSetVolume(mediaEl, pct, mute) {
      if (!mediaEl) return null;
      if (pct !== null && pct !== undefined) {
        const v = Math.max(0, Math.min(100, Math.round(pct)));
        mediaEl.volume = v / 100;
        if (v > 0 && mediaEl.muted && mute !== true) mediaEl.muted = false;
      }
      if (mute === true) mediaEl.muted = true;
      if (mute === false) mediaEl.muted = false;
      return { volume: Math.round(mediaEl.volume * 100), muted: !!mediaEl.muted };
    }

    function genericStatus(mediaEl) {
      const msState = getMsPlaybackState();
      if (mediaEl) {
        if (!mediaEl.paused && !mediaEl.ended && mediaEl.readyState >= 1) return 'playing';
        if (mediaEl.ended) return 'ended';
        if (mediaEl.currentSrc || mediaEl.src || mediaEl.readyState >= 1) return 'paused';
      }
      if (msState === 'playing') return 'playing';
      if (msState === 'paused') return 'paused';
      return 'idle';
    }

    function inferRepeatFromButton(btn) {
      if (!btn) return null;
      const ariaChecked = (btn.getAttribute('aria-checked') || '').toLowerCase();
      if (ariaChecked === 'mixed') return 'one';
      const stateAttr = (btn.getAttribute('data-state') || btn.getAttribute('data-repeat') || '').toLowerCase();
      if (stateAttr === 'one' || stateAttr === 'track' || stateAttr === 'single') return 'one';
      if (stateAttr === 'all' || stateAttr === 'context' || stateAttr === 'playlist') return 'all';
      if (stateAttr === 'off' || stateAttr === 'none') return 'none';
      const cls = String(btn.className || '').toLowerCase();
      if (/\bm-one\b|\brepeat-one\b|\brepeat_one\b/.test(cls)) return 'one';
      if (/\bm-all\b|\brepeat-all\b|\brepeat_all\b/.test(cls)) return 'all';
      const host = btn.closest('[aria-label],[title]') || btn;
      const lbl = ' ' + clean(attrText(btn) + ' ' + attrText(host)).toLowerCase();
      const pressed = btn.getAttribute('aria-pressed');
      if (pressed === 'false' || ariaChecked === 'false') {
        // Некоторые сервисы пишут «Включить повтор одного трека» в aria-label, когда кнопка выключена
        if (ariaChecked === 'false') return 'none';
      }
      if (REPEAT_ONE_WORDS.some((k) => lbl.includes(k))) return 'one';
      if (REPEAT_ALL_WORDS.some((k) => lbl.includes(k))) return 'all';
      if (ariaChecked === 'true' || pressed === 'true') return 'all';
      return 'none';
    }

    function inferToggleActive(btn) {
      if (!btn) return null;
      const ac = btn.getAttribute('aria-checked');
      if (ac === 'true') return true;
      if (ac === 'false') return false;
      const ap = btn.getAttribute('aria-pressed');
      if (ap === 'true') return true;
      if (ap === 'false') return false;
      const cls = String(btn.className || '').toLowerCase();
      if (/\b(active|selected|on|m-shuffling|sc-button-selected|is-active|enabled)\b/.test(cls)) return true;
      return false;
    }

    async function cycleRepeat(getMode, clickBtn, target) {
      for (let i = 0; i < 4; i++) {
        if (getMode() === target) return true;
        if (!clickBtn()) return false;
        await sleep(280);
      }
      return getMode() === target;
    }

    function readBgImage(el) {
      if (!el) return '';
      try {
        const bg = (el.style && el.style.backgroundImage) || getComputedStyle(el).backgroundImage || '';
        const m = bg.match(/url\(["']?([^"')]+)["']?\)/i);
        return m ? safeUrl(m[1]) : '';
      } catch (e) {
        return '';
      }
    }

    // =========================================================================
    // 1. YouTube Music (полная поддержка: очередь, Redux store, громкость, добавление)
    // =========================================================================
    const YouTubeMusicAdapter = (() => {
      const api = () => document.getElementById('movie_player');
      const video = () => $('video');
      const playerBar = () => $('ytmusic-player-bar');
      const appEl = () => $('ytmusic-app');
      const queueEl = () => $('ytmusic-player-queue#queue') || $('#queue') || $('ytmusic-player-queue');
      const volumeSlider = () => $('#volume-slider', playerBar()) || $('#volume-slider');

      function newControls() {
        const host = $('.ytmusicPlayerControlsHost') || $('[class*="PlayerControlsHost"]');
        const btns = host ? $$('button', host) : [];
        return btns.length >= 5 ? { shuffle: btns[0], prev: btns[1], play: btns[2], next: btns[3], repeat: btns[4] } : null;
      }

      function button(name) {
        const nc = newControls();
        if (nc && nc[name]) return nc[name];
        const bar = playerBar();
        const sel = {
          shuffle: '.shuffle',
          prev: '.previous-button',
          play: '#play-pause-button',
          next: '.next-button',
          repeat: '.repeat',
          like: 'ytmusic-like-button-renderer .like button, ytmusic-like-button-renderer #button-shape-like button',
        }[name];
        return (sel && $(sel, bar)) || null;
      }

      function adShowing() {
        const p = api();
        return !!(p && p.classList && (p.classList.contains('ad-showing') || p.classList.contains('ad-interrupting')));
      }

      function store() {
        try {
          const q = queueEl();
          return (q && q.queue && q.queue.store && q.queue.store.store) || null;
        } catch (e) {
          return null;
        }
      }

      function status() {
        let s = null;
        try {
          const p = api();
          s = p && p.getPlayerState ? p.getPlayerState() : null;
        } catch (e) {}
        if (s === 1 || s === 3) return 'playing';
        if (s === 2) return 'paused';
        if (s === 0) return 'ended';
        const v = video();
        if (v && (v.currentSrc || v.src)) return v.paused ? 'paused' : 'playing';
        return 'idle';
      }

      function times() {
        const p = api();
        let pos = 0;
        let dur = 0;
        try {
          pos = p.getCurrentTime();
          dur = p.getDuration();
        } catch (e) {
          const v = video();
          if (v) {
            pos = v.currentTime;
            dur = v.duration;
          }
        }
        let best = isFinite(dur) && dur > 0 ? dur : 0;
        const consider = (d) => {
          if (isFinite(d) && d > best && d < 86400 && !adShowing()) best = d;
        };
        try {
          const pb = $('#progress-bar', playerBar());
          if (pb) consider(Number(pb.getAttribute('aria-valuemax') || pb.max));
        } catch (e) {}
        try {
          const ti = clean(($('.time-info', playerBar()) || {}).textContent);
          const m = ti.match(/\/\s*((?:\d+:)?\d+:\d{2})/);
          if (m) consider(parseTime(m[1]));
        } catch (e) {}
        return { position: isFinite(pos) ? pos : 0, duration: best };
      }

      function volume() {
        const p = api();
        try {
          const s = volumeSlider();
          const sv = s ? Number(s.value) : NaN;
          return { volume: Math.round(isFinite(sv) ? sv : p.getVolume()), muted: !!p.isMuted(), volume_ok: true };
        } catch (e) {
          const v = video();
          return v ? { volume: Math.round(v.volume * 100), muted: v.muted, volume_ok: true } : { volume: 100, muted: false, volume_ok: false };
        }
      }

      function meta() {
        let vd = {};
        try {
          vd = api().getVideoData() || {};
        } catch (e) {}
        const md = getMsMeta();
        const bar = playerBar();
        let thumb = md.thumbnail;
        if (!thumb) {
          const img = $('img.image', bar) || $('.thumbnail-image-wrapper img', bar);
          thumb = img ? safeUrl(img.src) : '';
        }
        return {
          title: clean(md.title || vd.title || ($('.title', bar) || {}).textContent),
          artist: clean(md.artist || vd.author),
          album: clean(md.album),
          thumbnail: thumb,
          video_id: vd.video_id || new URLSearchParams(location.search).get('v') || '',
          playlist_id: new URLSearchParams(location.search).get('list') || '',
        };
      }

      function repeatMode() {
        let m = null;
        try {
          const bar = playerBar();
          m = bar && (bar.repeatMode || (bar.__data && bar.__data.repeatMode));
        } catch (e) {}
        if (!m) {
          try {
            m = store().getState().queue.repeatMode;
          } catch (e) {}
        }
        if (typeof m === 'string' && m) {
          m = m.toUpperCase();
          return m === 'ONE' ? 'one' : m === 'ALL' ? 'all' : 'none';
        }
        return inferRepeatFromButton(button('repeat'));
      }

      function shuffleMode() {
        try {
          const st = store().getState().queue;
          if (typeof st.shuffleEnabled === 'boolean') return st.shuffleEnabled;
        } catch (e) {}
        const btn = button('shuffle');
        return btn ? inferToggleActive(btn) : null;
      }

      function likedState() {
        const btn = button('like');
        if (!btn) return null;
        const ap = btn.getAttribute('aria-pressed');
        return ap === 'true' ? true : ap === 'false' ? false : null;
      }

      function queueItemEls() {
        const q = queueEl();
        if (!q) return [];
        return $$('#contents > ytmusic-player-queue-item, #contents > ytmusic-playlist-panel-video-wrapper-renderer', q)
          .map((el) =>
            el.tagName.toLowerCase() === 'ytmusic-player-queue-item'
              ? el
              : $('#primary-renderer > ytmusic-player-queue-item', el) || $('ytmusic-player-queue-item', el)
          )
          .filter(Boolean);
      }

      function rendererOf(it) {
        if (!it) return { r: null, selected: false };
        if (it.playlistPanelVideoRenderer) return { r: it.playlistPanelVideoRenderer, selected: !!it.playlistPanelVideoRenderer.selected };
        const w = it.playlistPanelVideoWrapperRenderer;
        if (!w) return { r: null, selected: false };
        const prim = w.primaryRenderer && w.primaryRenderer.playlistPanelVideoRenderer;
        if (prim && prim.selected) return { r: prim, selected: true };
        for (const c of w.counterpart || []) {
          const cr = c && c.counterpartRenderer && c.counterpartRenderer.playlistPanelVideoRenderer;
          if (cr && cr.selected) return { r: cr, selected: true };
        }
        return { r: prim, selected: false };
      }

      function byline(r) {
        return clean((runsText(r.shortBylineText) || runsText(r.longBylineText)).split('•')[0]);
      }

      function readQueue() {
        const out = [];
        let cur = -1;
        let items = null;
        try {
          items = store().getState().queue.items;
        } catch (e) {}
        if (Array.isArray(items) && items.length) {
          for (const it of items.slice(0, 500)) {
            const { r, selected } = rendererOf(it);
            if (!r) continue;
            if (selected) cur = out.length;
            out.push({
              title: runsText(r.title),
              artist: byline(r),
              duration: runsText(r.lengthText),
              thumbnail: safeUrl(thumbOf(r.thumbnail)),
              video_id: r.videoId || '',
            });
          }
          if (out.length) return { items: out, cur };
        }
        queueItemEls().slice(0, 500).forEach((el, i) => {
          const d = dataOf(el) || {};
          if (el.hasAttribute('selected') || d.selected) cur = i;
          out.push({
            title: runsText(d.title) || clean(($('.song-title', el) || {}).textContent),
            artist: (d.shortBylineText && byline(d)) || clean(($('.byline', el) || {}).textContent).split('•')[0].trim(),
            duration: runsText(d.lengthText) || clean(($('.duration', el) || {}).textContent),
            thumbnail: safeUrl(thumbOf(d.thumbnail) || (($('img', el) || {}).src || '')),
            video_id: d.videoId || '',
          });
        });
        return { items: out, cur };
      }

      function queueSourceName() {
        try {
          const st = store().getState().queue;
          const h = st.header || st.playlistHeader;
          const r = h && (h.musicQueueHeaderRenderer || h);
          const t = r && (runsText(r.subtitle) || runsText(r.title));
          if (t) return t;
        } catch (e) {}
        return '';
      }

      function setVolume(pct, mute) {
        const p = api();
        if (!p || !p.setVolume) throw new Error('Плеер YouTube Music не найден');
        if (pct !== null && pct !== undefined) {
          const v = Math.max(0, Math.min(100, Math.round(pct)));
          const slider = volumeSlider();
          let viaSlider = false;
          if (slider) {
            try {
              slider.value = v;
              slider.dispatchEvent(new Event('change', { bubbles: true }));
              viaSlider = true;
            } catch (e) {}
          }
          if (!viaSlider) p.setVolume(v);
          if (v > 0 && p.isMuted && p.isMuted() && mute !== true) p.unMute();
        }
        if (mute === true) p.mute();
        if (mute === false) p.unMute();
        return volume();
      }

      function findQueueItem(index, videoId, title, strict) {
        const els = queueItemEls();
        if (videoId) {
          const byId = els.find((el) => (dataOf(el) || {}).videoId === videoId);
          if (byId) return byId;
        }
        if (title) {
          const t = clean(title).toLowerCase();
          const byTitle = els.find((el) => clean(($('.song-title', el) || {}).textContent).toLowerCase() === t);
          if (byTitle) return byTitle;
        }
        if (strict && (videoId || title)) return null;
        return els[index] || null;
      }

      async function playQueueItem(cmd) {
        const el = findQueueItem(cmd.index, cmd.video_id, cmd.title);
        if (!el) throw new Error('Трек не найден в очереди YouTube Music (откройте плеер на странице)');
        const target = $('ytmusic-play-button-renderer', el) || $('.song-info', el) || el;
        target.click();
        const vid = cmd.video_id || (dataOf(el) || {}).videoId;
        if (vid) await waitFor(() => meta().video_id === vid, 2500);
        return {};
      }

      const MENU = {
        remove: {
          test: (d) => !!(d && d.serviceEndpoint && d.serviceEndpoint.removeFromQueueEndpoint),
          words: ['remove from queue', 'удалить из очереди', 'вилучити з черги', 'видалити з черги'],
        },
        next: {
          test: (d) => {
            const e = d && d.serviceEndpoint && d.serviceEndpoint.queueAddEndpoint;
            return !!(e && e.queueInsertPosition === 'INSERT_AFTER_CURRENT_VIDEO');
          },
          words: ['play next', 'включить следующим', 'воспроизвести следующим', 'відтворити наступним', 'слухати наступним'],
        },
      };

      function storeItems() {
        try {
          const items = store().getState().queue.items;
          return Array.isArray(items) ? items : [];
        } catch (e) {
          return [];
        }
      }

      function itemIds(it) {
        const ids = new Set();
        if (!it) return ids;
        const add = (r) => r && r.videoId && ids.add(r.videoId);
        add(it.playlistPanelVideoRenderer);
        const w = it.playlistPanelVideoWrapperRenderer;
        if (w) {
          add(w.primaryRenderer && w.primaryRenderer.playlistPanelVideoRenderer);
          for (const c of w.counterpart || []) add(c && c.counterpartRenderer && c.counterpartRenderer.playlistPanelVideoRenderer);
        }
        return ids;
      }

      function storeIndexOf(cmd) {
        const items = storeItems();
        if (cmd.video_id) {
          const i = items.findIndex((it) => itemIds(it).has(cmd.video_id));
          if (i >= 0) return i;
        }
        const idx = Number(cmd.index);
        if (Number.isInteger(idx) && idx >= 0 && idx < items.length) {
          const r = rendererOf(items[idx]).r;
          const want = clean(cmd.title).toLowerCase();
          if (r && (!want || clean(runsText(r.title)).toLowerCase() === want)) return idx;
        }
        return -1;
      }

      const selectedIndex = (items) => items.findIndex((it) => rendererOf(it).selected);

      function dispatchQueue(action) {
        const q = queueEl();
        if (!q || typeof q.dispatch !== 'function') return false;
        try {
          q.dispatch(action);
          return true;
        } catch (e) {
          return false;
        }
      }

      async function removeViaStore(cmd) {
        const items = storeItems();
        const i = storeIndexOf(cmd);
        if (i < 0 || i === selectedIndex(items)) return false;
        const before = items.length;
        if (!dispatchQueue({ type: 'REMOVE_ITEM', payload: i })) return false;
        await waitFor(() => storeItems().length === before - 1, 1000);
        return true;
      }

      async function playNextViaStore(cmd) {
        const items = storeItems();
        const from = storeIndexOf(cmd);
        const cur = selectedIndex(items);
        if (from < 0 || cur < 0 || from === cur) return false;
        const ids = itemIds(items[from]);
        const isNext = () => {
          const now = storeItems();
          const c = selectedIndex(now);
          return c >= 0 && [...itemIds(now[c + 1])].some((x) => ids.has(x));
        };
        if (isNext()) return true;
        if (!dispatchQueue({ type: 'MOVE_ITEM', payload: { fromIndex: from, toIndex: from > cur ? cur + 1 : cur } })) return false;
        return waitFor(isNext, 1000);
      }

      async function queueMenu(cmd, kind) {
        if (kind === 'remove' && (await removeViaStore(cmd))) return { via: 'store' };
        if (kind === 'next' && (await playNextViaStore(cmd))) return { via: 'store' };
        const el = findQueueItem(cmd.index, cmd.video_id, cmd.title, true);
        if (!el) throw new Error('Трек не найден в очереди YouTube Music');
        const menuBtn = $('ytmusic-menu-renderer yt-button-shape button', el) || $('ytmusic-menu-renderer #button button', el) || $('ytmusic-menu-renderer button', el) || $('ytmusic-menu-renderer tp-yt-paper-icon-button', el);
        if (!menuBtn) throw new Error('Меню трека не найдено');
        menuBtn.click();
        const spec = MENU[kind];
        let item = null;
        await waitFor(() => {
          const items = $$('ytmusic-menu-popup-renderer ytmusic-menu-service-item-renderer, ytmusic-menu-popup-renderer ytmusic-menu-navigation-item-renderer, ytmusic-menu-popup-renderer ytmusic-toggle-menu-service-item-renderer')
            .filter((it) => it.offsetParent !== null && it.getClientRects().length > 0);
          item = items.find((it) => spec.test(dataOf(it))) || items.find((it) => spec.words.some((w) => clean(it.textContent).toLowerCase().includes(w)));
          return !!item;
        }, 1500);
        if (!item) {
          document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
          menuBtn.click();
          throw new Error('Пункт меню не найден');
        }
        const clicked = clean(item.textContent);
        ($('tp-yt-paper-item', item) || item).click();
        await sleep(250);
        return { clicked };
      }

      async function addByVideoId(videoId, position) {
        const app = appEl();
        const q = queueEl();
        const st = store();
        if (!app || !app.networkManager || !q || !st || typeof q.dispatch !== 'function') throw new Error('Очередь YouTube Music недоступна');
        const state = st.getState().queue;
        const insert = position === 'end' ? 'INSERT_AT_END' : 'INSERT_AFTER_CURRENT_VIDEO';
        const res = await app.networkManager.fetch('/music/get_queue', {
          queueContextParams: state.queueContextParams,
          queueInsertPosition: insert,
          videoIds: [videoId],
        });
        const datas = res && Array.isArray(res.queueDatas) ? res.queueDatas : [];
        const items = datas.map((d) => d && d.content).filter(Boolean);
        if (!items.length) throw new Error('YouTube Music не вернул трек');
        const curIdx = (state.items || []).findIndex((it) => rendererOf(it).selected);
        q.dispatch({
          type: 'ADD_ITEMS',
          payload: {
            nextQueueItemId: state.nextQueueItemId,
            index: insert === 'INSERT_AT_END' ? (state.items || []).length : Math.max(0, curIdx) + 1,
            items,
            shuffleEnabled: false,
            shouldAssignIds: true,
          },
        });
        return true;
      }

      async function addTrack(cmd) {
        const vid = String(cmd.video_id || '');
        if (!/^[A-Za-z0-9_-]{6,20}$/.test(vid)) throw new Error('Некорректный идентификатор трека');
        let added = false;
        try {
          added = await addByVideoId(vid, cmd.position);
        } catch (e) {
          if (!cmd.play) throw e;
        }
        if (cmd.play) {
          if (added) {
            await sleep(300);
            if (!(callMs('nexttrack') || click(button('next')))) throw new Error('Не удалось переключить трек');
            await waitFor(() => meta().video_id === vid, 3000);
          } else {
            location.assign('/watch?v=' + encodeURIComponent(vid));
          }
        }
        return {};
      }

      function diag() {
        const bar = playerBar();
        const describe = (el) => (el ? { tag: el.tagName.toLowerCase(), cls: String(el.className || '').slice(0, 80), label: attrText(el), pressed: el.getAttribute('aria-pressed') } : null);
        let storeRepeat = null;
        try {
          storeRepeat = store().getState().queue.repeatMode;
        } catch (e) {}
        return {
          service: 'youtube-music',
          new_controls: !!newControls(),
          repeat_button: describe(button('repeat')),
          shuffle_button: describe(button('shuffle')),
          bar_repeat_prop: bar ? String(bar.repeatMode || (bar.__data && bar.__data.repeatMode) || '') : null,
          store_repeat: storeRepeat,
          store_ok: !!store(),
          ms_handlers: getMsHandlers(),
          ad: adShowing(),
          bar_buttons: $$('button, tp-yt-paper-icon-button, yt-icon-button', bar).slice(0, 25).map(describe),
        };
      }

      return {
        id: 'youtube-music',
        name: 'YouTube Music',
        color: '#ff0033',
        priority: 100,
        capabilities: { queue: true, queue_edit: true, add_track: true, repeat: true, shuffle: true, volume: true, seek: true, like: true },
        match: (host) => host === 'music.youtube.com',
        getState() {
          const q = readQueue();
          return Object.assign(
            {
              status: status(),
              ad: adShowing(),
              repeat: repeatMode(),
              shuffle: shuffleMode(),
              liked: likedState(),
              queue_current_index: q.cur,
              queue_len: q.items.length,
              queue_source: queueSourceName(),
              queue: q.items,
            },
            meta(),
            times(),
            volume()
          );
        },
        async execute(cmd) {
          switch (cmd.action) {
            case 'play':
              if (!(callMs('play') || (status() !== 'playing' && click(button('play'))))) api().playVideo();
              return {};
            case 'pause':
              if (!(callMs('pause') || (status() === 'playing' && click(button('play'))))) api().pauseVideo();
              return {};
            case 'playpause':
            case 'play_pause':
              if (status() === 'playing') {
                if (!(callMs('pause') || click(button('play')))) api().pauseVideo();
              } else if (!(callMs('play') || click(button('play')))) api().playVideo();
              return {};
            case 'stop':
              if (!(callMs('pause') || click(button('play')))) api().pauseVideo();
              return {};
            case 'next':
              if (!(callMs('nexttrack') || click(button('next')))) api().nextVideo();
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || click(button('prev')))) api().previousVideo();
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                const p = api();
                if (p && p.seekTo) p.seekTo(pos, true);
                else if (video()) video().currentTime = pos;
              }
              return {};
            }
            case 'volume': {
              const v = setVolume(cmd.percent, cmd.mute);
              return { percent: v.volume, muted: v.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              if (!(await cycleRepeat(repeatMode, () => click(button('repeat')), target))) {
                throw new Error('Не удалось переключить повтор в YouTube Music');
              }
              return { repeat: target };
            }
            case 'shuffle':
              if (!click(button('shuffle'))) throw new Error('Кнопка «Перемешать» не найдена');
              await sleep(300);
              return {};
            case 'like':
              if (!click(button('like'))) throw new Error('Кнопка «Нравится» не найдена');
              await sleep(200);
              return { liked: likedState() };
            case 'queue_play':
              return playQueueItem(cmd);
            case 'queue_remove':
              return queueMenu(cmd, 'remove');
            case 'queue_play_next':
              return queueMenu(cmd, 'next');
            case 'add':
              return addTrack(cmd);
            case 'diag':
              return diag();
            default:
              throw new Error('Неизвестная команда: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 2. YouTube (обычный YouTube: плеер, плейлисты, Shorts, лайк, повтор)
    // =========================================================================
    const YouTubeAdapter = (() => {
      const api = () => document.getElementById('movie_player');
      const mainVideo = () => $('video.html5-main-video') || findActiveMedia();
      const onWatchPage = () => /^\/(watch|shorts|live)/.test(location.pathname);

      function adShowing() {
        const p = api();
        return !!(p && p.classList && (p.classList.contains('ad-showing') || p.classList.contains('ad-interrupting')));
      }

      function isLive() {
        const badge = $('.ytp-live-badge');
        if (badge && badge.offsetParent !== null && !badge.disabled) return true;
        try {
          const d = api() && api().getVideoData && api().getVideoData();
          if (d && d.isLive) return true;
        } catch (e) {}
        return false;
      }

      function status() {
        const v = mainVideo();
        // На главной странице YouTube не перехватываем фоновый беззвучный превью-ролик
        if (!onWatchPage() && (!v || v.muted || v.paused)) return 'idle';
        let s = null;
        try {
          const p = api();
          s = p && p.getPlayerState ? p.getPlayerState() : null;
        } catch (e) {}
        if (s === 1 || s === 3) return 'playing';
        if (s === 2) return 'paused';
        if (s === 0) return 'ended';
        return genericStatus(v);
      }

      function meta() {
        let vd = {};
        try {
          vd = (api() && api().getVideoData && api().getVideoData()) || {};
        } catch (e) {}
        const md = getMsMeta();
        const vid = vd.video_id || new URLSearchParams(location.search).get('v') || '';
        const titleDom = clean(($('h1.ytd-watch-metadata yt-formatted-string, h1.ytd-video-primary-info-renderer') || {}).textContent);
        const authorDom = clean(($('#owner #channel-name a, ytd-channel-name a') || {}).textContent);
        const thumb = md.thumbnail || (vid ? `https://i.ytimg.com/vi/${encodeURIComponent(vid)}/hqdefault.jpg` : '');
        return {
          title: clean(md.title || vd.title || titleDom),
          artist: clean(md.artist || vd.author || authorDom),
          album: clean(md.album),
          thumbnail: safeUrl(thumb),
          video_id: vid,
          playlist_id: new URLSearchParams(location.search).get('list') || '',
        };
      }

      function readQueue() {
        const panel = $('ytd-playlist-panel-renderer#playlist');
        if (!panel || panel.hidden) return { items: [], cur: -1, source: '' };
        const rows = $$('ytd-playlist-panel-video-renderer', panel).slice(0, 200);
        const items = [];
        let cur = -1;
        rows.forEach((el, i) => {
          if (el.hasAttribute('selected')) cur = i;
          const a = $('a#wc-endpoint', el);
          let vid = '';
          try {
            if (a && a.href) vid = new URL(a.href, location.origin).searchParams.get('v') || '';
          } catch (e) {}
          items.push({
            title: clean(($('#video-title', el) || {}).textContent),
            artist: clean(($('#byline', el) || {}).textContent),
            duration: clean(($('ytd-thumbnail-overlay-time-status-renderer, .badge-shape-wiz__text', el) || {}).textContent),
            thumbnail: safeUrl(($('img', el) || {}).src || (vid ? `https://i.ytimg.com/vi/${vid}/default.jpg` : '')),
            video_id: vid,
          });
        });
        const src = clean(($('.header h3 a, .header h3 yt-formatted-string', panel) || {}).textContent);
        return { items, cur, source: src };
      }

      function repeatMode() {
        const v = mainVideo();
        if (v && v.loop) return 'one';
        const btn = $('ytd-playlist-panel-renderer button[aria-label*="Повтор" i], ytd-playlist-panel-renderer button[aria-label*="Loop" i]');
        return btn ? inferRepeatFromButton(btn) : 'none';
      }

      function shuffleBtn() {
        return $('ytd-playlist-panel-renderer button[aria-label*="Перемеш" i], ytd-playlist-panel-renderer button[aria-label*="Shuffle" i]');
      }

      function likeBtn() {
        return $('like-button-view-model button, ytd-toggle-button-renderer button[aria-label*="нравится" i], ytd-toggle-button-renderer button[aria-label*="like this video" i]');
      }

      return {
        id: 'youtube',
        name: 'YouTube',
        color: '#ff0000',
        priority: 70,
        capabilities: { queue: true, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: true },
        match: (host) => host === 'www.youtube.com' || host === 'm.youtube.com',
        getState() {
          const st = status();
          if (st === 'idle') return { status: 'idle', title: '' };
          const p = api();
          const v = mainVideo();
          let pos = 0;
          let dur = 0;
          try {
            pos = p.getCurrentTime();
            dur = p.getDuration();
          } catch (e) {
            const t = genericTimes(v);
            pos = t.position;
            dur = t.duration;
          }
          let vol = genericVolume(v);
          try {
            if (p && p.getVolume) vol = { volume: Math.round(p.getVolume()), muted: !!p.isMuted(), volume_ok: true };
          } catch (e) {}
          const q = readQueue();
          const lb = likeBtn();
          return Object.assign(
            {
              status: st,
              ad: adShowing(),
              is_live: isLive(),
              repeat: repeatMode(),
              shuffle: shuffleBtn() ? inferToggleActive(shuffleBtn()) : false,
              liked: lb ? inferToggleActive(lb) : null,
              position: isFinite(pos) ? pos : 0,
              duration: isFinite(dur) && dur > 0 ? dur : 0,
              queue_current_index: q.cur,
              queue_len: q.items.length,
              queue_source: q.source || (q.items.length ? 'YouTube' : ''),
              queue: q.items,
            },
            meta(),
            vol
          );
        },
        async execute(cmd) {
          const p = api();
          const v = mainVideo();
          switch (cmd.action) {
            case 'play':
              if (!(callMs('play') || (p && p.playVideo && (p.playVideo(), true)))) if (v) v.play();
              return {};
            case 'pause':
            case 'stop':
              if (!(callMs('pause') || (p && p.pauseVideo && (p.pauseVideo(), true)))) if (v) v.pause();
              return {};
            case 'playpause':
            case 'play_pause':
              if (status() === 'playing') {
                if (!(callMs('pause') || click($('.ytp-play-button')))) if (p && p.pauseVideo) p.pauseVideo(); else if (v) v.pause();
              } else {
                if (!(callMs('play') || click($('.ytp-play-button')))) if (p && p.playVideo) p.playVideo(); else if (v) v.play();
              }
              return {};
            case 'next':
              if (!(callMs('nexttrack') || click($('.ytp-next-button')))) {
                if (p && p.nextVideo) p.nextVideo();
                else throw new Error('Следующее видео недоступно');
              }
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || click($('.ytp-prev-button')))) {
                if (p && p.previousVideo) p.previousVideo();
                else history.back();
              }
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                if (p && p.seekTo) p.seekTo(pos, true);
                else if (v) v.currentTime = pos;
              }
              return {};
            }
            case 'volume': {
              if (p && p.setVolume) {
                if (cmd.percent !== null && cmd.percent !== undefined) {
                  const nv = Math.max(0, Math.min(100, Math.round(cmd.percent)));
                  p.setVolume(nv);
                  if (nv > 0 && p.isMuted && p.isMuted() && cmd.mute !== true) p.unMute();
                }
                if (cmd.mute === true) p.mute();
                if (cmd.mute === false) p.unMute();
                return { percent: Math.round(p.getVolume()), muted: !!p.isMuted() };
              }
              const gv = genericSetVolume(v, cmd.percent, cmd.mute);
              if (!gv) throw new Error('Видеоплеер YouTube не найден');
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              if (v) v.loop = target === 'one';
              return { repeat: target === 'one' ? 'one' : 'none' };
            }
            case 'shuffle':
              if (!click(shuffleBtn())) throw new Error('Перемешивание доступно только в плейлисте YouTube');
              return {};
            case 'like':
              if (!click(likeBtn())) throw new Error('Кнопка «Нравится» не найдена');
              return {};
            case 'queue_play': {
              const rows = $$('ytd-playlist-panel-renderer#playlist ytd-playlist-panel-video-renderer');
              let el = null;
              if (cmd.video_id) el = rows.find((r) => ($('a#wc-endpoint', r) || {}).href?.includes('v=' + cmd.video_id));
              if (!el && Number.isInteger(Number(cmd.index))) el = rows[Number(cmd.index)];
              if (!el) throw new Error('Видео не найдено в плейлисте YouTube');
              click($('a#wc-endpoint', el) || el);
              return {};
            }
            case 'diag':
              return { service: 'youtube', on_watch: onWatchPage(), has_api: !!p, has_video: !!v, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается на YouTube: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 3. Spotify Web Player (open.spotify.com)
    // =========================================================================
    const SpotifyAdapter = (() => {
      const btnPlay = () => $('[data-testid="control-button-playpause"]');
      const btnNext = () => $('[data-testid="control-button-skip-forward"]');
      const btnPrev = () => $('[data-testid="control-button-skip-back"]');
      const btnShuffle = () => $('[data-testid="control-button-shuffle"]');
      const btnRepeat = () => $('[data-testid="control-button-repeat"]');
      const btnMute = () => $('[data-testid="volume-bar-toggle-mute-button"]');
      const btnLike = () =>
        $('[data-testid="now-playing-widget"] [data-testid="add-button"]') ||
        $('[data-testid="control-button-heart"]') ||
        $('[data-testid="now-playing-widget"] button[aria-checked]');
      const volInput = () => $('[data-testid="volume-bar"] input[type="range"]');
      const volBar = () => $('[data-testid="volume-bar"] [data-testid="progress-bar"]');
      const progInput = () => $('[data-testid="playback-progressbar"] input[type="range"]');
      const progBar = () => $('[data-testid="playback-progressbar"] [data-testid="progress-bar"]');

      function status() {
        const bp = btnPlay();
        if (bp) {
          const lbl = attrText(bp).toLowerCase();
          if (lbl.includes('pause') || lbl.includes('пауза') || lbl.includes('приостанов')) return 'playing';
          if (lbl.includes('play') || lbl.includes('воспроизв') || lbl.includes('играть') || lbl.includes('слушать')) return 'paused';
        }
        return genericStatus(findActiveMedia());
      }

      function meta() {
        const md = getMsMeta();
        const titleEl = $('[data-testid="context-item-link"]') || $('[data-testid="now-playing-widget"] a[data-testid="context-item-link"]');
        const artistEls = $$('[data-testid="context-item-info-subtitles"] a, [data-testid="context-item-info-artist"]');
        const img = $('[data-testid="cover-art-image"], [data-testid="now-playing-widget"] img');
        const domArtists = artistEls.map((a) => clean(a.textContent)).filter(Boolean).join(', ');
        return {
          title: clean(md.title || (titleEl && titleEl.textContent)),
          artist: clean(md.artist || domArtists),
          album: clean(md.album),
          thumbnail: safeUrl(md.thumbnail || (img && img.src)),
        };
      }

      function times() {
        const posEl = $('[data-testid="playback-position"]');
        const durEl = $('[data-testid="playback-duration"]');
        const pi = progInput();
        let pos = posEl ? parseTime(posEl.textContent) : 0;
        let dur = durEl ? parseTime(durEl.textContent) : 0;
        if (pi) {
          const max = Number(pi.max);
          const val = Number(pi.value);
          // Spotify хранит value/max в миллисекундах
          if (isFinite(max) && max > 0) {
            const scale = max > 36000 ? 1000 : 1;
            if (dur <= 0) dur = max / scale;
            if (pos <= 0 && isFinite(val)) pos = val / scale;
          }
        }
        if (dur <= 0) {
          const gt = genericTimes(findActiveMedia());
          pos = pos || gt.position;
          dur = gt.duration;
        }
        return { position: pos, duration: dur };
      }

      function volume() {
        const vi = volInput();
        const mb = btnMute();
        const mutedLbl = mb ? attrText(mb).toLowerCase() : '';
        const isMutedByLbl = mutedLbl.includes('unmute') || mutedLbl.includes('включить звук') || mutedLbl.includes('увімкнути звук');
        if (vi) {
          const max = Number(vi.max) || 1;
          const val = Number(vi.value);
          if (isFinite(val)) {
            const pct = Math.round((val / max) * 100);
            return { volume: Math.max(0, Math.min(100, pct)), muted: isMutedByLbl || pct === 0, volume_ok: true };
          }
        }
        return genericVolume(findActiveMedia());
      }

      function repeatMode() {
        const rb = btnRepeat();
        if (!rb) return null;
        const ac = rb.getAttribute('aria-checked');
        if (ac === 'mixed') return 'one';
        if (ac === 'true') return 'all';
        if (ac === 'false') return 'none';
        return inferRepeatFromButton(rb);
      }

      function readQueue() {
        const root = $('[data-testid="queue-page"]') || $('main [aria-label*="Queue" i], main [aria-label*="Очеред" i]');
        if (!root) return { items: [], cur: -1 };
        const rows = $$('[data-testid="tracklist-row"]', root).slice(0, 150);
        const items = rows.map((row) => {
          const t = clean(($('[dir="auto"]', row) || {}).textContent);
          const artists = $$('a[href*="/artist/"]', row).map((a) => clean(a.textContent)).filter(Boolean).join(', ');
          const dur = clean(($('[data-testid="tracklist-row"] [style*="grid-column"], .main-trackList-rowDuration', row) || {}).textContent);
          const img = $('img', row);
          return { title: t, artist: artists, duration: /^\d+:\d{2}$/.test(dur) ? dur : '', thumbnail: safeUrl(img && img.src), video_id: '' };
        }).filter((x) => x.title);
        return { items, cur: items.length ? 0 : -1 };
      }

      return {
        id: 'spotify',
        name: 'Spotify',
        color: '#1db954',
        priority: 95,
        capabilities: { queue: true, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: true },
        match: (host) => host === 'open.spotify.com',
        getState() {
          const m = meta();
          const st = status();
          if (!m.title && st === 'idle') return { status: 'idle', title: '' };
          const q = readQueue();
          const sh = btnShuffle();
          const lb = btnLike();
          return Object.assign(
            {
              status: st,
              ad: false,
              repeat: repeatMode(),
              shuffle: sh ? inferToggleActive(sh) : null,
              liked: lb ? inferToggleActive(lb) : null,
              queue_current_index: q.cur,
              queue_len: q.items.length,
              queue_source: q.items.length ? 'Spotify' : '',
              queue: q.items,
            },
            m,
            times(),
            volume()
          );
        },
        async execute(cmd) {
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (status() !== 'playing') {
                if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play();
              }
              return {};
            case 'pause':
            case 'stop':
              if (status() === 'playing') {
                if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause();
              }
              return {};
            case 'playpause':
            case 'play_pause':
              if (status() === 'playing') {
                if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause();
              } else {
                if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play();
              }
              return {};
            case 'next':
              if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в Spotify не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в Spotify не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              const t = times();
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                const pi = progInput();
                let done = false;
                if (pi && Number(pi.max) > 0) {
                  const scale = Number(pi.max) > 36000 ? 1000 : 1;
                  done = setNativeRangeValue(pi, Math.round(pos * scale));
                }
                if (!done && t.duration > 0) done = clickBarRatio(progBar(), pos / t.duration);
                if (!done && mediaEl) mediaEl.currentTime = pos;
              }
              return {};
            }
            case 'volume': {
              if (cmd.mute === true && !volume().muted) click(btnMute());
              if (cmd.mute === false && volume().muted) click(btnMute());
              if (cmd.percent !== null && cmd.percent !== undefined) {
                const pct = Math.max(0, Math.min(100, Math.round(cmd.percent)));
                const vi = volInput();
                let done = false;
                if (vi) {
                  const max = Number(vi.max) || 1;
                  done = setNativeRangeValue(vi, (pct / 100) * max);
                }
                if (!done) done = clickBarRatio(volBar(), pct / 100);
                if (!done) genericSetVolume(mediaEl, pct, cmd.mute);
                if (pct > 0 && volume().muted && cmd.mute !== true) click(btnMute());
              }
              await sleep(100);
              const v = volume();
              return { percent: v.volume, muted: v.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              if (!(await cycleRepeat(repeatMode, () => click(btnRepeat()), target))) {
                throw new Error('Не удалось переключить повтор в Spotify');
              }
              return { repeat: target };
            }
            case 'shuffle':
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в Spotify не найдена');
              await sleep(200);
              return {};
            case 'like':
              if (!click(btnLike())) throw new Error('Кнопка «Нравится» в Spotify не найдена');
              await sleep(200);
              return { liked: btnLike() ? inferToggleActive(btnLike()) : null };
            case 'queue_play': {
              const rows = $$('[data-testid="queue-page"] [data-testid="tracklist-row"]');
              const el = rows[Number(cmd.index)];
              if (!el) throw new Error('Трек не найден в очереди Spotify');
              click($('button[data-testid="play-button"]', el) || el);
              return {};
            }
            case 'diag':
              return { service: 'spotify', has_play: !!btnPlay(), has_vol: !!volInput(), has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в Spotify: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 4. Яндекс Музыка (externalAPI классической версии + новый React UI)
    // =========================================================================
    const YandexMusicAdapter = (() => {
      const extApi = () => (window.externalAPI && typeof window.externalAPI.getCurrentTrack === 'function' ? window.externalAPI : null);

      function findBtn(patterns) {
        const root = $('[class*="PlayerBarDesktop"], [class*="PlayerBar_"], .player-controls, footer') || document;
        for (const p of patterns) {
          const el = $(p, root);
          if (el) return el;
        }
        return null;
      }

      const btnPlay = () => findBtn([
        'button[class*="PlayButton"]',
        '.player-controls__btn_play',
        'button[aria-label*="Пауза" i]',
        'button[aria-label*="Воспроизв" i]',
        'button[aria-label*="Pause" i]',
        'button[aria-label*="Play" i]',
      ]);
      const btnNext = () => findBtn([
        'button[aria-label*="Следующ" i]',
        'button[aria-label*="Next" i]',
        '.player-controls__btn_next',
      ]);
      const btnPrev = () => findBtn([
        'button[aria-label*="Предыдущ" i]',
        'button[aria-label*="Previous" i]',
        '.player-controls__btn_prev',
      ]);
      const btnRepeat = () => findBtn([
        'button[aria-label*="Повтор" i]',
        'button[aria-label*="Repeat" i]',
        '.player-controls__btn_repeat',
      ]);
      const btnShuffle = () => findBtn([
        'button[aria-label*="Перемеш" i]',
        'button[aria-label*="Случайн" i]',
        'button[aria-label*="Shuffle" i]',
        '.player-controls__btn_shuffle',
      ]);
      const btnLike = () => findBtn([
        'button[aria-label*="Нравится" i]',
        'button[aria-label*="Убрать из" i]',
        'button[aria-label*="Like" i]',
        '.d-like',
      ]);
      const btnMute = () => findBtn([
        'button[aria-label*="звук" i]',
        'button[aria-label*="mute" i]',
        '.volume__btn',
      ]);
      const volSlider = () => findBtn([
        '[class*="ChangeVolume"] input[type="range"]',
        '[class*="Volume"] input[type="range"]',
        'input[type="range"][aria-label*="громк" i]',
        'input[type="range"][aria-label*="volume" i]',
      ]);
      const progSlider = () => findBtn([
        '[class*="ChangeTimecode"] input[type="range"]',
        '[class*="Timecode"] input[type="range"]',
        'input[type="range"][aria-label*="время" i]',
        'input[type="range"][aria-label*="time" i]',
        'input[type="range"][aria-label*="позиц" i]',
      ]);

      function normalizeYandexCover(url) {
        if (!url) return '';
        let u = String(url);
        if (u.startsWith('//')) u = 'https:' + u;
        else if (!/^https?:\/\//i.test(u)) u = 'https://' + u;
        return safeUrl(u.replace(/%%/, '400x400'));
      }

      function status() {
        const ea = extApi();
        if (ea) {
          try {
            const tr = ea.getCurrentTrack();
            if (!tr) return 'idle';
            return ea.isPlaying() ? 'playing' : 'paused';
          } catch (e) {}
        }
        const bp = btnPlay();
        if (bp) {
          const lbl = attrText(bp).toLowerCase();
          if (lbl.includes('пауза') || lbl.includes('pause')) return 'playing';
          if (lbl.includes('воспроизв') || lbl.includes('play')) return 'paused';
        }
        return genericStatus(findActiveMedia());
      }

      function repeatMode() {
        const ea = extApi();
        if (ea && ea.getRepeat) {
          try {
            const r = ea.getRepeat();
            if (r === 1 || r === 'one') return 'one';
            if (r === true || r === 2 || r === 'all') return 'all';
            return 'none';
          } catch (e) {}
        }
        return inferRepeatFromButton(btnRepeat());
      }

      function shuffleMode() {
        const ea = extApi();
        if (ea && ea.getShuffle) {
          try {
            return !!ea.getShuffle();
          } catch (e) {}
        }
        const b = btnShuffle();
        return b ? inferToggleActive(b) : null;
      }

      function readQueue() {
        const ea = extApi();
        if (ea && ea.getTracksList) {
          try {
            const list = ea.getTracksList() || [];
            const cur = typeof ea.getTrackIndex === 'function' ? Number(ea.getTrackIndex()) : -1;
            const items = list.slice(0, 300).filter(Boolean).map((tr) => ({
              title: clean(tr.title),
              artist: (tr.artists || []).map((a) => clean(a && a.title)).filter(Boolean).join(', '),
              duration: formatTime(tr.duration),
              thumbnail: normalizeYandexCover(tr.cover),
              video_id: '',
            }));
            const src = ea.getSourceInfo ? clean((ea.getSourceInfo() || {}).title) : '';
            return { items, cur: isFinite(cur) ? cur : -1, source: src };
          } catch (e) {}
        }
        return { items: [], cur: -1, source: '' };
      }

      function volume() {
        const ea = extApi();
        if (ea && ea.getVolume) {
          try {
            const v = Number(ea.getVolume());
            if (isFinite(v)) {
              const pct = Math.round(v <= 1 ? v * 100 : v);
              return { volume: Math.max(0, Math.min(100, pct)), muted: pct === 0, volume_ok: true };
            }
          } catch (e) {}
        }
        const vs = volSlider();
        if (vs) {
          const max = Number(vs.max) || 1;
          const val = Number(vs.value);
          if (isFinite(val)) {
            const pct = Math.round((val / max) * 100);
            return { volume: Math.max(0, Math.min(100, pct)), muted: pct === 0, volume_ok: true };
          }
        }
        return genericVolume(findActiveMedia());
      }

      return {
        id: 'yandex-music',
        name: 'Яндекс Музыка',
        color: '#ffcc00',
        priority: 95,
        capabilities: { queue: true, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: true },
        match: (host) => /^(next\.)?music\.yandex\.(ru|com|by|kz)$/.test(host),
        getState() {
          const ea = extApi();
          const md = getMsMeta();
          const mediaEl = findActiveMedia();
          let title = md.title;
          let artist = md.artist;
          let album = md.album;
          let thumbnail = md.thumbnail;
          let pos = 0;
          let dur = 0;
          let liked = null;

          if (ea) {
            try {
              const tr = ea.getCurrentTrack();
              if (tr) {
                title = clean(tr.title || title);
                artist = clean((tr.artists || []).map((a) => a.title).filter(Boolean).join(', ') || artist);
                album = clean((tr.album && tr.album.title) || album);
                thumbnail = normalizeYandexCover(tr.cover) || thumbnail;
                liked = typeof tr.liked === 'boolean' ? tr.liked : liked;
              }
              const pr = ea.getProgress && ea.getProgress();
              if (pr) {
                pos = Number(pr.position) || 0;
                dur = Number(pr.duration) || 0;
              }
            } catch (e) {}
          }
          if (!title) {
            const tEl = $('[class*="PlayerBarDesktop"] [class*="Meta_title"], [class*="PlayerBar_"] a[href*="/track/"], .track__title');
            const aEl = $('[class*="PlayerBarDesktop"] [class*="Meta_artists"], [class*="PlayerBar_"] a[href*="/artist/"], .track__artists');
            const img = $('[class*="PlayerBarDesktop"] img, .entity-cover__image');
            title = clean((tEl && tEl.textContent) || '');
            artist = clean((aEl && aEl.textContent) || artist);
            thumbnail = safeUrl(thumbnail || (img && img.src));
          }
          if (dur <= 0) {
            const gt = genericTimes(mediaEl);
            pos = pos || gt.position;
            dur = gt.duration;
            const ps = progSlider();
            if (dur <= 0 && ps && Number(ps.max) > 0) {
              dur = Number(ps.max);
              pos = Number(ps.value) || pos;
            }
          }
          const st = status();
          if (!title && st === 'idle') return { status: 'idle', title: '' };
          const q = readQueue();
          if (liked === null && btnLike()) liked = inferToggleActive(btnLike());
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist,
              album,
              thumbnail,
              position: pos,
              duration: dur,
              repeat: repeatMode(),
              shuffle: shuffleMode(),
              liked,
              queue_current_index: q.cur,
              queue_len: q.items.length,
              queue_source: q.source || (q.items.length ? 'Яндекс Музыка' : ''),
              queue: q.items,
            },
            volume()
          );
        },
        async execute(cmd) {
          const ea = extApi();
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (ea && ea.togglePause) { if (!ea.isPlaying()) ea.togglePause(false); return {}; }
              if (status() !== 'playing') {
                if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play();
              }
              return {};
            case 'pause':
            case 'stop':
              if (ea && ea.togglePause) { if (ea.isPlaying()) ea.togglePause(true); return {}; }
              if (status() === 'playing') {
                if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause();
              }
              return {};
            case 'playpause':
            case 'play_pause':
              if (ea && ea.togglePause) { ea.togglePause(); return {}; }
              if (status() === 'playing') {
                if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause();
              } else {
                if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play();
              }
              return {};
            case 'next':
              if (ea && ea.next) { ea.next(); return {}; }
              if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в Яндекс Музыке не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (ea && ea.prev) { ea.prev(); return {}; }
              if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в Яндекс Музыке не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (ea && ea.setPosition) { ea.setPosition(pos); return {}; }
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                const ps = progSlider();
                if (!(ps && setNativeRangeValue(ps, pos))) {
                  if (mediaEl) mediaEl.currentTime = pos;
                }
              }
              return {};
            }
            case 'volume': {
              if (ea && ea.setVolume) {
                if (cmd.percent !== null && cmd.percent !== undefined) {
                  ea.setVolume(Math.max(0, Math.min(100, Math.round(cmd.percent))) / 100);
                }
                if (cmd.mute === true && ea.toggleMute && ea.getVolume() > 0) ea.toggleMute();
                if (cmd.mute === false && ea.toggleMute && ea.getVolume() === 0) ea.toggleMute();
                const v = volume();
                return { percent: v.volume, muted: v.muted };
              }
              if (cmd.mute === true && !volume().muted) click(btnMute());
              if (cmd.mute === false && volume().muted) click(btnMute());
              if (cmd.percent !== null && cmd.percent !== undefined) {
                const pct = Math.max(0, Math.min(100, Math.round(cmd.percent)));
                const vs = volSlider();
                let done = false;
                if (vs) done = setNativeRangeValue(vs, (pct / 100) * (Number(vs.max) || 1));
                if (!done) genericSetVolume(mediaEl, pct, cmd.mute);
              }
              const v = volume();
              return { percent: v.volume, muted: v.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              const toggle = () => (ea && ea.toggleRepeat ? (ea.toggleRepeat(), true) : click(btnRepeat()));
              if (!(await cycleRepeat(repeatMode, toggle, target))) {
                throw new Error('Не удалось переключить повтор в Яндекс Музыке');
              }
              return { repeat: target };
            }
            case 'shuffle':
              if (ea && ea.toggleShuffle) { ea.toggleShuffle(); return {}; }
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в Яндекс Музыке не найдена');
              return {};
            case 'like':
              if (ea && ea.toggleLike) { ea.toggleLike(); return {}; }
              if (!click(btnLike())) throw new Error('Кнопка «Нравится» в Яндекс Музыке не найдена');
              return {};
            case 'queue_play':
              if (ea && ea.play && Number.isInteger(Number(cmd.index))) {
                ea.play(Number(cmd.index));
                return {};
              }
              throw new Error('Переключение по очереди недоступно в этой версии Яндекс Музыки');
            case 'diag':
              return { service: 'yandex-music', has_external_api: !!ea, has_play: !!btnPlay(), has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в Яндекс Музыке: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 5. VK Музыка (vk.com / vk.ru / music.vk.com)
    // =========================================================================
    const VKMusicAdapter = (() => {
      function ap() {
        try {
          return typeof window.getAudioPlayer === 'function' ? window.getAudioPlayer() : null;
        } catch (e) {
          return null;
        }
      }

      const btnPlay = () => $('.top_audio_player_play, .audio_page_player_play, [data-testid="audio-player-play"], button[aria-label*="Воспроизв" i], button[aria-label*="Пауза" i]');
      const btnNext = () => $('.top_audio_player_next, .audio_page_player_next, [data-testid="audio-player-next"]');
      const btnPrev = () => $('.top_audio_player_prev, .audio_page_player_prev, [data-testid="audio-player-prev"]');
      const btnRepeat = () => $('.audio_page_player_repeat, [data-testid="audio-player-repeat"]');
      const btnShuffle = () => $('.audio_page_player_shuffle, [data-testid="audio-player-shuffle"]');

      function currentAudio() {
        const p = ap();
        if (!p || !p.getCurrentAudio) return null;
        try {
          return p.getCurrentAudio() || null;
        } catch (e) {
          return null;
        }
      }

      function parseVkTrack(a) {
        if (!a) return null;
        // Формат массива VK Audio: [id, owner_id, url, title, performer, duration, ...]
        if (Array.isArray(a)) {
          const thumb = typeof a[14] === 'string' ? a[14].split(',').pop() : '';
          return {
            title: clean(a[3]),
            artist: clean(a[4]),
            duration: Number(a[5]) || 0,
            thumbnail: safeUrl(thumb),
          };
        }
        return {
          title: clean(a.title),
          artist: clean(a.performer || a.artist),
          duration: Number(a.duration) || 0,
          thumbnail: safeUrl(a.coverUrl_p || a.coverUrl_s || a.thumb || ''),
        };
      }

      function readQueue() {
        const p = ap();
        if (!p || !p.getCurrentPlaylist) return { items: [], cur: -1, source: '' };
        try {
          const pl = p.getCurrentPlaylist();
          const list = pl && pl.getAudiosList ? pl.getAudiosList() : [];
          const curA = currentAudio();
          const curId = Array.isArray(curA) ? `${curA[1]}_${curA[0]}` : '';
          let cur = -1;
          const items = list.slice(0, 300).map((a, i) => {
            const parsed = parseVkTrack(a) || {};
            if (Array.isArray(a) && `${a[1]}_${a[0]}` === curId) cur = i;
            return {
              title: parsed.title || '',
              artist: parsed.artist || '',
              duration: formatTime(parsed.duration),
              thumbnail: parsed.thumbnail || '',
              video_id: '',
            };
          }).filter((x) => x.title);
          return { items, cur, source: clean(pl && pl.getTitle ? pl.getTitle() : '') };
        } catch (e) {
          return { items: [], cur: -1, source: '' };
        }
      }

      function status() {
        const p = ap();
        const cur = currentAudio();
        if (p && cur) {
          return p.isPlaying && p.isPlaying() ? 'playing' : 'paused';
        }
        const mediaEl = findActiveMedia();
        if (mediaEl && (!mediaEl.paused || mediaEl.currentTime > 0)) return genericStatus(mediaEl);
        const ms = getMsPlaybackState();
        if (ms === 'playing') return 'playing';
        return 'idle';
      }

      return {
        id: 'vk-music',
        name: 'VK Музыка',
        color: '#0077ff',
        priority: 90,
        capabilities: { queue: true, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: false },
        match: (host) => /^(www\.|m\.|music\.)?vk\.(com|ru)$/.test(host),
        getState() {
          const st = status();
          const p = ap();
          const cur = parseVkTrack(currentAudio());
          const md = getMsMeta();
          const mediaEl = findActiveMedia();
          const title = clean((cur && cur.title) || md.title || ($('.top_audio_player_title') || {}).textContent);
          if (st === 'idle' || !title) return { status: 'idle', title: '' };
          let dur = (cur && cur.duration) || 0;
          let pos = 0;
          if (p && p.getCurrentProgress && dur > 0) {
            try {
              const frac = Number(p.getCurrentProgress());
              if (isFinite(frac)) pos = frac <= 1 ? frac * dur : frac;
            } catch (e) {}
          }
          if (dur <= 0) {
            const gt = genericTimes(mediaEl);
            pos = pos || gt.position;
            dur = gt.duration;
          }
          let vol = genericVolume(mediaEl);
          if (p && p.getVolume) {
            try {
              vol = { volume: Math.round(Number(p.getVolume()) * 100), muted: !!(p.isMuted && p.isMuted()), volume_ok: true };
            } catch (e) {}
          }
          const rep = p && p.isRepeatCurrentAudio ? (p.isRepeatCurrentAudio() ? 'one' : 'none') : inferRepeatFromButton(btnRepeat());
          const sh = btnShuffle() ? inferToggleActive(btnShuffle()) : null;
          const q = readQueue();
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist: clean((cur && cur.artist) || md.artist),
              album: clean(md.album),
              thumbnail: safeUrl((cur && cur.thumbnail) || md.thumbnail),
              position: pos,
              duration: dur,
              repeat: rep,
              shuffle: sh,
              queue_current_index: q.cur,
              queue_len: q.items.length,
              queue_source: q.source || (q.items.length ? 'VK Музыка' : ''),
              queue: q.items,
            },
            vol
          );
        },
        async execute(cmd) {
          const p = ap();
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (p && p.play && currentAudio()) { p.play(); return {}; }
              if (!(callMs('play') || (status() !== 'playing' && click(btnPlay())))) if (mediaEl) mediaEl.play();
              return {};
            case 'pause':
            case 'stop':
              if (p && p.pause && currentAudio()) { p.pause(); return {}; }
              if (!(callMs('pause') || (status() === 'playing' && click(btnPlay())))) if (mediaEl) mediaEl.pause();
              return {};
            case 'playpause':
            case 'play_pause':
              if (status() === 'playing') {
                if (p && p.pause && currentAudio()) p.pause();
                else if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause();
              } else {
                if (p && p.play && currentAudio()) p.play();
                else if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play();
              }
              return {};
            case 'next':
              if (p && p.playNext && currentAudio()) { p.playNext(); return {}; }
              if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в VK не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (p && p.playPrev && currentAudio()) { p.playPrev(); return {}; }
              if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в VK не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              const cur = parseVkTrack(currentAudio());
              if (p && p.seek && cur && cur.duration > 0) {
                p.seek(Math.max(0, Math.min(1, pos / cur.duration)));
                return {};
              }
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                if (mediaEl) mediaEl.currentTime = pos;
              }
              return {};
            }
            case 'volume': {
              if (p && p.setVolume) {
                if (cmd.percent !== null && cmd.percent !== undefined) {
                  p.setVolume(Math.max(0, Math.min(100, Math.round(cmd.percent))) / 100);
                }
                if (cmd.mute === true && p.isMuted && !p.isMuted() && p.toggleMute) p.toggleMute();
                if (cmd.mute === false && p.isMuted && p.isMuted() && p.toggleMute) p.toggleMute();
                return { percent: Math.round(Number(p.getVolume()) * 100), muted: !!(p.isMuted && p.isMuted()) };
              }
              const gv = genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              if (!gv) throw new Error('Плеер VK не найден');
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat': {
              const wantOne = cmd.mode === 'one';
              if (p && p.isRepeatCurrentAudio && p.toggleRepeatCurrentAudio) {
                if (!!p.isRepeatCurrentAudio() !== wantOne) p.toggleRepeatCurrentAudio();
                return { repeat: p.isRepeatCurrentAudio() ? 'one' : 'none' };
              }
              if (click(btnRepeat())) return { repeat: wantOne ? 'one' : 'none' };
              throw new Error('Повтор в VK недоступен');
            }
            case 'shuffle':
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в VK не найдена');
              return {};
            case 'queue_play': {
              if (p && p.getCurrentPlaylist && p.play) {
                const list = p.getCurrentPlaylist().getAudiosList();
                const target = list && list[Number(cmd.index)];
                if (target) { p.play(target); return {}; }
              }
              throw new Error('Трек не найден в очереди VK');
            }
            case 'diag':
              return { service: 'vk-music', has_audio_player: !!p, has_track: !!currentAudio(), ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в VK: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 6. SoundCloud (soundcloud.com)
    // =========================================================================
    const SoundCloudAdapter = (() => {
      const btnPlay = () => $('.playControls__play');
      const btnNext = () => $('.playControls__next');
      const btnPrev = () => $('.playControls__prev');
      const btnShuffle = () => $('.shuffleControl');
      const btnRepeat = () => $('.repeatControl');
      const btnLike = () => $('.playbackSoundBadge__like');
      const btnMute = () => $('.volume__button');
      const volWrap = () => $('.volume__sliderWrapper');
      const volBg = () => $('.volume__sliderBackground');
      const progWrap = () => $('.playbackTimeline__progressWrapper');

      function status() {
        const bp = btnPlay();
        if (bp) return bp.classList.contains('playing') ? 'playing' : 'paused';
        return genericStatus(findActiveMedia());
      }

      function repeatMode() {
        const rb = btnRepeat();
        if (!rb) return null;
        if (rb.classList.contains('m-one')) return 'one';
        if (rb.classList.contains('m-all')) return 'all';
        return 'none';
      }

      function volume() {
        const vw = volWrap();
        const mb = btnMute();
        const muted = !!(mb && mb.classList.contains('muted'));
        if (vw) {
          const val = Number(vw.getAttribute('aria-valuenow'));
          if (isFinite(val)) return { volume: Math.round(val <= 1 ? val * 100 : val), muted, volume_ok: true };
        }
        return genericVolume(findActiveMedia());
      }

      function times() {
        const pw = progWrap();
        if (pw) {
          const pos = Number(pw.getAttribute('aria-valuenow'));
          const dur = Number(pw.getAttribute('aria-valuemax'));
          if (isFinite(dur) && dur > 0) return { position: isFinite(pos) ? pos : 0, duration: dur };
        }
        return genericTimes(findActiveMedia());
      }

      return {
        id: 'soundcloud',
        name: 'SoundCloud',
        color: '#ff5500',
        priority: 90,
        capabilities: { queue: false, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: true },
        match: (host) => host === 'soundcloud.com' || host === 'www.soundcloud.com',
        getState() {
          const md = getMsMeta();
          const title = clean(md.title || ($('.playbackSoundBadge__titleLink span:last-child, .playbackSoundBadge__titleLink') || {}).textContent);
          const artist = clean(md.artist || ($('.playbackSoundBadge__lightLink') || {}).textContent);
          const thumb = safeUrl(md.thumbnail || readBgImage($('.playbackSoundBadge__avatar .image__full, .playbackSoundBadge__avatar span[style*="background"]')));
          const st = status();
          if (!title && st === 'idle') return { status: 'idle', title: '' };
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist,
              album: clean(md.album),
              thumbnail: thumb,
              repeat: repeatMode(),
              shuffle: btnShuffle() ? btnShuffle().classList.contains('m-shuffling') : null,
              liked: btnLike() ? btnLike().classList.contains('sc-button-selected') : null,
              queue_current_index: -1,
              queue_len: 0,
              queue_source: '',
              queue: [],
            },
            times(),
            volume()
          );
        },
        async execute(cmd) {
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (status() !== 'playing') { if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play(); }
              return {};
            case 'pause':
            case 'stop':
              if (status() === 'playing') { if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause(); }
              return {};
            case 'playpause':
            case 'play_pause':
              if (status() === 'playing') { if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause(); }
              else { if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play(); }
              return {};
            case 'next':
              if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в SoundCloud не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в SoundCloud не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              const t = times();
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                if (!(t.duration > 0 && clickBarRatio(progWrap(), pos / t.duration))) {
                  if (mediaEl) mediaEl.currentTime = pos;
                }
              }
              return {};
            }
            case 'volume': {
              if (cmd.mute === true && !volume().muted) click(btnMute());
              if (cmd.mute === false && volume().muted) click(btnMute());
              if (cmd.percent !== null && cmd.percent !== undefined) {
                const pct = Math.max(0, Math.min(100, Math.round(cmd.percent)));
                const bg = volBg();
                let done = false;
                if (bg) {
                  // У SoundCloud вертикальный ползунок громкости
                  const r = bg.getBoundingClientRect();
                  if (r && r.height > 0) {
                    const y = r.bottom - r.height * (pct / 100);
                    const x = r.left + r.width / 2;
                    bg.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX: x, clientY: y }));
                    bg.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: x, clientY: y }));
                    done = true;
                  }
                }
                if (!done) genericSetVolume(mediaEl, pct, cmd.mute);
              }
              const v = volume();
              return { percent: v.volume, muted: v.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              if (!(await cycleRepeat(repeatMode, () => click(btnRepeat()), target))) {
                throw new Error('Не удалось переключить повтор в SoundCloud');
              }
              return { repeat: target };
            }
            case 'shuffle':
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в SoundCloud не найдена');
              return {};
            case 'like':
              if (!click(btnLike())) throw new Error('Кнопка «Нравится» в SoundCloud не найдена');
              return {};
            case 'diag':
              return { service: 'soundcloud', has_play: !!btnPlay(), has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в SoundCloud: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 7. Deezer (www.deezer.com)
    // =========================================================================
    const DeezerAdapter = (() => {
      const dz = () => (window.dzPlayer && window.dzPlayer.control ? window.dzPlayer : null);
      const btnPlay = () => $('[data-testid="play_button_play"], [data-testid="play_button_pause"]');
      const btnNext = () => $('[data-testid="next_track_button"]');
      const btnPrev = () => $('[data-testid="previous_track_button"]');
      const btnRepeat = () => $('[data-testid="repeat_button"]');
      const btnShuffle = () => $('[data-testid="shuffle_button"]');
      const btnLike = () => $('[data-testid="add_to_favorite_button_off"], [data-testid="add_to_favorite_button_on"]');

      function repeatMode() {
        const d = dz();
        if (d && d.getRepeat) {
          const r = Number(d.getRepeat());
          return r === 2 ? 'one' : r === 1 ? 'all' : 'none';
        }
        return inferRepeatFromButton(btnRepeat());
      }

      function readQueue() {
        const d = dz();
        if (!d || !d.getTrackList) return { items: [], cur: -1 };
        try {
          const list = d.getTrackList() || [];
          const cur = d.getIndexSong ? Number(d.getIndexSong()) : -1;
          const items = list.slice(0, 300).filter(Boolean).map((s) => ({
            title: clean(s.SNG_TITLE),
            artist: clean(s.ART_NAME),
            duration: formatTime(s.DURATION),
            thumbnail: s.ALB_PICTURE ? `https://e-cdns-images.dzcdn.net/images/cover/${s.ALB_PICTURE}/250x250-000000-80-0-0.jpg` : '',
            video_id: '',
          }));
          return { items, cur: isFinite(cur) ? cur : -1 };
        } catch (e) {
          return { items: [], cur: -1 };
        }
      }

      return {
        id: 'deezer',
        name: 'Deezer',
        color: '#a238ff',
        priority: 90,
        capabilities: { queue: true, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: true },
        match: (host) => host === 'www.deezer.com' || host === 'deezer.com',
        getState() {
          const d = dz();
          const md = getMsMeta();
          const mediaEl = findActiveMedia();
          const song = d && d.getCurrentSong ? d.getCurrentSong() : null;
          const title = clean((song && song.SNG_TITLE) || md.title || ($('[data-testid="item_title"]') || {}).textContent);
          const artist = clean((song && song.ART_NAME) || md.artist || ($('[data-testid="item_subtitle"]') || {}).textContent);
          const st = d ? (d.isPlaying() ? 'playing' : (song ? 'paused' : 'idle')) : ($('[data-testid="play_button_pause"]') ? 'playing' : genericStatus(mediaEl));
          if (!title && st === 'idle') return { status: 'idle', title: '' };
          const gt = genericTimes(mediaEl);
          const pos = d && d.getPosition ? Number(d.getPosition()) || gt.position : gt.position;
          const dur = d && d.getDuration ? Number(d.getDuration()) || gt.duration : gt.duration;
          const vol = d && d.getVolume
            ? { volume: Math.round(Number(d.getVolume()) * 100), muted: !!(d.isMuted && d.isMuted()), volume_ok: true }
            : genericVolume(mediaEl);
          const q = readQueue();
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist,
              album: clean((song && song.ALB_TITLE) || md.album),
              thumbnail: safeUrl(md.thumbnail || (song && song.ALB_PICTURE ? `https://e-cdns-images.dzcdn.net/images/cover/${song.ALB_PICTURE}/500x500-000000-80-0-0.jpg` : '')),
              position: pos,
              duration: dur,
              repeat: repeatMode(),
              shuffle: d && d.isShuffle ? !!d.isShuffle() : (btnShuffle() ? inferToggleActive(btnShuffle()) : null),
              liked: btnLike() ? btnLike().getAttribute('data-testid') === 'add_to_favorite_button_on' : null,
              queue_current_index: q.cur,
              queue_len: q.items.length,
              queue_source: q.items.length ? 'Deezer' : '',
              queue: q.items,
            },
            vol
          );
        },
        async execute(cmd) {
          const d = dz();
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (d) d.control.play(); else if (!(callMs('play') || click($('[data-testid="play_button_play"]')))) if (mediaEl) mediaEl.play();
              return {};
            case 'pause':
            case 'stop':
              if (d) d.control.pause(); else if (!(callMs('pause') || click($('[data-testid="play_button_pause"]')))) if (mediaEl) mediaEl.pause();
              return {};
            case 'playpause':
            case 'play_pause':
              if (d) { if (d.isPlaying()) d.control.pause(); else d.control.play(); return {}; }
              if (!click(btnPlay())) if (mediaEl) { if (mediaEl.paused) mediaEl.play(); else mediaEl.pause(); }
              return {};
            case 'next':
              if (d) d.control.nextSong(); else if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в Deezer не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (d) d.control.prevSong(); else if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в Deezer не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              const dur = d && d.getDuration ? Number(d.getDuration()) : genericTimes(mediaEl).duration;
              if (d && d.control.seek && dur > 0) d.control.seek(Math.max(0, Math.min(1, pos / dur)));
              else if (!callMs('seekto', { seekTime: pos, fastSeek: false })) if (mediaEl) mediaEl.currentTime = pos;
              return {};
            }
            case 'volume': {
              if (d) {
                if (cmd.percent !== null && cmd.percent !== undefined) d.control.setVolume(Math.max(0, Math.min(100, Math.round(cmd.percent))) / 100);
                if (cmd.mute === true) d.control.setMute(true);
                if (cmd.mute === false) d.control.setMute(false);
                return { percent: Math.round(Number(d.getVolume()) * 100), muted: !!d.isMuted() };
              }
              const gv = genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              if (!gv) throw new Error('Плеер Deezer не найден');
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              if (d && d.control.setRepeat) {
                d.control.setRepeat(target === 'one' ? 2 : target === 'all' ? 1 : 0);
                return { repeat: target };
              }
              await cycleRepeat(repeatMode, () => click(btnRepeat()), target);
              return { repeat: repeatMode() || target };
            }
            case 'shuffle':
              if (d && d.control.setShuffle) { d.control.setShuffle(!d.isShuffle()); return {}; }
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в Deezer не найдена');
              return {};
            case 'like':
              if (!click(btnLike())) throw new Error('Кнопка «Нравится» в Deezer не найдена');
              return {};
            case 'queue_play':
              if (d && d.control.playTrackAtIndex && Number.isInteger(Number(cmd.index))) {
                d.control.playTrackAtIndex(Number(cmd.index));
                return {};
              }
              throw new Error('Очередь Deezer недоступна');
            case 'diag':
              return { service: 'deezer', has_dz: !!d, has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в Deezer: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 8. Apple Music (music.apple.com — MusicKit JS API)
    // =========================================================================
    const AppleMusicAdapter = (() => {
      function mk() {
        try {
          return window.MusicKit && window.MusicKit.getInstance ? window.MusicKit.getInstance() : null;
        } catch (e) {
          return null;
        }
      }

      function artUrl(art) {
        if (!art || !art.url) return '';
        return safeUrl(String(art.url).replace('{w}', '400').replace('{h}', '400'));
      }

      return {
        id: 'apple-music',
        name: 'Apple Music',
        color: '#fa243c',
        priority: 90,
        capabilities: { queue: true, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: false },
        match: (host) => host === 'music.apple.com',
        getState() {
          const inst = mk();
          const md = getMsMeta();
          const mediaEl = findActiveMedia();
          const item = inst && inst.nowPlayingItem;
          const attrs = (item && item.attributes) || {};
          const title = clean(attrs.name || md.title);
          const artist = clean(attrs.artistName || md.artist);
          const album = clean(attrs.albumName || md.album);
          const st = inst ? (inst.isPlaying ? 'playing' : (item ? 'paused' : 'idle')) : genericStatus(mediaEl);
          if (!title && st === 'idle') return { status: 'idle', title: '' };
          const gt = genericTimes(mediaEl);
          const pos = inst && isFinite(inst.currentPlaybackTime) ? inst.currentPlaybackTime : gt.position;
          const dur = inst && isFinite(inst.currentPlaybackDuration) && inst.currentPlaybackDuration > 0 ? inst.currentPlaybackDuration : gt.duration;
          const vol = inst && isFinite(inst.volume)
            ? { volume: Math.round(inst.volume * 100), muted: inst.volume === 0, volume_ok: true }
            : genericVolume(mediaEl);
          const rep = inst ? (inst.repeatMode === 1 ? 'one' : inst.repeatMode === 2 ? 'all' : 'none') : null;
          const sh = inst ? inst.shuffleMode === 1 : null;
          const qItems = [];
          let cur = -1;
          try {
            if (inst && inst.queue && Array.isArray(inst.queue.items)) {
              cur = Number(inst.queue.position);
              inst.queue.items.slice(0, 200).forEach((it) => {
                const a = (it && it.attributes) || {};
                qItems.push({
                  title: clean(a.name),
                  artist: clean(a.artistName),
                  duration: formatTime((a.durationInMillis || 0) / 1000),
                  thumbnail: artUrl(a.artwork),
                  video_id: '',
                });
              });
            }
          } catch (e) {}
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist,
              album,
              thumbnail: safeUrl(artUrl(attrs.artwork) || md.thumbnail),
              position: pos,
              duration: dur,
              repeat: rep,
              shuffle: sh,
              queue_current_index: isFinite(cur) ? cur : -1,
              queue_len: qItems.length,
              queue_source: qItems.length ? 'Apple Music' : '',
              queue: qItems,
            },
            vol
          );
        },
        async execute(cmd) {
          const inst = mk();
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (inst) await inst.play(); else if (!callMs('play') && mediaEl) mediaEl.play();
              return {};
            case 'pause':
            case 'stop':
              if (inst) inst.pause(); else if (!callMs('pause') && mediaEl) mediaEl.pause();
              return {};
            case 'playpause':
            case 'play_pause':
              if (inst) { if (inst.isPlaying) inst.pause(); else await inst.play(); return {}; }
              if (genericStatus(mediaEl) === 'playing') { if (!callMs('pause') && mediaEl) mediaEl.pause(); }
              else { if (!callMs('play') && mediaEl) mediaEl.play(); }
              return {};
            case 'next':
              if (inst) await inst.skipToNextItem(); else if (!callMs('nexttrack')) throw new Error('Не удалось переключить трек в Apple Music');
              return {};
            case 'prev':
            case 'previous':
              if (inst) await inst.skipToPreviousItem(); else if (!callMs('previoustrack')) throw new Error('Не удалось вернуть трек в Apple Music');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (inst && inst.seekToTime) await inst.seekToTime(pos);
              else if (!callMs('seekto', { seekTime: pos, fastSeek: false }) && mediaEl) mediaEl.currentTime = pos;
              return {};
            }
            case 'volume': {
              if (inst) {
                if (cmd.mute === true) inst.volume = 0;
                else if (cmd.percent !== null && cmd.percent !== undefined) inst.volume = Math.max(0, Math.min(100, Math.round(cmd.percent))) / 100;
                else if (cmd.mute === false && inst.volume === 0) inst.volume = 0.5;
                return { percent: Math.round(inst.volume * 100), muted: inst.volume === 0 };
              }
              const gv = genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              if (!gv) throw new Error('Плеер Apple Music не найден');
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              if (inst) {
                inst.repeatMode = target === 'one' ? 1 : target === 'all' ? 2 : 0;
                return { repeat: target };
              }
              throw new Error('Повтор недоступен в Apple Music');
            }
            case 'shuffle':
              if (inst) { inst.shuffleMode = inst.shuffleMode === 1 ? 0 : 1; return {}; }
              throw new Error('Перемешивание недоступно в Apple Music');
            case 'queue_play':
              if (inst && inst.changeToMediaAtIndex && Number.isInteger(Number(cmd.index))) {
                await inst.changeToMediaAtIndex(Number(cmd.index));
                return {};
              }
              throw new Error('Очередь Apple Music недоступна');
            case 'diag':
              return { service: 'apple-music', has_musickit: !!inst, has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в Apple Music: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 9. Tidal (listen.tidal.com)
    // =========================================================================
    const TidalAdapter = (() => {
      const btnPlay = () => $('[data-test="play"], [data-test="pause"]');
      const btnNext = () => $('[data-test="next"]');
      const btnPrev = () => $('[data-test="previous"]');
      const btnRepeat = () => $('[data-test="repeat"]');
      const btnShuffle = () => $('[data-test="shuffle"]');
      const btnMute = () => $('[data-test="volume"]');
      const volInput = () => $('[data-test="volume-slider"] input[type="range"], input[aria-label*="Volume" i]');

      function status() {
        if ($('[data-test="pause"]')) return 'playing';
        if ($('[data-test="play"]')) return 'paused';
        return genericStatus(findActiveMedia());
      }

      return {
        id: 'tidal',
        name: 'Tidal',
        color: '#00ffff',
        priority: 85,
        capabilities: { queue: false, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: false },
        match: (host) => host === 'listen.tidal.com',
        getState() {
          const md = getMsMeta();
          const mediaEl = findActiveMedia();
          const title = clean(md.title || ($('[data-test="footer-track-title"]') || {}).textContent);
          const artist = clean(md.artist || ($('[data-test="grid-item-detail-text-title-active"], [data-test="footer-artist"]') || {}).textContent);
          const st = status();
          if (!title && st === 'idle') return { status: 'idle', title: '' };
          const curEl = $('[data-test="current-time"]');
          const durEl = $('[data-test="duration-time"]');
          const gt = genericTimes(mediaEl);
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist,
              album: clean(md.album),
              thumbnail: md.thumbnail,
              position: (curEl && parseTime(curEl.textContent)) || gt.position,
              duration: (durEl && parseTime(durEl.textContent)) || gt.duration,
              repeat: inferRepeatFromButton(btnRepeat()),
              shuffle: btnShuffle() ? inferToggleActive(btnShuffle()) : null,
              queue_current_index: -1,
              queue_len: 0,
              queue_source: '',
              queue: [],
            },
            genericVolume(mediaEl)
          );
        },
        async execute(cmd) {
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (status() !== 'playing') { if (!(callMs('play') || click($('[data-test="play"]')))) if (mediaEl) mediaEl.play(); }
              return {};
            case 'pause':
            case 'stop':
              if (status() === 'playing') { if (!(callMs('pause') || click($('[data-test="pause"]')))) if (mediaEl) mediaEl.pause(); }
              return {};
            case 'playpause':
            case 'play_pause':
              if (!click(btnPlay())) if (mediaEl) { if (mediaEl.paused) mediaEl.play(); else mediaEl.pause(); }
              return {};
            case 'next':
              if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в Tidal не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в Tidal не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (!callMs('seekto', { seekTime: pos, fastSeek: false }) && mediaEl) mediaEl.currentTime = pos;
              return {};
            }
            case 'volume': {
              const vi = volInput();
              if (cmd.percent !== null && cmd.percent !== undefined && vi) {
                setNativeRangeValue(vi, (Math.max(0, Math.min(100, Math.round(cmd.percent))) / 100) * (Number(vi.max) || 100));
              } else {
                genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              }
              if (cmd.mute === true || cmd.mute === false) click(btnMute());
              const v = genericVolume(mediaEl);
              return { percent: v.volume, muted: v.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              await cycleRepeat(() => inferRepeatFromButton(btnRepeat()), () => click(btnRepeat()), target);
              return { repeat: inferRepeatFromButton(btnRepeat()) || target };
            }
            case 'shuffle':
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в Tidal не найдена');
              return {};
            case 'diag':
              return { service: 'tidal', has_play: !!btnPlay(), has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в Tidal: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 10. Amazon Music (music.amazon.*)
    // =========================================================================
    const AmazonMusicAdapter = (() => {
      const transport = () => $('#transport, music-horizontal-item, [id*="transport"]') || document;
      const btnPlay = () => $('music-button[icon-name="play"], music-button[icon-name="pause"], [aria-label="Play"], [aria-label="Pause"]', transport());
      const btnNext = () => $('music-button[icon-name="next"], [aria-label="Next"], [aria-label*="Next" i]', transport());
      const btnPrev = () => $('music-button[icon-name="previous"], [aria-label="Previous"], [aria-label*="Previous" i]', transport());
      const btnRepeat = () => $('music-button[icon-name*="repeat"], [aria-label*="Repeat" i]', transport());
      const btnShuffle = () => $('music-button[icon-name*="shuffle"], [aria-label*="Shuffle" i]', transport());

      function status() {
        if ($('music-button[icon-name="pause"], [aria-label="Pause"]', transport())) return 'playing';
        if ($('music-button[icon-name="play"], [aria-label="Play"]', transport())) return 'paused';
        return genericStatus(findActiveMedia());
      }

      return {
        id: 'amazon-music',
        name: 'Amazon Music',
        color: '#25d1da',
        priority: 85,
        capabilities: { queue: false, queue_edit: false, add_track: false, repeat: true, shuffle: true, volume: true, seek: true, like: false },
        match: (host) => /^music\.amazon\./.test(host),
        getState() {
          const md = getMsMeta();
          const mediaEl = findActiveMedia();
          const st = status();
          if (!md.title && st === 'idle') return { status: 'idle', title: '' };
          return Object.assign(
            {
              status: st,
              ad: false,
              title: md.title,
              artist: md.artist,
              album: md.album,
              thumbnail: md.thumbnail,
              repeat: inferRepeatFromButton(btnRepeat()),
              shuffle: btnShuffle() ? inferToggleActive(btnShuffle()) : null,
              queue_current_index: -1,
              queue_len: 0,
              queue_source: '',
              queue: [],
            },
            genericTimes(mediaEl),
            genericVolume(mediaEl)
          );
        },
        async execute(cmd) {
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (status() !== 'playing') { if (!(callMs('play') || click(btnPlay()))) if (mediaEl) mediaEl.play(); }
              return {};
            case 'pause':
            case 'stop':
              if (status() === 'playing') { if (!(callMs('pause') || click(btnPlay()))) if (mediaEl) mediaEl.pause(); }
              return {};
            case 'playpause':
            case 'play_pause':
              if (!(status() === 'playing' ? callMs('pause') : callMs('play'))) {
                if (!click(btnPlay()) && mediaEl) { if (mediaEl.paused) mediaEl.play(); else mediaEl.pause(); }
              }
              return {};
            case 'next':
              if (!(callMs('nexttrack') || click(btnNext()))) throw new Error('Кнопка «Далее» в Amazon Music не найдена');
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || click(btnPrev()))) throw new Error('Кнопка «Назад» в Amazon Music не найдена');
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (!callMs('seekto', { seekTime: pos, fastSeek: false }) && mediaEl) mediaEl.currentTime = pos;
              return {};
            }
            case 'volume': {
              const gv = genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              if (!gv) throw new Error('Плеер Amazon Music не найден');
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat': {
              const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
              await cycleRepeat(() => inferRepeatFromButton(btnRepeat()), () => click(btnRepeat()), target);
              return { repeat: inferRepeatFromButton(btnRepeat()) || target };
            }
            case 'shuffle':
              if (!click(btnShuffle())) throw new Error('Кнопка «Перемешать» в Amazon Music не найдена');
              return {};
            case 'diag':
              return { service: 'amazon-music', has_play: !!btnPlay(), has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается в Amazon Music: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 11. Twitch (www.twitch.tv — стримы и VOD)
    // =========================================================================
    const TwitchAdapter = (() => {
      const btnPlay = () => $('[data-a-target="player-play-pause-button"]');
      const btnMute = () => $('[data-a-target="player-mute-unmute-button"]');
      const volInput = () => $('[data-a-target="player-volume-slider"]');

      return {
        id: 'twitch',
        name: 'Twitch',
        color: '#9146ff',
        priority: 65,
        capabilities: { queue: false, queue_edit: false, add_track: false, repeat: false, shuffle: false, volume: true, seek: true, like: false },
        match: (host) => host === 'www.twitch.tv' || host === 'twitch.tv',
        getState() {
          const v = $('video') || findActiveMedia();
          if (!v || (!v.currentSrc && !v.src)) return { status: 'idle', title: '' };
          const st = v.paused ? 'paused' : 'playing';
          const md = getMsMeta();
          const channel = clean(($('h1.tw-title, [data-a-target="user-channel-header-item"] h1, a[data-a-target="stream-game-link"]') || {}).textContent);
          const streamTitle = clean(($('[data-a-target="stream-title"]') || {}).textContent);
          const avatar = $('img.tw-image-avatar');
          const title = clean(streamTitle || md.title || document.title.replace(/\s*-\s*Twitch\s*$/i, ''));
          if (!title) return { status: 'idle', title: '' };
          const live = !!$('.live-time, [data-a-target="player-live-indicator"]') || !isFinite(v.duration) || v.duration === Infinity;
          return Object.assign(
            {
              status: st,
              ad: false,
              is_live: live,
              title,
              artist: clean(channel || md.artist || 'Twitch'),
              album: '',
              thumbnail: safeUrl(md.thumbnail || (avatar && avatar.src)),
              position: live ? 0 : (isFinite(v.currentTime) ? v.currentTime : 0),
              duration: live ? 0 : (isFinite(v.duration) ? v.duration : 0),
              repeat: 'none',
              shuffle: false,
              queue_current_index: -1,
              queue_len: 0,
              queue_source: '',
              queue: [],
            },
            genericVolume(v)
          );
        },
        async execute(cmd) {
          const v = $('video') || findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (v && v.paused) { if (!click(btnPlay())) v.play(); }
              return {};
            case 'pause':
            case 'stop':
              if (v && !v.paused) { if (!click(btnPlay())) v.pause(); }
              return {};
            case 'playpause':
            case 'play_pause':
              if (!click(btnPlay()) && v) { if (v.paused) v.play(); else v.pause(); }
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (v && isFinite(v.duration) && v.duration > 0) v.currentTime = pos;
              return {};
            }
            case 'volume': {
              const vi = volInput();
              if (cmd.percent !== null && cmd.percent !== undefined) {
                const pct = Math.max(0, Math.min(100, Math.round(cmd.percent)));
                if (!(vi && setNativeRangeValue(vi, (pct / 100) * (Number(vi.max) || 1)))) {
                  genericSetVolume(v, pct, cmd.mute);
                }
              }
              if (cmd.mute === true && v && !v.muted) { if (!click(btnMute())) v.muted = true; }
              if (cmd.mute === false && v && v.muted) { if (!click(btnMute())) v.muted = false; }
              const gv = genericVolume(v);
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'next':
            case 'prev':
            case 'previous':
              if (v && isFinite(v.duration) && v.duration > 0) {
                v.currentTime = Math.max(0, v.currentTime + (cmd.action === 'next' ? 10 : -10));
                return {};
              }
              throw new Error('На прямом эфире Twitch переключение недоступно');
            case 'diag':
              return { service: 'twitch', has_video: !!v, has_play: !!btnPlay(), ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается на Twitch: ' + cmd.action);
          }
        },
      };
    })();

    // =========================================================================
    // 12. Звук (zvuk.com), Bandcamp, Mixcloud, Кинопоиск — легкие специализированные адаптеры
    // =========================================================================
    function makeSimpleWebAdapter(spec) {
      return {
        id: spec.id,
        name: spec.name,
        color: spec.color,
        priority: spec.priority || 80,
        capabilities: Object.assign(
          { queue: false, queue_edit: false, add_track: false, repeat: !!spec.repeatSel, shuffle: !!spec.shuffleSel, volume: true, seek: true, like: !!spec.likeSel },
          spec.capabilities || {}
        ),
        match: spec.match,
        getState() {
          const mediaEl = findActiveMedia();
          const md = getMsMeta();
          const st = spec.status ? spec.status(mediaEl) : genericStatus(mediaEl);
          const title = clean(md.title || (spec.titleSel && ($(spec.titleSel) || {}).textContent) || (st !== 'idle' ? document.title : ''));
          if (!title || st === 'idle') return { status: 'idle', title: '' };
          const artist = clean(md.artist || (spec.artistSel && ($(spec.artistSel) || {}).textContent) || '');
          const thumb = safeUrl(md.thumbnail || (spec.thumbSel && (($(spec.thumbSel) || {}).src || readBgImage($(spec.thumbSel)))) || '');
          return Object.assign(
            {
              status: st,
              ad: false,
              title,
              artist,
              album: clean(md.album),
              thumbnail: thumb,
              repeat: spec.repeatSel ? inferRepeatFromButton($(spec.repeatSel)) : 'none',
              shuffle: spec.shuffleSel && $(spec.shuffleSel) ? inferToggleActive($(spec.shuffleSel)) : null,
              liked: spec.likeSel && $(spec.likeSel) ? inferToggleActive($(spec.likeSel)) : null,
              queue_current_index: -1,
              queue_len: 0,
              queue_source: '',
              queue: [],
            },
            genericTimes(mediaEl),
            genericVolume(mediaEl)
          );
        },
        async execute(cmd) {
          const mediaEl = findActiveMedia();
          const clickSel = (sel) => !!(sel && click($(sel)));
          switch (cmd.action) {
            case 'play':
              if (!(callMs('play') || (genericStatus(mediaEl) !== 'playing' && clickSel(spec.playSel)))) if (mediaEl) mediaEl.play();
              return {};
            case 'pause':
            case 'stop':
              if (!(callMs('pause') || (genericStatus(mediaEl) === 'playing' && clickSel(spec.pauseSel || spec.playSel)))) if (mediaEl) mediaEl.pause();
              return {};
            case 'playpause':
            case 'play_pause':
              if (genericStatus(mediaEl) === 'playing') {
                if (!(callMs('pause') || clickSel(spec.pauseSel || spec.playSel))) if (mediaEl) mediaEl.pause();
              } else {
                if (!(callMs('play') || clickSel(spec.playSel))) if (mediaEl) mediaEl.play();
              }
              return {};
            case 'next':
              if (!(callMs('nexttrack') || clickSel(spec.nextSel))) {
                if (!sendKey('ArrowRight')) throw new Error(`Следующий трек недоступен в ${spec.name}`);
              }
              return {};
            case 'prev':
            case 'previous':
              if (!(callMs('previoustrack') || clickSel(spec.prevSel))) {
                if (!sendKey('ArrowLeft')) throw new Error(`Предыдущий трек недоступен в ${spec.name}`);
              }
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (!callMs('seekto', { seekTime: pos, fastSeek: false }) && mediaEl) mediaEl.currentTime = pos;
              return {};
            }
            case 'volume': {
              const gv = genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              if (!gv) throw new Error(`Плеер ${spec.name} не найден`);
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat':
              if (spec.repeatSel) {
                const target = ['none', 'all', 'one'].includes(cmd.mode) ? cmd.mode : 'none';
                await cycleRepeat(() => inferRepeatFromButton($(spec.repeatSel)), () => clickSel(spec.repeatSel), target);
                return { repeat: inferRepeatFromButton($(spec.repeatSel)) || target };
              }
              if (mediaEl) {
                mediaEl.loop = cmd.mode === 'one';
                return { repeat: mediaEl.loop ? 'one' : 'none' };
              }
              throw new Error(`Повтор не поддерживается в ${spec.name}`);
            case 'shuffle':
              if (!clickSel(spec.shuffleSel)) throw new Error(`Перемешивание не поддерживается в ${spec.name}`);
              return {};
            case 'like':
              if (!clickSel(spec.likeSel)) throw new Error(`Лайк не поддерживается в ${spec.name}`);
              return {};
            case 'diag':
              return { service: spec.id, has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error(`Команда не поддерживается в ${spec.name}: ` + cmd.action);
          }
        },
      };
    }

    const ZvukAdapter = makeSimpleWebAdapter({
      id: 'zvuk',
      name: 'Звук',
      color: '#1ed760',
      priority: 85,
      match: (host) => host === 'zvuk.com' || host === 'www.zvuk.com',
      playSel: 'button[aria-label*="Воспроизв" i], button[aria-label*="Пауза" i], button[aria-label*="Play" i], button[aria-label*="Pause" i]',
      nextSel: 'button[aria-label*="Следующ" i], button[aria-label*="Next" i]',
      prevSel: 'button[aria-label*="Предыдущ" i], button[aria-label*="Previous" i]',
      repeatSel: 'button[aria-label*="Повтор" i], button[aria-label*="Repeat" i]',
      shuffleSel: 'button[aria-label*="Перемеш" i], button[aria-label*="Shuffle" i]',
      likeSel: 'button[aria-label*="Нравится" i], button[aria-label*="Like" i]',
    });

    const BandcampAdapter = makeSimpleWebAdapter({
      id: 'bandcamp',
      name: 'Bandcamp',
      color: '#629aa9',
      priority: 80,
      match: (host) => host === 'bandcamp.com' || host.endsWith('.bandcamp.com'),
      playSel: '.playbutton',
      nextSel: '.nextbutton',
      prevSel: '.prevbutton',
      titleSel: '.track_info .title, .title-section .trackTitle',
      artistSel: '#name-section h3 a, .albumTitle span',
      thumbSel: '#tralbumArt img',
    });

    const MixcloudAdapter = makeSimpleWebAdapter({
      id: 'mixcloud',
      name: 'Mixcloud',
      color: '#5000ff',
      priority: 80,
      match: (host) => host === 'www.mixcloud.com' || host === 'mixcloud.com',
      playSel: '[aria-label="Play"], [aria-label="Pause"], .player-control',
      titleSel: '[class*="PlayerSliderComponent"] a, .player-cloudcast-title',
      artistSel: '.player-cloudcast-author-link',
    });

    const KinopoiskAdapter = makeSimpleWebAdapter({
      id: 'kinopoisk',
      name: 'Кинопоиск',
      color: '#ff6600',
      priority: 70,
      match: (host) => host === 'hd.kinopoisk.ru',
      playSel: 'button[aria-label*="Пауза" i], button[aria-label*="Смотреть" i], button[aria-label*="Воспроизв" i]',
      nextSel: 'button[aria-label*="Следующ" i]',
      prevSel: 'button[aria-label*="Предыдущ" i]',
    });

    // =========================================================================
    // 13. Универсальный адаптер для любых других сайтов (mediaSession + <audio>/<video>)
    // =========================================================================
    const GenericAdapter = (() => {
      function siteName() {
        return location.hostname.replace(/^www\./i, '') || 'Браузер';
      }

      return {
        id: 'web',
        get name() {
          return siteName();
        },
        color: '#6b7280',
        priority: 10,
        capabilities: { queue: false, queue_edit: false, add_track: false, repeat: true, shuffle: false, volume: true, seek: true, like: false },
        match: () => true,
        getState() {
          const mediaEl = findActiveMedia();
          const md = getMsMeta();
          const st = genericStatus(mediaEl);
          // Не мешаем другим вкладкам, если на сайте нет активного аудио/видео и mediaSession
          if (st === 'idle' && !md.title) return { status: 'idle', title: '' };
          if (!mediaEl && !md.title) return { status: 'idle', title: '' };
          const title = clean(md.title || document.title);
          if (!title) return { status: 'idle', title: '' };
          const live = !!(mediaEl && mediaEl.duration === Infinity);
          return Object.assign(
            {
              status: st,
              ad: false,
              is_live: live,
              title,
              artist: clean(md.artist || siteName()),
              album: clean(md.album),
              thumbnail: md.thumbnail,
              repeat: mediaEl && mediaEl.loop ? 'one' : 'none',
              shuffle: false,
              queue_current_index: -1,
              queue_len: 0,
              queue_source: '',
              queue: [],
            },
            genericTimes(mediaEl),
            genericVolume(mediaEl)
          );
        },
        async execute(cmd) {
          const mediaEl = findActiveMedia();
          switch (cmd.action) {
            case 'play':
              if (!callMs('play')) {
                if (mediaEl) await mediaEl.play();
                else throw new Error('Медиаплеер на странице не найден');
              }
              return {};
            case 'pause':
            case 'stop':
              if (!callMs('pause')) {
                if (mediaEl) mediaEl.pause();
                else throw new Error('Медиаплеер на странице не найден');
              }
              return {};
            case 'playpause':
            case 'play_pause':
              if (genericStatus(mediaEl) === 'playing') {
                if (!callMs('pause') && mediaEl) mediaEl.pause();
              } else {
                if (!callMs('play') && mediaEl) await mediaEl.play();
              }
              return {};
            case 'next':
              if (!callMs('nexttrack')) {
                if (mediaEl && isFinite(mediaEl.duration) && mediaEl.duration > 0) {
                  mediaEl.currentTime = Math.min(mediaEl.duration, mediaEl.currentTime + 15);
                } else {
                  throw new Error('Переключение трека не поддерживается этим сайтом');
                }
              }
              return {};
            case 'prev':
            case 'previous':
              if (!callMs('previoustrack')) {
                if (mediaEl && isFinite(mediaEl.currentTime)) {
                  mediaEl.currentTime = Math.max(0, mediaEl.currentTime - 15);
                } else {
                  throw new Error('Переключение трека не поддерживается этим сайтом');
                }
              }
              return {};
            case 'seek': {
              const pos = Math.max(0, Number(cmd.position) || 0);
              if (!callMs('seekto', { seekTime: pos, fastSeek: false })) {
                if (mediaEl) mediaEl.currentTime = pos;
                else throw new Error('Перемотка недоступна');
              }
              return {};
            }
            case 'volume': {
              const gv = genericSetVolume(mediaEl, cmd.percent, cmd.mute);
              if (!gv) throw new Error('Регулировка громкости на этой странице недоступна');
              return { percent: gv.volume, muted: gv.muted };
            }
            case 'repeat':
              if (mediaEl) {
                mediaEl.loop = cmd.mode === 'one';
                return { repeat: mediaEl.loop ? 'one' : 'none' };
              }
              throw new Error('Повтор недоступен на этой странице');
            case 'diag':
              return { service: 'web', host: location.hostname, has_media: !!mediaEl, ms_handlers: getMsHandlers() };
            default:
              throw new Error('Команда не поддерживается на этом сайте: ' + cmd.action);
          }
        },
      };
    })();

    return [
      YouTubeMusicAdapter,
      SpotifyAdapter,
      YandexMusicAdapter,
      VKMusicAdapter,
      SoundCloudAdapter,
      DeezerAdapter,
      AppleMusicAdapter,
      TidalAdapter,
      AmazonMusicAdapter,
      ZvukAdapter,
      BandcampAdapter,
      MixcloudAdapter,
      YouTubeAdapter,
      TwitchAdapter,
      KinopoiskAdapter,
      GenericAdapter,
    ];
  }

  Object.defineProperty(window, '__pccMediaAdaptersFactory', {
    value: createAdapters,
    configurable: true,
    enumerable: false,
    writable: false,
  });
})();
