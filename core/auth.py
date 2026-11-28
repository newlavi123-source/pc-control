"""
PC Control — Аутентификация, rate-limiting и защита от перебора паролей.
"""

import ipaddress
import json
import math
import os
import secrets
import threading
import time
from typing import Any
from pathlib import Path
from flask import g, has_request_context, request
from core import sessions
from core.config import LOGS_DIR, get_auth_token, is_safe_test_mode, load_app_config
from core.logger import log_action

I18N_MESSAGES = {
    "ru": {
        "auth_required": "Требуется авторизация",
        "invalid_token": "Неверный пароль доступа",
        "locked_out": "Слишком много неверных попыток. Доступ заблокирован на {sec} сек.",
        "login_success": "Авторизация успешна",
        "token_rotated": "Токен доступа успешно обновлён",
        "cors_forbidden": "Доступ с этого источника (Origin) запрещён политикой CORS",
        "null_byte": "Недопустимый запрос: содержит null-байт",
        "path_traversal": "Недопустимый запрос: обнаружен path traversal ('..')",
        "internal_error": "Внутренняя ошибка сервера",
        "bad_request": "Ошибка запроса",
        "apk_not_built": "APK-файл ещё не собран",
        "apk_auth_required": "Необходима авторизация для скачивания приложения",
        "file_not_found": "Файл не найден",
        "qr_error": "Ошибка генерации QR-кода",
        "invalid_limit": "Некорректный параметр limit",
        "server_stopping": "Сервер останавливается. Автоперезапуск отключён.",
        "safe_mode_on": "включён",
        "safe_mode_off": "выключен",
        "safe_mode_msg": "Безопасный режим: {status}",
    },
    "en": {
        "auth_required": "Authentication required",
        "invalid_token": "Invalid access token",
        "locked_out": "Too many failed attempts. Access locked for {sec}s.",
        "login_success": "Authentication successful",
        "token_rotated": "Access token rotated successfully",
        "cors_forbidden": "Access from this Origin is forbidden by CORS policy",
        "null_byte": "Invalid request: contains null byte",
        "path_traversal": "Invalid request: path traversal detected ('..')",
        "internal_error": "Internal server error",
        "bad_request": "Bad request",
        "apk_not_built": "APK file has not been built yet",
        "apk_auth_required": "Authentication required to download application",
        "file_not_found": "File not found",
        "qr_error": "QR code generation error",
        "invalid_limit": "Invalid limit parameter",
        "server_stopping": "Server is stopping. Auto-restart disabled.",
        "safe_mode_on": "enabled",
        "safe_mode_off": "disabled",
        "safe_mode_msg": "Safe mode: {status}",
    },
    "uk": {
        "auth_required": "Потрібна авторизація",
        "invalid_token": "Невірний пароль доступу",
        "locked_out": "Забагато невдалих спроб. Доступ заблоковано на {sec} с.",
        "login_success": "Авторизація успішна",
        "token_rotated": "Токен доступу успішно оновлено",
        "cors_forbidden": "Доступ із цього джерела (Origin) заборонено політикою CORS",
        "null_byte": "Неприпустимий запит: містить null-байт",
        "path_traversal": "Неприпустимий запит: виявлено path traversal ('..')",
        "internal_error": "Внутрішня помилка сервера",
        "bad_request": "Помилка запиту",
        "apk_not_built": "APK-файл ще не зібрано",
        "apk_auth_required": "Потрібна авторизація для завантаження додатка",
        "file_not_found": "Файл не знайдено",
        "qr_error": "Помилка генерації QR-коду",
        "invalid_limit": "Некоректний параметр limit",
        "server_stopping": "Сервер зупиняється. Автоперезапуск вимкнено.",
        "safe_mode_on": "увімкнено",
        "safe_mode_off": "вимкнено",
        "safe_mode_msg": "Безпечний режим: {status}",
    }
}


def detect_language(req=None) -> str:
    r = req if req is not None else (request if has_request_context() else None)
    if r:
        try:
            lang_param = (r.args.get("lang") or "").strip().lower()
            if lang_param in ("ru", "en", "uk"):
                return lang_param
            # QA T-1: the app / web UI send their UI language first ("uk", "en-US,en;q=0.9" ...)
            accept = (r.headers.get("Accept-Language") or "").lower()
            for part in accept.split(","):
                tag = part.split(";")[0].strip()[:2]
                if tag in ("uk", "ru", "en"):
                    return tag
        except Exception:
            pass
    try:
        cfg = load_app_config() or {}
        cfg_lang = str(cfg.get("language", "ru")).lower()
        if cfg_lang in ("ru", "en", "uk"):
            return cfg_lang
    except Exception:
        pass
    return "ru"


def get_msg(key: str, lang: str | None = None, **kwargs) -> str:
    target_lang = lang or detect_language()
    dict_lang = I18N_MESSAGES.get(target_lang, I18N_MESSAGES["ru"])
    raw = dict_lang.get(key) or I18N_MESSAGES["en"].get(key, key)
    try:
        return raw.format(**kwargs)
    except Exception:
        return raw

LOCKOUT_FILE = LOGS_DIR / "lockouts.json"
LOCKOUT_WINDOW = 120        # окно для подсчета неудач (сек)
LOCKOUT_MAX_ATTEMPTS = 5    # лимит для внешних публичных сетей
LOCKOUT_DURATION = 180      # длительность блокировки публичных сетей (сек)
LOCKOUT_LAN_MAX = 15        # лимит для локальных сетей (защита от багов/опечаток)
LOCKOUT_LAN_DURATION = 30   # длительность блокировки локальных сетей (сек)

# Tailscale CGNAT подсеть (100.64.0.0/10)
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

LOCKOUT_MAX_DURATION = 3600  # cap of the growing lockout (s)
MIN_PASSWORD_LEN = 8         # new passwords (QA A-8 / L-13); existing shorter ones keep working

_failed_attempts: dict[str, list[float]] = {}   # ip -> [timestamps неудач]
_lockout_strikes: dict[str, int] = {}           # ip -> lockouts so far (reset by a correct password)
_locked_until: dict[str, float] = {}            # ip -> unix timestamp разблокировки
_lock_guard = threading.Lock()


_MAX_LOCKOUT_ENTRIES = 2000


def _normalize_ip(ip: str | None) -> str:
    s = str(ip or "unknown").strip()
    if not s:
        return "unknown"
    try:
        addr = ipaddress.ip_address(s)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return str(addr)
    except ValueError:
        return s.lower()


def _load_persisted_lockouts():
    try:
        if LOCKOUT_FILE.exists():
            data = json.loads(LOCKOUT_FILE.read_text(encoding="utf-8"))
            now = time.time()
            with _lock_guard:
                for ip, until in data.get("locked_until", {}).items():
                    if float(until) > now:
                        _locked_until[_normalize_ip(ip)] = float(until)
                for ip, strikes in data.get("strikes", {}).items():
                    nip = _normalize_ip(ip)
                    if nip in _locked_until and int(strikes) > 0:
                        _lockout_strikes[nip] = int(strikes)
    except Exception:
        pass


def _save_persisted_lockouts():
    tmp_file = None
    try:
        now = time.time()
        with _lock_guard:
            active_locks = {ip: until for ip, until in _locked_until.items() if until > now}
            active_strikes = {ip: _lockout_strikes[ip] for ip in active_locks if ip in _lockout_strikes}
        tmp_file = LOCKOUT_FILE.with_name(f"lockouts.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp_file.write_text(json.dumps({"locked_until": active_locks, "strikes": active_strikes}), encoding="utf-8")
        os.replace(tmp_file, LOCKOUT_FILE)
        tmp_file = None
    except Exception:
        pass
    finally:
        if tmp_file is not None:
            try:
                tmp_file.unlink(missing_ok=True)
            except OSError:
                pass


_load_persisted_lockouts()


def is_private_ip(ip: str) -> bool:
    """Определяет доверенные локальные и защищенные VPN-сети (RFC 1918 + Tailscale 100.64.0.0/10).
    Использует строгую проверку через ipaddress вместо ненадежных префиксов."""
    if not ip:
        return False
    ip_s = str(ip).strip()
    if ip_s in ("127.0.0.1", "::1", "localhost"):
        return True
    try:
        addr = ipaddress.ip_address(ip_s)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return addr.is_loopback or addr.is_private or (addr in TAILSCALE_NET)
    except ValueError:
        return False


def get_lockout_remaining(ip: str) -> int:
    nip = _normalize_ip(ip)
    with _lock_guard:
        until = _locked_until.get(nip)
        if until is None:
            return 0
        rem = until - time.time()
        return max(0, int(math.ceil(rem))) if rem > 0 else 0


def is_locked(ip: str) -> bool:
    nip = _normalize_ip(ip)
    with _lock_guard:
        until = _locked_until.get(nip)
        if until is None:
            return False
        if time.time() >= until:
            _locked_until.pop(nip, None)
            _failed_attempts.pop(nip, None)
            return False
        return True


def register_failure(ip: str):
    nip = _normalize_ip(ip)
    locked_info = None
    with _lock_guard:
        now = time.time()
        if len(_failed_attempts) > 500:
            expired_ips = [
                k for k, ts_list in _failed_attempts.items()
                if not ts_list or (now - ts_list[-1] >= LOCKOUT_WINDOW and _locked_until.get(k, 0) <= now)
            ]
            for k in expired_ips:
                _failed_attempts.pop(k, None)
                _locked_until.pop(k, None)
            while len(_failed_attempts) >= _MAX_LOCKOUT_ENTRIES:
                oldest = next(iter(_failed_attempts))
                _failed_attempts.pop(oldest, None)
        if len(_lockout_strikes) > 1000:
            for k in [k for k in _lockout_strikes if _locked_until.get(k, 0) <= now]:
                _lockout_strikes.pop(k, None)
            while len(_lockout_strikes) >= _MAX_LOCKOUT_ENTRIES:
                oldest = next(iter(_lockout_strikes))
                _lockout_strikes.pop(oldest, None)
        if len(_locked_until) >= _MAX_LOCKOUT_ENTRIES:
            for k in [k for k, u in _locked_until.items() if u <= now]:
                _locked_until.pop(k, None)
            while len(_locked_until) >= _MAX_LOCKOUT_ENTRIES:
                oldest = min(_locked_until, key=lambda k: _locked_until[k])
                _locked_until.pop(oldest, None)

        is_priv = is_private_ip(nip)
        max_att = LOCKOUT_LAN_MAX if is_priv else LOCKOUT_MAX_ATTEMPTS
        duration = LOCKOUT_LAN_DURATION if is_priv else LOCKOUT_DURATION

        attempts = [t for t in _failed_attempts.get(nip, []) if now - t < LOCKOUT_WINDOW]
        attempts.append(now)
        _failed_attempts[nip] = attempts
        if len(attempts) >= max_att:
            # QA A-8: every further lockout of the same address doubles (30 s → 1 min → … → 1 h), and
            # the attempt counter starts again — before, ~40 000 guesses a day were possible from LAN.
            strikes = _lockout_strikes.get(nip, 0)
            duration = min(LOCKOUT_MAX_DURATION, duration * (2 ** strikes))
            _lockout_strikes[nip] = strikes + 1
            _failed_attempts[nip] = []
            _locked_until[nip] = now + duration
            locked_info = {"ip": nip, "duration": duration, "strike": strikes + 1}
    if locked_info is not None:
        log_action("token_lockout", locked_info)
        _save_persisted_lockouts()


def clear_lockout(ip: str | None = None):
    nip = _normalize_ip(ip) if ip else None
    if nip and nip not in _locked_until and nip not in _failed_attempts and nip not in _lockout_strikes:
        return
    changed = False
    with _lock_guard:
        if nip:
            if nip in _locked_until:
                _locked_until.pop(nip, None)
                changed = True
            _failed_attempts.pop(nip, None)
            _lockout_strikes.pop(nip, None)
        else:
            if _locked_until:
                changed = True
            _locked_until.clear()
            _failed_attempts.clear()
            _lockout_strikes.clear()
    if changed:
        _save_persisted_lockouts()


def check_token(allow_stream_query: bool = False, count_failure: bool = True) -> bool:
    """Проверка токена из безопасных источников (X-Auth-Token, Authorization, Cookie, JSON body).
    Использует secrets.compare_digest для защиты от атак по времени (timing attacks).
    Клиентский заголовок X-Safe-Mode полностью удалён и не может влиять на аутентификацию.
    Query-параметр (?token=) по умолчанию запрещён для предотвращения утечек в URL и логи."""
    ip = request.remote_addr or "unknown"
    safe_test = is_safe_test_mode()

    if is_locked(ip):
        if safe_test and ip in ("127.0.0.1", "::1", "localhost"):
            clear_lockout(ip)
        else:
            return False

    token = None
    # 1. Заголовок X-Auth-Token
    token = request.headers.get("X-Auth-Token")
    # 2. Заголовок Authorization: Bearer <token>
    if not token:
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr.startswith("Bearer "):
            token = auth_hdr[7:].strip()
    # 3. Cookie сессии
    if not token:
        token = request.cookies.get("pc_token") or request.cookies.get("token")
    # 4. JSON body (для POST запросов — только если Content-Type: application/json, чтобы не
    # вычитывать бесконечный потоковый wsgi.input у /api/mic/stream и /api/input/stream)
    if not token and request.is_json:
        json_body = request.get_json(silent=True)
        if isinstance(json_body, dict):
            token = json_body.get("token") or json_body.get("password")

    # 5. Исключение для мультимедиа стриминга (<audio>, <img>), где браузер не может передать заголовки
    if not token and allow_stream_query:
        token = request.args.get("token") or request.args.get("ticket")

    # 6. Поддержка тестов на loopback (127.0.0.1) в safe_test_mode
    if not token and safe_test and ip in ("127.0.0.1", "::1", "localhost"):
        token = request.args.get("token")

    if not token:
        return False

    token_str = str(token).strip()
    # Per-device session token (plan 5.2): pcs1_…, checked against logs/sessions.json.
    if token_str.startswith(sessions.PREFIX):
        rec = sessions.lookup(token_str, ip)
        if rec is not None:
            try:
                g.pcc_session_id = rec.get("id")
            except Exception:
                pass
            clear_lockout(ip)
            return True
        if count_failure and not (safe_test and ip in ("127.0.0.1", "::1", "localhost")):
            register_failure(ip)
        return False

    if not legacy_password_allowed():
        # Only device tokens are accepted (config "legacy_password_auth": false).
        if count_failure and not (safe_test and ip in ("127.0.0.1", "::1", "localhost")):
            register_failure(ip)
        return False

    expected = get_auth_token()
    token_str = str(token)
    if expected and secrets.compare_digest(token_str.encode("utf-8"), expected.encode("utf-8")):
        clear_lockout(ip)
        return True
    token_str = token_str.strip('"').strip("'")
    if "%" in token_str:
        try:
            import urllib.parse
            token_str = urllib.parse.unquote(token_str)
            if expected and secrets.compare_digest(token_str.encode("utf-8"), expected.encode("utf-8")):
                clear_lockout(ip)
                return True
            token_str = token_str.strip('"').strip("'")
        except Exception:
            pass

    is_valid = bool(expected) and secrets.compare_digest(token_str.encode("utf-8"), expected.encode("utf-8"))

    if is_valid:
        clear_lockout(ip)
        return True

    # QA A-9: test mode no longer switches the brute-force protection off for everyone — only for
    # this PC itself (the test harness).
    if count_failure and not (safe_test and ip in ("127.0.0.1", "::1", "localhost")):
        register_failure(ip)

    return False


def legacy_password_allowed() -> bool:
    """The password itself is accepted as an access token (old APKs / scripts) unless
    config.json "legacy_password_auth" is false."""
    try:
        return (load_app_config() or {}).get("legacy_password_auth", True) is not False
    except Exception:
        return False


def current_session_id() -> str | None:
    """Session id of the request that passed check_token() with a device token, else None."""
    try:
        return getattr(g, "pcc_session_id", None)
    except Exception:
        return None


def password_matches(pwd: str) -> bool:
    expected = get_auth_token()
    return bool(pwd) and bool(expected) and secrets.compare_digest(str(pwd).encode("utf-8"), expected.encode("utf-8"))


# ---------- Одноразовые билеты сопряжения (Pairing Tickets) ----------
_pairing_tickets: dict[str, dict[str, Any]] = {}
_pairing_lock = threading.RLock()
PAIRING_TICKET_TTL = 300  # 5 минут


def clear_pairing_tickets() -> None:
    """Invalidates all outstanding pairing tickets (e.g. after access password rotation)."""
    with _pairing_lock:
        _pairing_tickets.clear()


def _auth_token_digest() -> str:
    import hashlib
    return hashlib.sha256((get_auth_token() or "").encode("utf-8")).hexdigest()


def create_pairing_ticket(ttl: int = PAIRING_TICKET_TTL) -> str:
    """Создаёт криптографически стойкий одноразовый билет сопряжения с ограниченным временем жизни (TTL)."""
    with _pairing_lock:
        now = time.time()
        expired = [t for t, data in _pairing_tickets.items() if data.get("expires_at", 0) <= now or data.get("used")]
        for t in expired:
            _pairing_tickets.pop(t, None)
        while len(_pairing_tickets) >= 200:
            oldest = min(_pairing_tickets, key=lambda k: _pairing_tickets[k].get("created_at", 0))
            _pairing_tickets.pop(oldest, None)

        ticket = secrets.token_urlsafe(24)
        _pairing_tickets[ticket] = {
            "created_at": now,
            "expires_at": now + max(60, ttl),
            "used": False,
            "token_hash": _auth_token_digest(),
        }
        return ticket


def is_valid_pairing_ticket(ticket: str) -> bool:
    """Билет действителен (не истёк, не погашен и пароль не менялся) — без погашения. Нужен для скачивания APK по
    QR-коду: браузер телефона только скачивает файл и не может обменять билет на cookie."""
    if not ticket or not isinstance(ticket, str):
        return False
    cur_hash = _auth_token_digest()
    with _pairing_lock:
        data = _pairing_tickets.get(ticket)
        if not data or data.get("used") or data.get("expires_at", 0) <= time.time():
            return False
        if not secrets.compare_digest(str(data.get("token_hash", "")), cur_hash):
            _pairing_tickets.pop(ticket, None)
            return False
        return True


def redeem_pairing_ticket(ticket: str) -> str | None:
    """Проверяет и погашает одноразовый билет сопряжения.
    Возвращает токен доступа при успехе или None при недействительном/истёкшем билете.
    Использованный билет немедленно инвалидируется (single-use)."""
    if not ticket or not isinstance(ticket, str):
        return None
    cur_hash = _auth_token_digest()
    with _pairing_lock:
        now = time.time()
        data = _pairing_tickets.get(ticket)
        if not data:
            return None
        if data.get("used") or data.get("expires_at", 0) <= now:
            _pairing_tickets.pop(ticket, None)
            return None
        if not secrets.compare_digest(str(data.get("token_hash", "")), cur_hash):
            _pairing_tickets.pop(ticket, None)
            return None

        data["used"] = True
        _pairing_tickets.pop(ticket, None)
        return get_auth_token()
