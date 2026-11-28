//! PC Control — media_helper.exe
//!
//! Нативный помощник медиаплеера. Запускается сервером (server.py) как дочерний процесс.
//!   * медиасессии Windows (GSMTC): что играет, статус, позиция, обложка, команды, повтор/перемешивание;
//!   * громкость конкретного приложения-плеера (Core Audio), без изменения общей громкости Windows;
//!   * мост WebSocket (127.0.0.1) для расширения Chrome «PC Control — YouTube Music».
//!
//! Протокол — JSON-строки:
//!   stdin  (сервер → helper): {"id":1,"cmd":"control","action":"next"} …
//!   stdout (helper → сервер): {"type":"gsmtc",…} {"type":"ytm",…} {"type":"result","id":1,…} …
//! Закрытие stdin (сервер завершился) — helper сразу выходит.

mod audio;
mod bridge;
mod gsmtc;

use std::io::{BufRead, Write};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;

use serde_json::{json, Value};

pub type Out = mpsc::Sender<String>;

pub struct ExtConn {
    pub id: u64,
    pub tx: mpsc::Sender<String>,
}

#[derive(Default)]
pub struct Shared {
    /// AUMID сессии, которую сейчас показываем (команды идут в неё же)
    pub selected: Mutex<String>,
    /// Подключённое расширение браузера (последнее подключившееся)
    pub ext: Mutex<Option<ExtConn>>,
}

pub fn emit(out: &Out, v: Value) {
    let _ = out.send(v.to_string());
}

pub fn log(out: &Out, msg: impl AsRef<str>) {
    emit(out, json!({"type": "log", "msg": msg.as_ref()}));
}

pub fn com_init() {
    use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
    }
}

fn result(out: &Out, id: &Value, ok: bool, message: &str, extra: Value) {
    let mut v = json!({"type": "result", "id": id, "ok": ok, "message": message});
    if let (Some(obj), Value::Object(ex)) = (v.as_object_mut(), extra) {
        for (k, val) in ex {
            obj.insert(k, val);
        }
    }
    emit(out, v);
}

fn handle_command(line: &str, shared: &Arc<Shared>, out: &Out) {
    let req: Value = match serde_json::from_str(line) {
        Ok(v) => v,
        Err(_) => return,
    };
    let id = req.get("id").cloned().unwrap_or(Value::Null);
    let cmd = req.get("cmd").and_then(|v| v.as_str()).unwrap_or("").to_string();

    match cmd.as_str() {
        "ping" => result(out, &id, true, "pong", json!({"version": env!("CARGO_PKG_VERSION")})),
        "ytm" => {
            // Команда для расширения браузера (YouTube Music)
            let payload = req.get("payload").cloned().unwrap_or(json!({}));
            let guard = shared.ext.lock().unwrap_or_else(|e| e.into_inner());
            match guard.as_ref() {
                Some(conn) => {
                    let mut msg = json!({"type": "cmd", "id": id});
                    if let (Some(obj), Value::Object(p)) = (msg.as_object_mut(), payload) {
                        for (k, val) in p {
                            if k != "type" && k != "id" {
                                obj.insert(k, val);
                            }
                        }
                    }
                    if conn.tx.send(msg.to_string()).is_err() {
                        result(out, &id, false, "Расширение браузера отключилось", json!({}));
                    }
                }
                None => result(out, &id, false, "Расширение браузера не подключено", json!({})),
            }
        }
        "control" | "mode" | "volume" => {
            // WinRT/COM-вызовы — в отдельном потоке: зависший плеер не блокирует остальные команды
            let shared = shared.clone();
            let out = out.clone();
            thread::spawn(move || {
                com_init();
                let prefer = shared.selected.lock().unwrap_or_else(|e| e.into_inner()).clone();
                let res = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| match cmd.as_str() {
                    "control" => {
                        let action = req.get("action").and_then(|v| v.as_str()).unwrap_or("");
                        let pos = req.get("position").and_then(|v| v.as_f64());
                        gsmtc::command(&prefer, action, pos)
                    }
                    "mode" => {
                        let mode = req.get("mode").and_then(|v| v.as_str()).unwrap_or("normal");
                        gsmtc::set_mode(&prefer, mode)
                    }
                    _ => {
                        let app = req.get("app").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).unwrap_or(&prefer).to_string();
                        let pct = req.get("percent").and_then(|v| v.as_f64()).map(|p| p.clamp(0.0, 100.0).round() as u32);
                        let mute = req.get("mute").and_then(|v| v.as_bool());
                        audio::set_app_volume(&app, pct, mute)
                    }
                }));
                match res {
                    Ok(Ok((msg, extra))) => result(&out, &id, true, &msg, extra),
                    Ok(Err(msg)) => result(&out, &id, false, &msg, json!({})),
                    Err(_) => result(&out, &id, false, "Внутренняя ошибка помощника", json!({})),
                }
            });
        }
        _ => result(out, &id, false, "Неизвестная команда", json!({})),
    }
}

fn main() {
    let mut ws_port: u16 = 5017;
    let args: Vec<String> = std::env::args().collect();
    let mut i = 1;
    while i < args.len() {
        if args[i] == "--ws-port" && i + 1 < args.len() {
            ws_port = args[i + 1].parse().unwrap_or(5017);
            i += 1;
        }
        i += 1;
    }

    let (out_tx, out_rx) = mpsc::channel::<String>();
    // Единственный писатель stdout: строки не перемешиваются между потоками
    thread::spawn(move || {
        let stdout = std::io::stdout();
        for line in out_rx {
            let mut lock = stdout.lock();
            if lock.write_all(line.as_bytes()).is_err() || lock.write_all(b"\n").is_err() || lock.flush().is_err() {
                std::process::exit(0); // сервер закрыл канал
            }
        }
    });

    let shared = Arc::new(Shared::default());
    emit(&out_tx, json!({"type": "hello", "version": env!("CARGO_PKG_VERSION"), "ws_port": ws_port}));

    {
        let (s, o) = (shared.clone(), out_tx.clone());
        thread::spawn(move || bridge::serve(ws_port, s, o));
    }
    {
        let (s, o) = (shared.clone(), out_tx.clone());
        thread::spawn(move || loop {
            // Опрос медиасессий; при панике (не должна случаться) — перезапуск цикла
            let (s2, o2) = (s.clone(), o.clone());
            let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || gsmtc::state_loop(s2, o2)));
            if r.is_err() {
                log(&o, "state_loop panic, restart");
                thread::sleep(std::time::Duration::from_secs(1));
            }
        });
    }

    let stdin = std::io::stdin();
    for line in stdin.lock().lines() {
        match line {
            Ok(l) => {
                let l = l.trim();
                if !l.is_empty() && l.len() < 64 * 1024 {
                    handle_command(l, &shared, &out_tx);
                }
            }
            Err(_) => break,
        }
    }
    std::process::exit(0);
}
