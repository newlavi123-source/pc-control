// ---------- Системный звук ПК через WebRTC (Opus Stereo) ----------
let rtcPc = null;
let pcAudioOn = false;
let pcAudioGen = 0;

function enhanceOpusSdp(sdp){
  return sdp.split('\r\n').map(line => {
    if (line.startsWith('a=fmtp:') && line.includes('minptime=')){
      for (const p of ['stereo=1', 'sprop-stereo=1', 'maxaveragebitrate=160000', 'useinbandfec=1']){
        const k = p.split('=')[0];
        if (!line.includes(k)) line += ';' + p;
      }
    }
    return line;
  }).join('\r\n');
}

async function stopPcAudio(notifyServer = true){
  pcAudioGen++;
  const audio = document.getElementById('pcRtcAudio');
  const btn = document.getElementById('pcAudioBtn');
  const txt = document.getElementById('pcAudioText');
  pcAudioOn = false;
  if (btn) btn.classList.remove('active-pill');
  if (txt) txt.innerText = t('btn_pc_audio');
  if (rtcPc){
    try { rtcPc.ontrack = null; rtcPc.onconnectionstatechange = null; rtcPc.close(); } catch (e) {}
    rtcPc = null;
  }
  if (audio){
    if (audio.srcObject){
      try { audio.srcObject.getTracks().forEach(t => t.stop()); } catch (e) {}
      audio.srcObject = null;
    }
    audio.onerror = null;
    audio.pause();
    audio.removeAttribute('src');
    try { audio.load(); } catch (e) {}
  }
  if (notifyServer){
    try {
      await apiFetch('/webrtc/close', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source: 'loopback'})
      });
    } catch (e) {}
  }
}

async function togglePcAudio(){
  const btn = document.getElementById('pcAudioBtn');
  const txt = document.getElementById('pcAudioText');
  const statusEl = document.getElementById('statusMsg');
  const audio = document.getElementById('pcRtcAudio');

  if (pcAudioOn){
    await stopPcAudio(true);
    statusEl.innerText = t('msg_audio_stopped');
    return;
  }

  const gen = ++pcAudioGen;
  pcAudioOn = true;
  txt.innerText = t('status_checking');
  statusEl.innerText = t('msg_connecting_audio');

  try {
    audio.muted = false;
    audio.play().catch(() => {});
  } catch (e) {}

  let pc = null;
  try {
    pc = new RTCPeerConnection({iceServers: []});
    rtcPc = pc;
    pc.addTransceiver('audio', {direction: 'recvonly'});

    pc.ontrack = (event) => {
      if (gen !== pcAudioGen) return;
      if (event.streams && event.streams[0]){
        audio.srcObject = event.streams[0];
      } else {
        audio.srcObject = new MediaStream([event.track]);
      }
      audio.play().catch(() => {});
    };

    pc.onconnectionstatechange = () => {
      if (gen !== pcAudioGen || rtcPc !== pc) return;
      const st = pc.connectionState;
      if (st === 'failed' || st === 'closed'){
        stopPcAudio(false);
        statusEl.innerText = t('msg_audio_stopped');
      }
    };

    const offer = await pc.createOffer();
    if (gen !== pcAudioGen){ try { pc.close(); } catch(e){} return; }
    offer.sdp = enhanceOpusSdp(offer.sdp);
    await pc.setLocalDescription(offer);
    if (gen !== pcAudioGen){ try { pc.close(); } catch(e){} return; }

    if (pc.iceGatheringState !== 'complete'){
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, 700);
        pc.onicegatheringstatechange = () => {
          if (pc.iceGatheringState === 'complete'){
            clearTimeout(timer);
            resolve();
          }
        };
      });
    }
    if (gen !== pcAudioGen){ try { pc.close(); } catch(e){} return; }

    const res = await apiFetch('/webrtc/offer', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({sdp: pc.localDescription.sdp, type: pc.localDescription.type, source: 'loopback'})
    });
    if (gen !== pcAudioGen){ try { pc.close(); } catch(e){} return; }
    const data = await res.json();
    if (gen !== pcAudioGen){ try { pc.close(); } catch(e){} return; }
    if (!res.ok){
      await stopPcAudio(false);
      statusEl.innerText = data.message || t('msg_server_err');
      return;
    }

    await pc.setRemoteDescription(new RTCSessionDescription({sdp: data.sdp, type: data.type}));
    if (gen !== pcAudioGen){ try { pc.close(); } catch(e){} return; }
    audio.play().catch(() => {});
    btn.classList.add('active-pill');
    txt.innerText = t('btn_pc_audio_on');
    statusEl.innerText = t('msg_audio_connected') + ' (' + (data.device || 'WebRTC') + ')';
  } catch (e) {
    if (gen !== pcAudioGen){ try { if (pc) pc.close(); } catch(err){} return; }
    // Фоллбэк на HTTP поток /audio, если WebRTC недоступен на телефоне
    try {
      if (rtcPc){ try { rtcPc.close(); } catch(err){} rtcPc = null; }
      audio.srcObject = null;
      audio.onerror = () => {
        if (gen !== pcAudioGen) return;
        statusEl.innerText = t('msg_server_err');
        btn.classList.remove('active-pill');
        txt.innerText = t('btn_pc_audio');
        pcAudioOn = false;
      };
      audio.src = resolveApiUrl('/audio?t=' + Date.now() + '&token=' + encodeURIComponent(getToken()));
      audio.play().catch(() => {});
      btn.classList.add('active-pill');
      txt.innerText = t('btn_pc_audio_on');
      statusEl.innerText = t('msg_audio_connected');
    } catch (err) {
      await stopPcAudio(false);
      statusEl.innerText = 'Audio: ' + err.message;
    }
  }
}

// ---------- Трансляция микрофона ПК (WebRTC Opus + фоллбэк на /audio) ----------
let rtcMicPc = null;
let micOn = false;
let micGen = 0;

async function stopMicAudio(notifyServer = true){
  micGen++;
  const audio = document.getElementById('micAudio');
  const btn = document.getElementById('micBtn');
  const txt = document.getElementById('micText');
  micOn = false;
  if (btn) btn.classList.remove('active-pill');
  if (txt) txt.innerText = t('btn_mic');
  if (rtcMicPc){
    try { rtcMicPc.ontrack = null; rtcMicPc.onconnectionstatechange = null; rtcMicPc.close(); } catch (e) {}
    rtcMicPc = null;
  }
  if (audio){
    if (audio.srcObject){
      try { audio.srcObject.getTracks().forEach(t => t.stop()); } catch (e) {}
      audio.srcObject = null;
    }
    audio.onerror = null;
    audio.pause();
    audio.removeAttribute('src');
    try { audio.load(); } catch (e) {}
  }
  if (notifyServer){
    try {
      await apiFetch('/webrtc/close', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source: 'mic'})
      });
    } catch (e) {}
  }
}

async function toggleMic(){
  const audio = document.getElementById('micAudio');
  const btn = document.getElementById('micBtn');
  const txt = document.getElementById('micText');
  const statusEl = document.getElementById('statusMsg');

  if (micOn){
    await stopMicAudio(true);
    statusEl.innerText = t('msg_mic_stopped');
    return;
  }

  const gen = ++micGen;
  micOn = true;
  txt.innerText = t('status_checking');
  statusEl.innerText = t('msg_connecting_mic');

  try {
    audio.muted = false;
    audio.play().catch(() => {});
  } catch (e) {}

  let pc = null;
  try {
    pc = new RTCPeerConnection({iceServers: []});
    rtcMicPc = pc;
    pc.addTransceiver('audio', {direction: 'recvonly'});

    pc.ontrack = (event) => {
      if (gen !== micGen) return;
      if (event.streams && event.streams[0]){
        audio.srcObject = event.streams[0];
      } else {
        audio.srcObject = new MediaStream([event.track]);
      }
      audio.play().catch(() => {});
    };

    pc.onconnectionstatechange = () => {
      if (gen !== micGen || rtcMicPc !== pc) return;
      const st = pc.connectionState;
      if (st === 'failed' || st === 'closed'){
        stopMicAudio(false);
        statusEl.innerText = t('msg_mic_stopped');
      }
    };

    const offer = await pc.createOffer();
    if (gen !== micGen){ try { pc.close(); } catch(e){} return; }
    offer.sdp = enhanceOpusSdp(offer.sdp);
    await pc.setLocalDescription(offer);
    if (gen !== micGen){ try { pc.close(); } catch(e){} return; }

    if (pc.iceGatheringState !== 'complete'){
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, 700);
        pc.onicegatheringstatechange = () => {
          if (pc.iceGatheringState === 'complete'){
            clearTimeout(timer);
            resolve();
          }
        };
      });
    }
    if (gen !== micGen){ try { pc.close(); } catch(e){} return; }

    const res = await apiFetch('/webrtc/offer', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({sdp: pc.localDescription.sdp, type: pc.localDescription.type, source: 'mic'})
    });
    if (gen !== micGen){ try { pc.close(); } catch(e){} return; }
    const data = await res.json();
    if (gen !== micGen){ try { pc.close(); } catch(e){} return; }
    if (!res.ok){
      await stopMicAudio(false);
      statusEl.innerText = data.message || t('msg_server_err');
      return;
    }

    await pc.setRemoteDescription(new RTCSessionDescription({sdp: data.sdp, type: data.type}));
    if (gen !== micGen){ try { pc.close(); } catch(e){} return; }
    audio.play().catch(() => {});
    btn.classList.add('active-pill');
    txt.innerText = t('btn_mic_on');
    statusEl.innerText = t('msg_mic_connected') + ' (' + (data.device || 'WebRTC') + ')';
  } catch (e) {
    if (gen !== micGen){ try { if (pc) pc.close(); } catch(err){} return; }
    // Фоллбэк на HTTP поток /audio, если WebRTC недоступен
    try {
      if (rtcMicPc){ try { rtcMicPc.close(); } catch(err){} rtcMicPc = null; }
      audio.srcObject = null;
      audio.onerror = () => {
        if (gen !== micGen) return;
        statusEl.innerText = t('msg_server_err');
        btn.classList.remove('active-pill');
        txt.innerText = t('btn_mic');
        micOn = false;
      };
      // mic=1: без него запасной поток отдавал звук ПК (loopback) вместо микрофона
      audio.src = resolveApiUrl('/audio?mic=1&t=' + Date.now() + '&token=' + encodeURIComponent(getToken()));
      audio.play().catch(() => {});
      btn.classList.add('active-pill');
      txt.innerText = t('btn_mic_on');
      statusEl.innerText = t('msg_mic_connected');
    } catch (err) {
      await stopMicAudio(false);
      statusEl.innerText = 'Microphone: ' + err.message;
    }
  }
}

// ---------- Фоновый режим (Background Mode: воспроизведение при заблокированном экране) ----------
let bgModeActive = false;
let webWakeLock = null;

function updateBgModeUI(active){
  bgModeActive = !!active;
  const btn = document.getElementById('bgModeBtn');
  const txt = document.getElementById('bgModeText');
  if (!btn || !txt) return;
  if (bgModeActive){
    btn.classList.add('active');
    txt.innerText = t('btn_bg_mode_on');
  } else {
    btn.classList.remove('active');
    txt.innerText = t('btn_bg_mode_off');
  }
}

function onBackgroundModeStateChanged(active){
  updateBgModeUI(active);
  const statusEl = document.getElementById('statusMsg');
  if (statusEl){
    statusEl.innerText = active ? t('msg_bg_mode_on') : t('msg_bg_mode_off');
  }
}

async function toggleBackgroundMode(){
  const targetState = !bgModeActive;
  const statusEl = document.getElementById('statusMsg');

  // 1. Автономный Android APK с AndroidBridge и Foreground Service
  if (window.AndroidBridge && typeof window.AndroidBridge.setBackgroundMode === 'function'){
    try {
      window.AndroidBridge.setBackgroundMode(targetState);
      updateBgModeUI(targetState);
      if (statusEl){
        statusEl.innerText = targetState ? t('msg_bg_mode_on') : t('msg_bg_mode_off');
      }
      try { localStorage.setItem('pc_bg_mode', targetState ? '1' : '0'); } catch (e) {}
      return;
    } catch (e) {
      if (statusEl) statusEl.innerText = 'Background service: ' + e.message;
    }
  }

  // 2. Мобильный браузер (Web Screen Wake Lock API)
  if ('wakeLock' in navigator){
    if (targetState){
      try {
        webWakeLock = await navigator.wakeLock.request('screen');
        const lockRef = webWakeLock;
        lockRef.addEventListener('release', () => {
          if (webWakeLock === lockRef) {
            webWakeLock = null;
            if (bgModeActive) updateBgModeUI(false);
          }
        });
        updateBgModeUI(true);
        if (statusEl) statusEl.innerText = t('msg_bg_mode_on');
      } catch (err) {
        updateBgModeUI(false);
        if (statusEl) statusEl.innerText = 'WakeLock: ' + err.message;
      }
    } else {
      if (webWakeLock){
        try { await webWakeLock.release(); } catch (e) {}
        webWakeLock = null;
      }
      updateBgModeUI(false);
      if (statusEl) statusEl.innerText = t('msg_bg_mode_off');
    }
    return;
  }

  // 3. Fallback
  updateBgModeUI(targetState);
  if (statusEl){
    statusEl.innerText = targetState ? t('msg_bg_mode_on') : t('msg_bg_mode_off');
  }
}

function initBackgroundMode(){
  if (window.AndroidBridge && typeof window.AndroidBridge.isBackgroundMode === 'function'){
    try {
      const active = window.AndroidBridge.isBackgroundMode();
      updateBgModeUI(active);
    } catch (e) {}
  } else {
    try {
      const saved = localStorage.getItem('pc_bg_mode') === '1';
      if (saved) toggleBackgroundMode();
    } catch (e) {}
  }
}

// ---------- Демонстрация экрана ПК (выбор экрана, 480p-4K, 24-120 FPS, BT.709, MediaCodec) ----------
let screenPanelOpen = false;
let screenStreamOn = false;
let screenCfg = {monitor: 1, height: 1080, fps: 60, quality: 'high', bitrate: 0, codec: 'auto'};
let screenMonitors = [{id: 1, label: 'Экран 1'}, {id: 2, label: 'Экран 2'}, {id: 0, label: 'Все'}];
let screenHudTimer = null;
let screenTelemetryTimer = null;

function isScreenFullscreen(){
  const stage = document.getElementById('screenStage');
  return !!(
    stage && (
      document.fullscreenElement === stage ||
      document.webkitFullscreenElement === stage ||
      stage.classList.contains('pseudo-fs')
    )
  );
}

function clearScreenHudTimer(){
  if (screenHudTimer){
    clearTimeout(screenHudTimer);
    screenHudTimer = null;
  }
}

function wakeScreenHud(forceSchedule = false){
  const stage = document.getElementById('screenStage');
  if (!stage) return;
  stage.classList.remove('hud-hidden');
  clearScreenHudTimer();
  if (forceSchedule || isScreenFullscreen()){
    screenHudTimer = setTimeout(() => {
      if (isScreenFullscreen()){
        stage.classList.add('hud-hidden');
      }
    }, 3000);
  }
}

function onScreenFullscreenChange(){
  const stage = document.getElementById('screenStage');
  if (!stage) return;
  if (isScreenFullscreen()){
    wakeScreenHud(true);
  } else {
    clearScreenHudTimer();
    stage.classList.remove('hud-hidden');
  }
}
document.addEventListener('fullscreenchange', onScreenFullscreenChange);
document.addEventListener('webkitfullscreenchange', onScreenFullscreenChange);

(function initScreenHudEvents(){
  const stage = document.getElementById('screenStage');
  if (!stage) return;
  ['touchstart', 'pointerdown', 'mousedown', 'mousemove'].forEach(evt => {
    stage.addEventListener(evt, () => {
      if (isScreenFullscreen()) wakeScreenHud(true);
    }, {passive: true});
  });
})();

/** Локализованная подпись монитора: 1/2/все — из словаря, остальные — «Экран N». */
function monitorLabel(m){
  if (m.id === 1) return t('screen_mon_1');
  if (m.id === 2) return t('screen_mon_2');
  if (m.id === 0) return t('screen_mon_all');
  return t('screen_lbl_monitor') + ' ' + m.id;
}

function updateScreenUI(){
  const monGroup = document.getElementById('screenMonGroup');
  if (monGroup){
    monGroup.innerHTML = '';
    screenMonitors.forEach(m => {
      const b = document.createElement('button');
      b.className = 'seg-btn' + (screenCfg.monitor === m.id ? ' active' : '');
      b.innerText = monitorLabel(m);
      b.onclick = () => setScreenOpt('monitor', m.id);
      monGroup.appendChild(b);
    });
  }

  document.querySelectorAll('#screenResGroup .seg-btn').forEach(b => {
    b.classList.toggle('active', parseInt(b.dataset.val) === screenCfg.height);
  });
  document.querySelectorAll('#screenFpsGroup .seg-btn').forEach(b => {
    b.classList.toggle('active', parseInt(b.dataset.val) === screenCfg.fps);
  });
  document.querySelectorAll('#screenBitrateGroup .seg-btn').forEach(b => {
    b.classList.toggle('active', parseInt(b.dataset.val) === (screenCfg.bitrate || 0));
  });

  const monObj = screenMonitors.find(m => m.id === screenCfg.monitor) || {label: t('screen_lbl_monitor') + ' ' + screenCfg.monitor};
  const monName = (screenCfg.monitor === 1) ? t('screen_mon_1') : (screenCfg.monitor === 2) ? t('screen_mon_2') : (screenCfg.monitor === 0) ? t('screen_mon_all') : monObj.label;
  const resLabel = screenCfg.height === 0 ? t('screen_res_source') : screenCfg.height + 'p';
  const badge = document.getElementById('screenBadgeText');
  if (badge){
    badge.innerText = 'LIVE · ' + monName + ' · ' + resLabel + ' · ' + screenCfg.fps + ' FPS';
  }
}

function startScreenTelemetry(){
  stopScreenTelemetry();
  screenTelemetryTimer = setInterval(async () => {
    if (!screenStreamOn){
      stopScreenTelemetry();
      return;
    }
    try {
      const res = await apiFetch('/screen/telemetry');
      if (!res.ok) return;
      const data = await res.json();
      const badge = document.getElementById('screenBadgeText');
      if (badge && data && data.active){
        const rawEnc = data.encoder || data.encoder_name || 'H.264';
        const enc = String(rawEnc).toUpperCase().replace(/_/g, ' ');
        const rawFps = (typeof data.actual_fps === 'number' && data.actual_fps > 0)
          ? data.actual_fps
          : ((typeof data.measured_fps === 'number' && data.measured_fps > 0) ? data.measured_fps : 0);
        const fps = rawFps > 0 ? rawFps.toFixed(0) : screenCfg.fps;
        const mbps = (data.bitrate_kbps > 0) ? ((data.bitrate_kbps / 1000).toFixed(1) + ' Mbps') : '';
        const resStr = (screenCfg.height === 0 ? t('screen_res_source') : screenCfg.height + 'p');
        badge.innerText = 'LIVE · ' + enc + ' · ' + resStr + ' · ' + fps + ' FPS' + (mbps ? ' · ' + mbps : '');
      }
    } catch (e) {}
  }, 2000);
}

function stopScreenTelemetry(){
  if (screenTelemetryTimer){
    clearInterval(screenTelemetryTimer);
    screenTelemetryTimer = null;
  }
}

async function loadMonitors(){
  try {
    const res = await apiFetch('/screen/monitors');
    const data = await res.json();
    if (!res.ok) return;
    if (data.monitors && data.monitors.length){
      screenMonitors = data.monitors;
    }
    if (data.config){
      screenCfg = Object.assign(screenCfg, data.config);
    }
    updateScreenUI();
  } catch (e) {}
}

function toggleScreenPanel(){
  const panel = document.getElementById('screenPanel');
  const btn = document.getElementById('screenPanelBtn');
  screenPanelOpen = !screenPanelOpen;
  panel.classList.toggle('open', screenPanelOpen);
  btn.classList.toggle('active-pill', screenPanelOpen);
  if (screenPanelOpen){
    loadMonitors();
    setTimeout(() => panel.scrollIntoView({block: 'nearest', behavior: 'smooth'}), 50);
  }
}

/** «Предварительные параметры»: плавно раскрывает/сворачивает блок экрана, FPS и битрейта.
 *  Высота анимируется от 0 до фактической (scrollHeight) и обратно — работает во всех WebView. */
function togglePrelaunch(){
  const wrap = document.getElementById('screenPrelaunch');
  const body = document.getElementById('screenPrelaunchBody');
  const btn = document.getElementById('screenPrelaunchToggle');
  if (!wrap || !body) return;
  const opening = !wrap.classList.contains('open');
  if (btn) btn.setAttribute('aria-expanded', opening ? 'true' : 'false');
  if (body._prelaunchEnd) body.removeEventListener('transitionend', body._prelaunchEnd);
  body._prelaunchEnd = (e) => {
    if (e.target !== body || e.propertyName !== 'height') return;
    // После раскрытия — авто-высота (содержимое может меняться), после сворачивания — 0
    body.style.height = wrap.classList.contains('open') ? 'auto' : '0px';
  };
  body.addEventListener('transitionend', body._prelaunchEnd);
  if (opening){
    body.style.height = '0px';
    wrap.classList.add('open');
    const h = body.scrollHeight;
    void body.offsetHeight; // зафиксировать начальную высоту перед переходом
    body.style.height = h + 'px';
  } else {
    body.style.height = body.scrollHeight + 'px';
    void body.offsetHeight;
    wrap.classList.remove('open');
    body.style.height = '0px';
  }
  // Reduced-motion and system animation settings can disable transitionend entirely.
  if (!getComputedStyle(body).transitionDuration.split(',').some(v => parseFloat(v) > 0)) {
    body.style.height = opening ? 'auto' : '0px';
  }

}

async function setScreenOpt(key, val){
  if (key === 'height' || key === 'fps' || key === 'bitrate' || key === 'monitor'){
    val = parseInt(val, 10);
  }
  screenCfg[key] = val;
  updateScreenUI();
  try {
    await apiFetch('/screen/config', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(screenCfg)
    });
  } catch (e) {}
}

let rtcScreenPc = null;
let screenStreamGen = 0;
let screenVideoFallbackTimer = null;

function clearScreenVideoFallbackTimer(){
  if (screenVideoFallbackTimer){
    clearTimeout(screenVideoFallbackTimer);
    screenVideoFallbackTimer = null;
  }
}

function getScreenResLabel(){
  return screenCfg.height === 0 ? t('screen_res_source') : (screenCfg.height + 'p');
}

async function stopScreenStream(notifyServer = true){
  screenStreamGen++;
  clearScreenVideoFallbackTimer();
  stopScreenTelemetry();
  if (window.AndroidBridge && typeof window.AndroidBridge.stopNativeScreen === 'function'){
    try { window.AndroidBridge.stopNativeScreen(); } catch (e) {}
  }
  const video = document.getElementById('screenVideo');
  const img = document.getElementById('screenImg');
  const screenAudio = document.getElementById('screenRtcAudio');
  const stage = document.getElementById('screenStage');
  const btn = document.getElementById('screenStartBtn');
  const txt = document.getElementById('screenStartText');
  screenStreamOn = false;
  clearScreenHudTimer();
  if (stage) stage.classList.remove('hud-hidden', 'pseudo-fs', 'active');
  if (rtcScreenPc){
    try {
      rtcScreenPc.ontrack = null;
      rtcScreenPc.onconnectionstatechange = null;
      rtcScreenPc.close();
    } catch (e) {}
    rtcScreenPc = null;
  }
  if (video){
    if (video.srcObject){
      try { video.srcObject.getTracks().forEach(t => t.stop()); } catch (e) {}
      video.srcObject = null;
    }
    video.onplaying = null;
    video.pause();
    video.style.display = 'block';
  }
  if (screenAudio){
    if (screenAudio.srcObject){
      try { screenAudio.srcObject.getTracks().forEach(t => t.stop()); } catch (e) {}
      screenAudio.srcObject = null;
    }
    screenAudio.onerror = null;
    screenAudio.pause();
    screenAudio.removeAttribute('src');
    try { screenAudio.load(); } catch (e) {}
  }
  if (img){
    img.onerror = null;
    img.removeAttribute('src');
    img.style.display = 'none';
  }
  if (btn) btn.className = 'btn-ytm-red';
  if (txt) txt.innerText = t('btn_start_screen');
  if (notifyServer){
    try {
      await apiFetch('/webrtc/close', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source: 'screen'})
      });
    } catch (e) {}
  }
}

window.onNativeScreenClosed = function(){
  screenStreamOn = false;
  stopScreenTelemetry();
  const btn = document.getElementById('screenStartBtn');
  const txt = document.getElementById('screenStartText');
  const pcBtn = document.getElementById('pcControlBtn');
  if (btn) btn.className = 'btn-ytm-red';
  if (txt) txt.innerText = t('btn_start_screen');
  if (pcBtn) pcBtn.classList.remove('active');
};

async function startPcControlMode(){
  const pcBtn = document.getElementById('pcControlBtn');
  const statusEl = document.getElementById('statusMsg');

  // Если запущено в нативном приложении Android APK
  if (window.AndroidBridge && typeof window.AndroidBridge.startNativePcControl === 'function'){
    if (pcBtn) pcBtn.classList.add('active');
    if (statusEl) statusEl.innerText = t('btn_pc_control') + ' (MediaCodec + Touchpad)';
    setScreenOpt('monitor', screenCfg.monitor).catch(() => {});
    try {
      const serverBase = getApiBase() || window.location.origin;
      window.AndroidBridge.startNativePcControl(
        serverBase,
        getToken(),
        screenCfg.monitor,
        screenCfg.height,
        screenCfg.fps,
        screenCfg.bitrate || 0,
        'auto',
        'auto'
      );
    } catch (err) {
      if (pcBtn) pcBtn.classList.remove('active');
      if (statusEl) statusEl.innerText = t('msg_pc_control_error') + err.message;
    }
    return;
  }

  // Если запущено в обычном браузере
  if (pcBtn) pcBtn.classList.add('active');
  if (!screenPanelOpen) {
    toggleScreenPanel();
  }
  if (!screenStreamOn) {
    await toggleScreenStream();
  }
  if (statusEl) statusEl.innerText = t('msg_pc_control_active');
}

window.onNativeScreenParamsUpdated = function(monitor, height, fps, bitrate){
  if (typeof monitor === 'number') screenCfg.monitor = monitor;
  if (typeof height === 'number') screenCfg.height = height;
  if (typeof fps === 'number') screenCfg.fps = fps;
  if (typeof bitrate === 'number') screenCfg.bitrate = bitrate;
  try {
    localStorage.setItem('pc_screen_cfg', JSON.stringify(screenCfg));
  } catch (e) {}
  updateScreenUI();
};

async function toggleScreenStream(){
  const video = document.getElementById('screenVideo');
  const img = document.getElementById('screenImg');
  const screenAudio = document.getElementById('screenRtcAudio');
  const stage = document.getElementById('screenStage');
  const btn = document.getElementById('screenStartBtn');
  const txt = document.getElementById('screenStartText');
  const statusEl = document.getElementById('statusMsg');

  if (screenStreamOn){
    await stopScreenStream(true);
    statusEl.innerText = t('btn_start_screen');
    return;
  }

  // Проверяем, запущено ли приложение в Android APK с нативным MediaCodec SurfaceView декодером
  if (window.AndroidBridge && typeof window.AndroidBridge.isNativeScreenSupported === 'function' && window.AndroidBridge.isNativeScreenSupported()){
    screenStreamOn = true;
    if (btn) btn.className = 'active-pill';
    if (txt) txt.innerText = t('btn_stop_screen');
    if (statusEl) statusEl.innerText = t('btn_screen_share');
    setScreenOpt('monitor', screenCfg.monitor).catch(() => {});
    try {
      const serverBase = getApiBase() || window.location.origin;
      window.AndroidBridge.startNativeScreen(
        serverBase,
        getToken(),
        screenCfg.monitor,
        screenCfg.height,
        screenCfg.fps,
        screenCfg.bitrate || 0,
        'auto',
        'auto'
      );
    } catch (err) {
      screenStreamOn = false;
      if (btn) btn.className = 'btn-ytm-red';
      if (txt) txt.innerText = t('btn_start_screen');
      if (statusEl) statusEl.innerText = t('msg_native_screen_error') + err.message;
    }
    return;
  }

  const gen = ++screenStreamGen;
  let mjpegActive = false;

  const fallbackToMjpeg = () => {
    if (gen !== screenStreamGen || !screenStreamOn || mjpegActive) return;
    mjpegActive = true;
    clearScreenVideoFallbackTimer();
    if (rtcScreenPc){
      try {
        rtcScreenPc.ontrack = null;
        rtcScreenPc.onconnectionstatechange = null;
        rtcScreenPc.close();
      } catch (err) {}
      rtcScreenPc = null;
    }
    if (video){
      if (video.srcObject){
        try { video.srcObject.getTracks().forEach(t => t.stop()); } catch (err) {}
        video.srcObject = null;
      }
      video.onplaying = null;
      video.pause();
      video.style.display = 'none';
    }
    if (img){
      img.style.display = 'block';
      img.onerror = () => {
        if (gen !== screenStreamGen || !screenStreamOn) return;
        statusEl.innerText = t('msg_server_err');
        stopScreenStream(false);
      };
      img.src = resolveApiUrl('/screen/stream?t=' + Date.now() + '&token=' + encodeURIComponent(getToken()));
    }
    if (screenAudio){
      try {
        screenAudio.muted = streamMuted || (streamVolume === 0);
        screenAudio.volume = Math.min(1.0, Math.max(0.0, streamVolume / 100.0));
        if (!streamMuted && streamVolume > 0){
          screenAudio.src = resolveApiUrl('/audio?t=' + Date.now() + '&token=' + encodeURIComponent(getToken()));
          screenAudio.play().catch(() => {});
        }
      } catch (errAudio) {}
    }
    if (txt) txt.innerText = t('btn_stop_screen');
    if (statusEl) statusEl.innerText = t('btn_screen_share') + ' (' + getScreenResLabel() + ' · ' + screenCfg.fps + ' FPS)';
    setTimeout(() => { if (stage) stage.scrollIntoView({block: 'nearest', behavior: 'smooth'}); }, 80);
  };

  // Разблокируем воспроизведение видео и звука синхронно внутри жеста нажатия кнопки на телефоне
  try {
    if (video){
      video.muted = true;
      video.style.display = 'block';
      video.play().catch(() => {});
    }
    if (screenAudio){
      screenAudio.muted = streamMuted || (streamVolume === 0);
      screenAudio.volume = Math.min(1.0, Math.max(0.0, streamVolume / 100.0));
      screenAudio.play().catch(() => {});
    }
  } catch (e) {}

  screenStreamOn = true;
  updateScreenUI();
  stage.classList.remove('hud-hidden');
  stage.classList.add('active');
  btn.className = 'active-pill';
  txt.innerText = t('msg_connecting');
  statusEl.innerText = t('msg_screen_webrtc_starting');

  await setScreenOpt('monitor', screenCfg.monitor);
  if (gen !== screenStreamGen) return;
  startScreenTelemetry();

  let pc = null;
  let videoPlaying = false;
  try {
    pc = new RTCPeerConnection({iceServers: []});
    rtcScreenPc = pc;
    pc.addTransceiver('video', {direction: 'recvonly'});
    pc.addTransceiver('audio', {direction: 'recvonly'});

    if (video){
      video.onplaying = () => {
        if (gen !== screenStreamGen) return;
        videoPlaying = true;
        clearScreenVideoFallbackTimer();
      };
    }

    pc.ontrack = (event) => {
      if (gen !== screenStreamGen || mjpegActive) return;
      if (event.track.kind === 'video'){
        if (img) img.style.display = 'none';
        if (video){
          video.style.display = 'block';
          video.srcObject = new MediaStream([event.track]);
          video.muted = true;
          video.play().catch(() => {});
        }
      } else if (event.track.kind === 'audio'){
        if (screenAudio){
          screenAudio.srcObject = new MediaStream([event.track]);
          screenAudio.muted = streamMuted || (streamVolume === 0);
          screenAudio.volume = Math.min(1.0, Math.max(0.0, streamVolume / 100.0));
          screenAudio.play().catch(() => {});
        }
      }
    };

    pc.onconnectionstatechange = () => {
      if (gen !== screenStreamGen || rtcScreenPc !== pc) return;
      const st = pc.connectionState;
      if (st === 'failed' || (!videoPlaying && st === 'disconnected')){
        fallbackToMjpeg();
      } else if (st === 'closed' && !mjpegActive){
        stopScreenStream(false);
        statusEl.innerText = t('msg_screen_stopped');
      }
    };

    const offer = await pc.createOffer();
    if (gen !== screenStreamGen){ try { pc.close(); } catch(err){} return; }
    offer.sdp = enhanceOpusSdp(offer.sdp);
    await pc.setLocalDescription(offer);
    if (gen !== screenStreamGen){ try { pc.close(); } catch(err){} return; }

    if (pc.iceGatheringState !== 'complete'){
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, 600);
        pc.onicegatheringstatechange = () => {
          if (pc.iceGatheringState === 'complete'){
            clearTimeout(timer);
            resolve();
          }
        };
      });
    }
    if (gen !== screenStreamGen){ try { pc.close(); } catch(err){} return; }

    const res = await apiFetch('/webrtc/offer', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        sdp: pc.localDescription.sdp,
        type: pc.localDescription.type,
        source: 'screen'
      })
    });
    if (gen !== screenStreamGen){ try { pc.close(); } catch(err){} return; }
    const data = await res.json();
    if (gen !== screenStreamGen){ try { pc.close(); } catch(err){} return; }
    if (!res.ok){
      throw new Error(data.message || t('msg_webrtc_error'));
    }

    await pc.setRemoteDescription(new RTCSessionDescription({sdp: data.sdp, type: data.type}));
    if (gen !== screenStreamGen){ try { pc.close(); } catch(err){} return; }
    if (video) video.play().catch(() => {});
    if (screenAudio) screenAudio.play().catch(() => {});
    txt.innerText = t('btn_stop_screen');
    statusEl.innerText = t('btn_screen_share') + ' (' + getScreenResLabel() + ' · ' + screenCfg.fps + ' FPS)';
    setTimeout(() => stage.scrollIntoView({block: 'nearest', behavior: 'smooth'}), 80);

    // Если WebRTC ICE не сошёлся или видео не стартовало за 5 секунд — автоматически переключаемся на MJPEG
    clearScreenVideoFallbackTimer();
    screenVideoFallbackTimer = setTimeout(() => {
      if (gen !== screenStreamGen || !screenStreamOn || mjpegActive) return;
      if (!videoPlaying && (!video || video.readyState < 2 || video.videoWidth === 0)){
        fallbackToMjpeg();
      }
    }, 5000);
  } catch (e) {
    if (gen !== screenStreamGen){ try { if (pc) pc.close(); } catch(err){} return; }
    fallbackToMjpeg();
  }
}

function fullscreenScreen(ev){
  if (ev && ev.stopPropagation) ev.stopPropagation();
  const stage = document.getElementById('screenStage');
  if (document.fullscreenElement || document.webkitFullscreenElement){
    clearScreenHudTimer();
    stage.classList.remove('hud-hidden');
    if (document.exitFullscreen) document.exitFullscreen().catch(() => {});
    else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
  } else if (stage.classList.contains('pseudo-fs')){
    stage.classList.remove('pseudo-fs');
    clearScreenHudTimer();
    stage.classList.remove('hud-hidden');
  } else if (stage.requestFullscreen){
    stage.requestFullscreen().then(() => {
      wakeScreenHud(true);
    }).catch(() => {
      stage.classList.add('pseudo-fs');
      wakeScreenHud(true);
    });
  } else if (stage.webkitRequestFullscreen){
    try {
      stage.webkitRequestFullscreen();
      wakeScreenHud(true);
    } catch (e) {
      stage.classList.add('pseudo-fs');
      wakeScreenHud(true);
    }
  } else {
    stage.classList.add('pseudo-fs');
    wakeScreenHud(true);
  }
}

