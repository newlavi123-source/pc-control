"""
PC Control — Журналирование действий и ошибок.
"""

import json
import os
import threading
import time
import traceback
from core.config import ERROR_LOG_FILE, LOG_FILE

_log_file_lock = threading.Lock()

# Ротация: раньше журналы росли бесконечно (actions_log.jsonl > 1 МБ, а /history читает его
# целиком на каждый запрос). При превышении лимита оставляем свежий «хвост» файла.
_ACTIONS_MAX_BYTES = 2 * 1024 * 1024
_ERRORS_MAX_BYTES = 1024 * 1024
_KEEP_FRACTION = 0.5
# Инициализируем 99, чтобы первая запись после старта сервера сразу проверила размер файла
_writes_since_check = {"actions": 99, "errors": 99}


def _trim_file_locked(path, max_bytes: int):
    """Обрезает файл до последних max_bytes*_KEEP_FRACTION байт по границе строки. Вызывать под _log_file_lock."""
    tmp = None
    try:
        if not path.exists() or path.stat().st_size <= max_bytes:
            return
        keep = int(max_bytes * _KEEP_FRACTION)
        with open(path, "rb") as f:
            f.seek(-keep, 2)
            tail = f.read()
        nl = tail.find(b"\n")
        if nl >= 0:
            tail = tail[nl + 1:]
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "wb") as f:
            f.write(tail)
        for attempt in range(5):
            try:
                tmp.replace(path)
                tmp = None
                break
            except PermissionError:
                if attempt < 4:
                    time.sleep(0.02)
    except Exception:
        pass
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _maybe_rotate_locked(kind: str, path, max_bytes: int):
    _writes_since_check[kind] += 1
    if _writes_since_check[kind] >= 100:
        _writes_since_check[kind] = 0
        _trim_file_locked(path, max_bytes)


def log_action(name: str, extra: dict | None = None):
    now = time.time()
    entry = {"ts": int(now), "ts_ms": int(now * 1000), "action": name}
    # Measurements (QA): which phone request caused it — X-Request-Id of the current request
    try:
        from flask import has_request_context, request
        if has_request_context():
            rid = request.headers.get("X-Request-Id")
            if rid:
                entry["rid"] = str(rid)[:64]
    except Exception:
        pass
    if extra:
        entry.update(extra)
    try:
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with _log_file_lock:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line)
            _maybe_rotate_locked("actions", LOG_FILE, _ACTIONS_MAX_BYTES)
    except Exception as e:
        log_error("log_action", e)


def log_error(context: str, exc: Exception):
    """Пишет полный traceback в error_log.txt."""
    err_path = ERROR_LOG_FILE
    try:
        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if isinstance(exc, BaseException) else traceback.format_exc()
        with _log_file_lock:
            with open(err_path, "a", encoding="utf-8") as f:
                f.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} [{context}] ---\n")
                f.write(tb_text)
            _maybe_rotate_locked("errors", err_path, _ERRORS_MAX_BYTES)
    except Exception:
        pass


def get_history(limit: int = 500) -> list:
    if not LOG_FILE.exists() or limit <= 0:
        return []
    # Читаем с конца файла блоками по 64 КБ (не держим блокировку на разбор JSON и не грузим весь файл)
    raw_chunks = []
    try:
        with _log_file_lock:
            with open(LOG_FILE, "rb") as f:
                f.seek(0, os.SEEK_END)
                pos = f.tell()
                nl_count = 0
                block = 65536
                while pos > 0 and nl_count <= limit:
                    step = min(block, pos)
                    pos -= step
                    f.seek(pos)
                    chunk = f.read(step)
                    raw_chunks.append(chunk)
                    nl_count += chunk.count(b"\n")
    except Exception:
        return []
    if not raw_chunks:
        return []
    raw_chunks.reverse()
    text = b"".join(raw_chunks).decode("utf-8", errors="replace")
    lines = text.splitlines()
    entries = []
    for l in lines[-limit:]:
        l_str = l.strip()
        if l_str:
            try:
                entries.append(json.loads(l_str))
            except Exception:
                pass
    return list(reversed(entries))
