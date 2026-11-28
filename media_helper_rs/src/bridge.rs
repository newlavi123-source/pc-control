//! Мост WebSocket для расширения браузера «PC Control — YouTube Music».
//! Слушает только 127.0.0.1. Принимает подключения только от расширений браузера
//! (заголовок Origin: chrome-extension:// / moz-extension://): обычный сайт не может подделать
//! Origin, поэтому веб-страницы не получат доступ к управлению музыкой.

use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{mpsc, Arc};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tungstenite::handshake::server::{ErrorResponse, Request, Response};
use tungstenite::protocol::WebSocketConfig;
use tungstenite::{http, Message};

use crate::{emit, log, ExtConn, Out, Shared};

static NEXT_ID: AtomicU64 = AtomicU64::new(1);
static ACTIVE_CONNS: AtomicUsize = AtomicUsize::new(0);
const MAX_CONNS: usize = 8;

struct ConnGuard;

impl Drop for ConnGuard {
    fn drop(&mut self) {
        ACTIVE_CONNS.fetch_sub(1, Ordering::AcqRel);
    }
}

pub fn serve(port: u16, shared: Arc<Shared>, out: Out) {
    let listener = loop {
        match TcpListener::bind(("127.0.0.1", port)) {
            Ok(l) => break l,
            Err(e) => {
                log(&out, format!("ws bind 127.0.0.1:{port} failed: {e}; retry in 5s"));
                thread::sleep(Duration::from_secs(5));
            }
        }
    };
    for stream in listener.incoming() {
        if let Ok(s) = stream {
            let acquired = ACTIVE_CONNS.fetch_update(Ordering::AcqRel, Ordering::Acquire, |n| {
                if n < MAX_CONNS { Some(n + 1) } else { None }
            });
            if acquired.is_err() {
                drop(s);
                continue;
            }
            let (sh, o) = (shared.clone(), out.clone());
            thread::spawn(move || {
                let _guard = ConnGuard;
                handle(s, sh, o);
            });
        }
    }
}

fn origin_allowed(origin: &str) -> bool {
    origin.starts_with("chrome-extension://") || origin.starts_with("moz-extension://") || origin.starts_with("extension://")
}

fn handle(stream: TcpStream, shared: Arc<Shared>, out: Out) {
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let cb = |req: &Request, resp: Response| -> Result<Response, ErrorResponse> {
        let origin = req.headers().get("Origin").and_then(|v| v.to_str().ok()).unwrap_or("");
        if origin_allowed(origin) {
            Ok(resp)
        } else {
            let mut r = http::Response::new(Some("Only the PC Control browser extension may connect".to_string()));
            *r.status_mut() = http::StatusCode::FORBIDDEN;
            Err(r)
        }
    };
    let mut ws_cfg = WebSocketConfig::default();
    ws_cfg.max_message_size = Some(2 * 1024 * 1024);
    ws_cfg.max_frame_size = Some(1 * 1024 * 1024);
    let mut ws = match tungstenite::accept_hdr_with_config(stream, cb, Some(ws_cfg)) {
        Ok(ws) => ws,
        Err(_) => return,
    };
    let _ = ws.get_ref().set_read_timeout(Some(Duration::from_millis(40)));

    let id = NEXT_ID.fetch_add(1, Ordering::Relaxed);
    let (tx, rx) = mpsc::channel::<String>();
    *shared.ext.lock().unwrap_or_else(|e| e.into_inner()) = Some(ExtConn { id, tx });
    emit(&out, json!({"type": "ext", "connected": true}));

    let mut last_rx = Instant::now();
    'conn: loop {
        match ws.read() {
            Ok(Message::Text(t)) => {
                last_rx = Instant::now();
                if t.len() > 2 * 1024 * 1024 {
                    continue;
                }
                if let Ok(v) = serde_json::from_str::<Value>(&t) {
                    match v.get("type").and_then(|x| x.as_str()) {
                        // Состояние YouTube Music и ответы на команды — серверу как есть
                        Some("state") => emit(&out, json!({"type": "ytm", "state": v.get("state").cloned().unwrap_or(Value::Null)})),
                        Some("result") => {
                            let mut r = v.clone();
                            r["type"] = json!("result");
                            emit(&out, r);
                        }
                        Some("ping") => {
                            let _ = ws.send(Message::Text(json!({"type": "pong"}).to_string()));
                        }
                        _ => {}
                    }
                }
            }
            Ok(Message::Close(_)) => break,
            Ok(_) => last_rx = Instant::now(),
            Err(tungstenite::Error::Io(e))
                if e.kind() == std::io::ErrorKind::WouldBlock || e.kind() == std::io::ErrorKind::TimedOut => {}
            Err(_) => break,
        }
        // Расширение шлёт состояние/пинг минимум раз в 10 с; тишина 30 с — соединение мертво
        if last_rx.elapsed() > Duration::from_secs(30) {
            break;
        }
        // Если подключилось более новое расширение (другой профиль/перезапуск) — это соединение лишнее
        if shared.ext.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(|c| c.id) != Some(id) {
            break;
        }
        loop {
            match rx.try_recv() {
                Ok(m) => {
                    if ws.send(Message::Text(m)).is_err() {
                        break 'conn;
                    }
                }
                Err(mpsc::TryRecvError::Empty) => break,
                Err(mpsc::TryRecvError::Disconnected) => break 'conn,
            }
        }
    }
    let _ = ws.close(None);
    let mut g = shared.ext.lock().unwrap_or_else(|e| e.into_inner());
    if g.as_ref().map(|c| c.id) == Some(id) {
        *g = None;
        drop(g);
        emit(&out, json!({"type": "ext", "connected": false}));
    }
}
