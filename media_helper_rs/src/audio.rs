//! Громкость конкретного приложения (аудиосессии Windows, как в «Микшере громкости»).
//! Сессия плеера находится по его AppUserModelId из медиасессии. Если найти не удалось —
//! честная ошибка; общая громкость Windows НЕ трогается (раньше трогалась).

use serde_json::{json, Value};
use windows::core::{Interface, PWSTR};
use windows::Win32::Foundation::{CloseHandle, BOOL, FALSE, S_OK};
use windows::Win32::Media::Audio::{
    eRender, IAudioSessionControl2, IAudioSessionManager2, IMMDeviceEnumerator, ISimpleAudioVolume,
    MMDeviceEnumerator, DEVICE_STATE_ACTIVE,
};
use windows::Win32::System::Com::{CoCreateInstance, CoTaskMemFree, CLSCTX_ALL};
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};

pub struct AppSession {
    pub exe: String,   // имя exe без расширения, в нижнем регистре
    pub ident: String, // идентификатор сессии (содержит путь exe или имя пакета Store)
    pub vol: ISimpleAudioVolume,
}

fn exe_name(pid: u32) -> String {
    unsafe {
        let h = match OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid) {
            Ok(h) => h,
            Err(_) => return String::new(),
        };
        let mut buf = [0u16; 1024];
        let mut size = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, PWSTR(buf.as_mut_ptr()), &mut size).is_ok();
        let _ = CloseHandle(h);
        if !ok {
            return String::new();
        }
        let path = String::from_utf16_lossy(&buf[..size as usize]);
        let file = path.rsplit('\\').next().unwrap_or("").to_lowercase();
        file.trim_end_matches(".exe").to_string()
    }
}

pub fn list_sessions() -> Vec<AppSession> {
    let mut out = Vec::new();
    unsafe {
        let en: IMMDeviceEnumerator = match CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) {
            Ok(e) => e,
            Err(_) => return out,
        };
        let devs = match en.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE) {
            Ok(d) => d,
            Err(_) => return out,
        };
        let n = devs.GetCount().unwrap_or(0);
        for i in 0..n {
            let Ok(dev) = devs.Item(i) else { continue };
            let Ok(mgr) = dev.Activate::<IAudioSessionManager2>(CLSCTX_ALL, None) else { continue };
            let Ok(se) = mgr.GetSessionEnumerator() else { continue };
            let cnt = se.GetCount().unwrap_or(0);
            for j in 0..cnt {
                let Ok(ctl) = se.GetSession(j) else { continue };
                let Ok(ctl2) = ctl.cast::<IAudioSessionControl2>() else { continue };
                if ctl2.IsSystemSoundsSession() == S_OK {
                    continue;
                }
                let pid = ctl2.GetProcessId().unwrap_or(0);
                let ident = match ctl2.GetSessionIdentifier() {
                    Ok(p) => {
                        let s = p.to_string().unwrap_or_default();
                        CoTaskMemFree(Some(p.0 as *const _));
                        s
                    }
                    Err(_) => String::new(),
                };
                let Ok(vol) = ctl.cast::<ISimpleAudioVolume>() else { continue };
                let exe = if pid != 0 { exe_name(pid) } else { String::new() };
                out.push(AppSession { exe, ident: ident.to_lowercase(), vol });
            }
        }
    }
    out
}

/// Соответствует ли аудиосессия приложению с данным AppUserModelId.
///   Spotify.exe / Chrome / MSEdge                       → по имени exe;
///   Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic → по имени пакета Store в идентификаторе;
///   308046B0AF4A39CB (так Firefox называет себя)         → firefox.
pub fn matches(aumid: &str, s: &AppSession) -> bool {
    let a = aumid.trim().to_lowercase();
    if a.is_empty() {
        return false;
    }
    if let Some((pfn, _)) = a.split_once('!') {
        // Семейство пакета: «Имя_издатель». В идентификаторе — полное имя «Имя_версия_арх__издатель».
        if let Some((name, publisher)) = pfn.rsplit_once('_') {
            return s.ident.contains(name) && s.ident.contains(publisher);
        }
        return s.ident.contains(pfn);
    }
    let stem = a.rsplit('\\').next().unwrap_or(&a).trim_end_matches(".exe").to_string();
    if s.exe.is_empty() {
        return false;
    }
    if stem.len() == 16 && stem.chars().all(|c| c.is_ascii_hexdigit()) {
        return s.exe == "firefox";
    }
    if s.exe == stem {
        return true;
    }
    (s.exe.len() >= 4 && stem.contains(&s.exe)) || (stem.len() >= 4 && s.exe.contains(&stem))
}

pub fn get_app_volume(aumid: &str) -> Option<(u32, bool)> {
    let sessions = list_sessions();
    let s = sessions.iter().find(|s| matches(aumid, s))?;
    unsafe {
        let v = s.vol.GetMasterVolume().ok()?;
        let m = s.vol.GetMute().ok()?.as_bool();
        Some(((v * 100.0).round() as u32, m))
    }
}

pub fn set_app_volume(aumid: &str, percent: Option<u32>, mute: Option<bool>) -> Result<(String, Value), String> {
    if aumid.is_empty() {
        return Err("Нет активного плеера на ПК".into());
    }
    let sessions = list_sessions();
    let matched: Vec<&AppSession> = sessions.iter().filter(|s| matches(aumid, s)).collect();
    if matched.is_empty() {
        return Err("Плеер ещё не выводит звук — громкость приложения пока недоступна".into());
    }
    let (mut pct, mut muted) = (0u32, false);
    unsafe {
        for s in &matched {
            if let Some(p) = percent {
                let _ = s.vol.SetMasterVolume(p.min(100) as f32 / 100.0, std::ptr::null());
            }
            if let Some(m) = mute {
                let _ = s.vol.SetMute(BOOL::from(m), std::ptr::null());
            }
        }
        if let Ok(v) = matched[0].vol.GetMasterVolume() {
            pct = (v * 100.0).round() as u32;
        }
        if let Ok(m) = matched[0].vol.GetMute() {
            muted = m.as_bool();
        }
    }
    Ok((format!("Громкость плеера: {pct}%"), json!({"percent": pct, "muted": muted, "sessions": matched.len()})))
}
