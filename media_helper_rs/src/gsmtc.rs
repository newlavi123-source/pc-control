//! Медиасессии Windows (Global System Media Transport Controls).
//! Это тот же источник, что у всплывающей панели громкости Windows: Chrome, Edge, Spotify,
//! Яндекс Музыка, AIMP, «Медиаплеер» и любые плееры, которые сообщают о себе системе.

use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use base64::Engine;
use serde_json::{json, Value};
use windows::Media::Control::{
    GlobalSystemMediaTransportControlsSession as Sess,
    GlobalSystemMediaTransportControlsSessionManager as Mgr,
    GlobalSystemMediaTransportControlsSessionMediaProperties as Props,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as PbStatus,
};
use windows::Media::MediaPlaybackAutoRepeatMode;
use windows::Storage::Streams::{Buffer, DataReader, InputStreamOptions};
use windows::Win32::System::SystemInformation::GetSystemTimePreciseAsFileTime;

use crate::{audio, com_init, emit, log, Out, Shared};

const TICKS: f64 = 10_000_000.0; // 100 нс в секунде

pub fn manager() -> Result<Mgr, String> {
    Mgr::RequestAsync()
        .and_then(|op| op.get())
        .map_err(|e| format!("Медиасессии Windows недоступны: {e}"))
}

fn aumid_of(s: &Sess) -> String {
    s.SourceAppUserModelId().map(|h| h.to_string()).unwrap_or_default()
}

fn status_of(s: &Sess) -> PbStatus {
    s.GetPlaybackInfo()
        .and_then(|p| p.PlaybackStatus())
        .unwrap_or(PbStatus::Closed)
}

fn status_str(st: PbStatus) -> &'static str {
    if st == PbStatus::Playing {
        "playing"
    } else if st == PbStatus::Paused {
        "paused"
    } else if st == PbStatus::Stopped {
        "stopped"
    } else if st == PbStatus::Changing || st == PbStatus::Opened {
        "changing"
    } else {
        "closed"
    }
}

/// Выбор сессии: играющая > на паузе > прочие. Бонусы: «липкость» к уже выбранной
/// (не прыгаем между двумя плеерами на паузе) и текущая сессия Windows (её же
/// переключают медиаклавиши клавиатуры).
pub fn pick(mgr: &Mgr, prefer: &str) -> Option<Sess> {
    let sessions = mgr.GetSessions().ok()?;
    let cur_id = mgr.GetCurrentSession().map(|s| aumid_of(&s)).unwrap_or_default();
    let n = sessions.Size().unwrap_or(0);
    let mut best: Option<(i32, Sess)> = None;
    for i in 0..n {
        let s = match sessions.GetAt(i) {
            Ok(s) => s,
            Err(_) => continue,
        };
        let id = aumid_of(&s);
        let st = status_of(&s);
        let mut score = if st == PbStatus::Playing {
            1000
        } else if st == PbStatus::Paused {
            300
        } else if st == PbStatus::Changing || st == PbStatus::Opened {
            100
        } else {
            0
        };
        if !prefer.is_empty() && id == prefer {
            score += 250;
        }
        if !cur_id.is_empty() && id == cur_id {
            score += 120;
        }
        if best.as_ref().map_or(true, |(b, _)| score > *b) {
            best = Some((score, s));
        }
    }
    best.map(|(_, s)| s)
}

fn now_ticks() -> i64 {
    let ft = unsafe { GetSystemTimePreciseAsFileTime() };
    ((ft.dwHighDateTime as i64) << 32) | ft.dwLowDateTime as i64
}

/// Позиция и длительность (сек). Многие плееры (в т.ч. Chrome) обновляют позицию только при
/// смене состояния, поэтому при воспроизведении досчитываем время от LastUpdatedTime.
fn timeline(s: &Sess, playing: bool) -> (f64, f64) {
    let tl = match s.GetTimelineProperties() {
        Ok(t) => t,
        Err(_) => return (0.0, 0.0),
    };
    let start = tl.StartTime().map(|t| t.Duration).unwrap_or(0);
    let end = tl.EndTime().map(|t| t.Duration).unwrap_or(0);
    let pos = tl.Position().map(|t| t.Duration).unwrap_or(0);
    let dur = ((end - start) as f64 / TICKS).max(0.0);
    let mut p = ((pos - start) as f64 / TICKS).max(0.0);
    if playing {
        let last = tl.LastUpdatedTime().map(|t| t.UniversalTime).unwrap_or(0);
        if last > 0 {
            let elapsed = (now_ticks() - last) as f64 / TICKS;
            if elapsed > 0.0 && elapsed < 24.0 * 3600.0 {
                p += elapsed;
            }
        }
    }
    if dur > 0.0 {
        p = p.min(dur);
    }
    ((p * 10.0).round() / 10.0, (dur * 10.0).round() / 10.0)
}

fn sniff_mime(b: &[u8]) -> &'static str {
    if b.starts_with(&[0x89, b'P', b'N', b'G']) {
        "image/png"
    } else if b.len() > 12 && &b[0..4] == b"RIFF" && &b[8..12] == b"WEBP" {
        "image/webp"
    } else {
        "image/jpeg"
    }
}

/// Обложка трека как data:URL (читается только при смене трека)
fn read_thumbnail(props: &Props) -> Option<String> {
    let r = props.Thumbnail().ok()?;
    let st = r.OpenReadAsync().ok()?.get().ok()?;
    let size = st.Size().ok()?;
    if size == 0 || size > 3_000_000 {
        return None;
    }
    let size = size as u32;
    let ctype = st.ContentType().map(|h| h.to_string()).unwrap_or_default();
    let buf = Buffer::Create(size).ok()?;
    let ib = st.ReadAsync(&buf, size, InputStreamOptions::None).ok()?.get().ok()?;
    let n = ib.Length().ok()? as usize;
    if n == 0 {
        return None;
    }
    let reader = DataReader::FromBuffer(&ib).ok()?;
    let mut bytes = vec![0u8; n];
    reader.ReadBytes(&mut bytes).ok()?;
    let ctype_norm = ctype.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
    if ctype_norm.starts_with("image/svg") {
        return None;
    }
    let mime = match ctype_norm.as_str() {
        "image/png" => "image/png",
        "image/jpeg" | "image/jpg" => "image/jpeg",
        "image/webp" => "image/webp",
        _ => sniff_mime(&bytes),
    };
    Some(format!("data:{};base64,{}", mime, base64::engine::general_purpose::STANDARD.encode(&bytes)))
}

fn modes(s: &Sess) -> Value {
    let pi = match s.GetPlaybackInfo() {
        Ok(p) => p,
        Err(_) => return json!({}),
    };
    let c = pi.Controls().ok();
    let flag = |f: &dyn Fn(&windows::Media::Control::GlobalSystemMediaTransportControlsSessionPlaybackControls) -> windows::core::Result<bool>| {
        c.as_ref().and_then(|c| f(c).ok()).unwrap_or(false)
    };
    let shuffle_enabled = flag(&|c| c.IsShuffleEnabled());
    let repeat_enabled = flag(&|c| c.IsRepeatEnabled());
    let shuffle = pi.IsShuffleActive().and_then(|r| r.Value()).ok();
    let repeat = pi.AutoRepeatMode().and_then(|r| r.Value()).ok().map(|m| {
        if m == MediaPlaybackAutoRepeatMode::Track {
            "one"
        } else if m == MediaPlaybackAutoRepeatMode::List {
            "all"
        } else {
            "none"
        }
    });
    json!({
        "can_play": flag(&|c| c.IsPlayEnabled()),
        "can_pause": flag(&|c| c.IsPauseEnabled()),
        "can_next": flag(&|c| c.IsNextEnabled()),
        "can_prev": flag(&|c| c.IsPreviousEnabled()),
        "can_seek": flag(&|c| c.IsPlaybackPositionEnabled()),
        "shuffle_enabled": shuffle_enabled,
        "repeat_enabled": repeat_enabled,
        "shuffle": if shuffle_enabled { json!(shuffle) } else { Value::Null },
        "repeat": if repeat_enabled { json!(repeat) } else { Value::Null },
    })
}

struct Cache {
    key: String,
    title: String,
    artist: String,
    album: String,
    thumb: Option<String>,
    thumb_tries: u32,
    key_since: Instant,
    props_at: Instant,
    vol: Value,
    vol_at: Instant,
}

/// Фоновый цикл: раз в 250 мс снимает состояние выбранной сессии и отправляет серверу
/// при любом изменении (позиция — не чаще раза в 2 с: сервер досчитывает её сам).
pub fn state_loop(shared: Arc<Shared>, out: Out) {
    com_init();
    // checked_sub avoids panicking on Windows when system uptime < 1 hour (QPC starts near 0 on boot)
    let long_ago = Instant::now()
        .checked_sub(Duration::from_secs(3600))
        .unwrap_or_else(Instant::now);
    let mut mgr: Option<Mgr> = None;
    let mut last_sig = String::new();
    let mut last_emit = long_ago;
    let mut last_thumb_sent = String::new();
    let mut c = Cache {
        key: String::new(),
        title: String::new(),
        artist: String::new(),
        album: String::new(),
        thumb: None,
        thumb_tries: 0,
        key_since: long_ago,
        props_at: long_ago,
        vol: json!({}),
        vol_at: long_ago,
    };

    loop {
        if mgr.is_none() {
            match manager() {
                Ok(m) => mgr = Some(m),
                Err(e) => {
                    log(&out, e);
                    emit(&out, json!({"type": "gsmtc", "available": false}));
                    thread::sleep(Duration::from_secs(3));
                    continue;
                }
            }
        }
        let prefer = shared.selected.lock().unwrap_or_else(|e| e.into_inner()).clone();
        let sess = pick(mgr.as_ref().unwrap(), &prefer);

        let state = match sess {
            None => {
                *shared.selected.lock().unwrap_or_else(|e| e.into_inner()) = String::new();
                json!({"type": "gsmtc", "available": false})
            }
            Some(s) => {
                let aumid = aumid_of(&s);
                if aumid.is_empty() && s.GetPlaybackInfo().is_err() {
                    // Сессия/менеджер «умерли» (перезапуск проводника и т.п.) — переподключаемся
                    mgr = None;
                    thread::sleep(Duration::from_millis(500));
                    continue;
                }
                *shared.selected.lock().unwrap_or_else(|e| e.into_inner()) = aumid.clone();
                let st = status_of(&s);
                let playing = st == PbStatus::Playing;

                // Метаданные — раз в 700 мс (асинхронный межпроцессный вызов)
                let mut props_obj: Option<Props> = None;
                if c.props_at.elapsed() > Duration::from_millis(700) || !c.key.starts_with(&aumid) {
                    c.props_at = Instant::now();
                    if let Ok(p) = s.TryGetMediaPropertiesAsync().and_then(|op| op.get()) {
                        c.title = p.Title().map(|h| h.to_string()).unwrap_or_default();
                        c.artist = p.Artist().map(|h| h.to_string()).unwrap_or_default();
                        c.album = p.AlbumTitle().map(|h| h.to_string()).unwrap_or_default();
                        props_obj = Some(p);
                    }
                }
                let key = format!("{aumid}\u{1}{}\u{1}{}", c.title, c.artist);
                if key != c.key {
                    c.key = key.clone();
                    c.thumb = None;
                    c.thumb_tries = 0;
                    c.key_since = Instant::now();
                }
                // Обложка: при смене трека; браузеры подгружают её с задержкой — несколько попыток
                if c.thumb.is_none() && c.thumb_tries < 6 && c.key_since.elapsed() > Duration::from_millis(300 * c.thumb_tries as u64) {
                    if let Some(p) = props_obj.as_ref() {
                        c.thumb_tries += 1;
                        c.thumb = read_thumbnail(p);
                    }
                }
                if c.vol_at.elapsed() > Duration::from_millis(1000) {
                    c.vol_at = Instant::now();
                    c.vol = match audio::get_app_volume(&aumid) {
                        Some((pct, muted)) => json!({"volume": pct, "muted": muted, "volume_ok": true}),
                        None => json!({"volume_ok": false}),
                    };
                }
                let (position, duration) = timeline(&s, playing);
                let mut v = json!({
                    "type": "gsmtc",
                    "available": true,
                    "app_id": aumid,
                    "status": status_str(st),
                    "title": c.title,
                    "artist": c.artist,
                    "album": c.album,
                    "duration": duration,
                    "modes": modes(&s),
                });
                if let (Some(obj), Value::Object(vol)) = (v.as_object_mut(), c.vol.clone()) {
                    for (k, val) in vol {
                        obj.insert(k, val);
                    }
                }
                let sig = v.to_string();
                let obj = v.as_object_mut().unwrap();
                obj.insert("position".into(), json!(position));
                obj.insert("sig".into(), json!(format!("{:x}", fxhash(&sig))));
                // Обложку отправляем только когда она изменилась (data:URL бывает ~100 КБ)
                let thumb_key = format!("{}#{}", c.key, c.thumb.as_ref().map(|t| t.len()).unwrap_or(0));
                if thumb_key != last_thumb_sent {
                    obj.insert("thumbnail".into(), json!(c.thumb.clone().unwrap_or_default()));
                    last_thumb_sent = thumb_key;
                }
                v
            }
        };

        let sig = state.get("sig").and_then(|s| s.as_str()).unwrap_or("none").to_string();
        if sig != last_sig || last_emit.elapsed() > Duration::from_secs(2) || state.get("thumbnail").is_some() {
            last_sig = sig;
            last_emit = Instant::now();
            emit(&out, state);
        }
        thread::sleep(Duration::from_millis(250));
    }
}

fn fxhash(s: &str) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for b in s.bytes() {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn with_session(prefer: &str) -> Result<Sess, String> {
    let mgr = manager()?;
    pick(&mgr, prefer).ok_or_else(|| "Нет активного плеера на ПК (включите музыку)".to_string())
}

fn wait_ok(r: windows::core::Result<windows::Foundation::IAsyncOperation<bool>>) -> Result<bool, String> {
    r.and_then(|op| op.get()).map_err(|e| format!("Плеер не ответил: {e}"))
}

pub fn command(prefer: &str, action: &str, position: Option<f64>) -> Result<(String, Value), String> {
    let s = with_session(prefer)?;
    let ok = match action {
        "play" => wait_ok(s.TryPlayAsync())?,
        "pause" => wait_ok(s.TryPauseAsync())?,
        "playpause" | "play_pause" => wait_ok(s.TryTogglePlayPauseAsync())?,
        "next" => wait_ok(s.TrySkipNextAsync())?,
        "prev" | "previous" => wait_ok(s.TrySkipPreviousAsync())?,
        "stop" => wait_ok(s.TryStopAsync())?,
        "seek" => {
            let pos = position.ok_or("Не указана позиция")?;
            let start = s
                .GetTimelineProperties()
                .and_then(|t| t.StartTime())
                .map(|t| t.Duration)
                .unwrap_or(0);
            let ticks = start + (pos.max(0.0) * TICKS) as i64;
            wait_ok(s.TryChangePlaybackPositionAsync(ticks))?
        }
        _ => return Err("Неизвестное действие".into()),
    };
    if ok {
        Ok(("ok".into(), json!({"app_id": aumid_of(&s)})))
    } else if action == "seek" {
        Err("Этот плеер не поддерживает перемотку через Windows".into())
    } else {
        Err("Плеер отклонил команду".into())
    }
}

pub fn set_mode(prefer: &str, mode: &str) -> Result<(String, Value), String> {
    let s = with_session(prefer)?;
    let c = s
        .GetPlaybackInfo()
        .and_then(|p| p.Controls())
        .map_err(|e| format!("Плеер не сообщает свои возможности: {e}"))?;
    let shuffle_ok = c.IsShuffleEnabled().unwrap_or(false);
    let repeat_ok = c.IsRepeatEnabled().unwrap_or(false);
    match mode {
        "shuffle" if !shuffle_ok => return Err("Этот плеер не поддерживает перемешивание через Windows".into()),
        "repeat" if !repeat_ok => return Err("Этот плеер не поддерживает повтор через Windows".into()),
        "normal" | "shuffle" | "repeat" => {}
        _ => return Err("Неизвестный режим".into()),
    }
    if !shuffle_ok && !repeat_ok {
        return Err("Этот плеер не поддерживает режимы воспроизведения через Windows".into());
    }
    let mut ok = true;
    if shuffle_ok {
        ok &= wait_ok(s.TryChangeShuffleActiveAsync(mode == "shuffle"))?;
    }
    if repeat_ok {
        let rep = if mode == "repeat" { MediaPlaybackAutoRepeatMode::Track } else { MediaPlaybackAutoRepeatMode::None };
        ok &= wait_ok(s.TryChangeAutoRepeatModeAsync(rep))?;
    }
    if ok {
        Ok(("ok".into(), json!({"mode": mode})))
    } else {
        Err("Плеер отклонил смену режима".into())
    }
}
