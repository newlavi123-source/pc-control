"""
PC Control — Модуль управления системной громкостью и аудио-микшером приложений.
"""

import math
import threading
import time
from flask import Blueprint, jsonify, request
from core.auth import check_token
from core.config import is_safe_test_mode
from core.logger import log_action, log_error

volume_bp = Blueprint("volume", __name__)

_vol_cache_lock = threading.Lock()
_vol_cache = {"percent": None, "muted": None, "ts": 0.0, "gen": 0}
_vol_cache_ttl = 0.5  # кэш на 500мс для ускорения повторных запросов громкости
_safe_vol_state = {"percent": 50, "muted": False}
_com_tls = threading.local()


def _parse_mute_flag(val, default: bool = True) -> int:
    if val is None:
        return 1 if default else 0
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)):
        return 1 if val != 0 else 0
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("0", "false", "no", "off", ""):
            return 0
        if s in ("1", "true", "yes", "on"):
            return 1
    return 1 if bool(val) else 0


def _ensure_com():
    import comtypes

    if not getattr(_com_tls, "initialized", False):
        try:
            # Явно COINIT_MULTITHREADED (0): потоки запросов не должны становиться STA без цикла сообщений.
            comtypes.CoInitializeEx(getattr(comtypes, "COINIT_MULTITHREADED", 0))
        except OSError as e:
            if getattr(e, "winerror", None) != -2147417850:  # RPC_E_CHANGED_MODE
                raise
        _com_tls.initialized = True


def _reset_com_endpoint():
    _com_tls.cached_dev_id = None
    _com_tls.cached_vol = None
    _com_tls.enumerator = None


def _get_audio_sessions():
    from pycaw.pycaw import AudioUtilities

    _ensure_com()
    try:
        return list(AudioUtilities.GetAllSessions())
    except Exception:
        return []


def _volume_interface():
    """Fast direct IMMDeviceEnumerator -> GetDefaultAudioEndpoint -> cached IAudioEndpointVolume
    (~0.25 ms instead of AudioUtilities.GetSpeakers()/CreateDevice() which takes 15-60 ms iterating
    50-100 PnP device properties on every call). Automatically refreshes on default-device hot-swap."""
    import comtypes
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    _ensure_com()
    try:
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IMMDeviceEnumerator

        enum = getattr(_com_tls, "enumerator", None)
        if enum is None:
            enum = comtypes.CoCreateInstance(
                CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
            )
            _com_tls.enumerator = enum
        # eRender = 0, eMultimedia = 1
        raw_dev = enum.GetDefaultAudioEndpoint(0, 1)
        if raw_dev is None:
            raise OSError(-2147023728, "No default audio endpoint")
        dev_id = raw_dev.GetId()
        cached_vol = getattr(_com_tls, "cached_vol", None)
        if cached_vol is not None and getattr(_com_tls, "cached_dev_id", None) == dev_id:
            return cached_vol
        interface = raw_dev.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        vol = interface.QueryInterface(IAudioEndpointVolume)
        _com_tls.cached_dev_id = dev_id
        _com_tls.cached_vol = vol
        return vol
    except Exception as fast_err:
        _reset_com_endpoint()
        if is_audio_device_unavailable(fast_err):
            raise
        # Safe fallback to AudioUtilities.GetSpeakers (e.g. if mocked in tests)
        device = AudioUtilities.GetSpeakers()
        if device is None:
            err = OSError("No default audio device")
            err.hresult = -2147023728
            raise err
        if hasattr(device, "EndpointVolume"):
            return device.EndpointVolume
        interface = device.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
        return interface.QueryInterface(IAudioEndpointVolume)


# HRESULT «аудиоустройство недоступно»: устройство вывода отключено/сломано/переключается
_DEVICE_UNAVAILABLE_HRESULTS = {
    -2147024865,  # 0x8007001F ERROR_GEN_FAILURE
    -2147024875,  # 0x80070015 ERROR_NOT_READY
    -2147023728,  # 0x80070490 E_NOTFOUND
    -2147023174,  # 0x800706BA RPC_S_SERVER_UNAVAILABLE
    -2004287484,  # 0x88890004 AUDCLNT_E_DEVICE_INVALIDATED
    -2004287473,  # 0x8889000F AUDCLNT_E_ENDPOINT_CREATE_FAILED
    -2004287472,  # 0x88890010 AUDCLNT_E_SERVICE_NOT_RUNNING
    -2004287450,  # 0x88890026 AUDCLNT_E_RESOURCES_INVALIDATED
}
DEVICE_UNAVAILABLE_MSG = "Аудиоустройство Windows недоступно (отключено или не работает)"
_LOG_THROTTLE_SEC = 300.0
_last_device_log = {}
_log_throttle_lock = threading.Lock()


def is_audio_device_unavailable(e: BaseException) -> bool:
    code = getattr(e, "hresult", None)
    if code is None and getattr(e, "args", None):
        code = e.args[0]
    if isinstance(code, int):
        if code > 0x7FFFFFFF:
            code -= 1 << 32
        return code in _DEVICE_UNAVAILABLE_HRESULTS
    return False


def _volume_error_response(where: str, e: Exception):
    """Ответ на ошибку громкости: недоступное устройство — 503 без трассировки (раз в 5 мин в журнал)."""
    if is_audio_device_unavailable(e):
        now = time.monotonic()
        should_log = False
        with _log_throttle_lock:
            if now - _last_device_log.get(where, -_LOG_THROTTLE_SEC) >= _LOG_THROTTLE_SEC:
                _last_device_log[where] = now
                should_log = True
        if should_log:
            log_error(where, e)
        return jsonify({"message": DEVICE_UNAVAILABLE_MSG, "device_unavailable": True}), 503
    log_error(where, e)
    return jsonify({"message": f"Ошибка: {e}"}), 500


def _with_volume_retry(fn):
    try:
        return fn(_volume_interface())
    except Exception as first_err:
        _reset_com_endpoint()
        # Only sleep briefly on transient invalidation; avoid stalling all threads under a global lock.
        code = getattr(first_err, "hresult", None)
        if code is None and getattr(first_err, "args", None) and isinstance(first_err.args[0], int):
            code = first_err.args[0]
        if code == -2004287484:  # AUDCLNT_E_DEVICE_INVALIDATED (hot-swap)
            time.sleep(0.05)
        return fn(_volume_interface())


def _get_cached_volume():
    if is_safe_test_mode():
        return _safe_vol_state["percent"], _safe_vol_state["muted"]
    now = time.monotonic()
    with _vol_cache_lock:
        if _vol_cache["percent"] is not None and (now - _vol_cache["ts"]) < _vol_cache_ttl:
            return _vol_cache["percent"], _vol_cache["muted"]
        gen_before = _vol_cache["gen"]

    def read(vol):
        return round(vol.GetMasterVolumeLevelScalar() * 100), bool(vol.GetMute())

    percent, is_muted = _with_volume_retry(read)
    with _vol_cache_lock:
        if _vol_cache["gen"] == gen_before:
            _vol_cache["percent"] = percent
            _vol_cache["muted"] = is_muted
            _vol_cache["ts"] = time.monotonic()
    return percent, is_muted


def _invalidate_volume_cache(percent: int | None = None, muted: bool | None = None):
    with _vol_cache_lock:
        _vol_cache["gen"] += 1
        if percent is None and muted is None:
            _vol_cache["ts"] = 0.0
        else:
            if percent is not None:
                _vol_cache["percent"] = percent
            if muted is not None:
                _vol_cache["muted"] = muted
            if _vol_cache["percent"] is not None and _vol_cache["muted"] is not None:
                _vol_cache["ts"] = time.monotonic()
            else:
                _vol_cache["ts"] = 0.0


@volume_bp.route("/volume", methods=["GET"])
def get_volume_route():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    try:
        percent, is_muted = _get_cached_volume()
        return jsonify({"percent": percent, "muted": is_muted})
    except Exception as e:
        return _volume_error_response("get_volume", e)


@volume_bp.route("/volume", methods=["POST"])
def set_volume_route():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    try:
        raw_val = data.get("percent", 50)
        if raw_val is None:
            return jsonify({"message": "Некорректное значение громкости"}), 400
        v = float(raw_val)
        if math.isnan(v) or math.isinf(v):
            return jsonify({"message": "Некорректное значение громкости"}), 400
        percent = max(0, min(100, int(round(v))))
    except (ValueError, TypeError, OverflowError):
        return jsonify({"message": "Некорректное значение громкости"}), 400
    try:
        if is_safe_test_mode():
            _safe_vol_state["percent"] = percent
        else:
            _with_volume_retry(lambda vol: vol.SetMasterVolumeLevelScalar(percent / 100, None))
            _invalidate_volume_cache(percent=percent)
        log_action("set_volume", {"percent": percent})
        return jsonify({"message": f"Громкость: {percent}%"})
    except Exception as e:
        return _volume_error_response("set_volume", e)


@volume_bp.route("/mute", methods=["POST"])
def mute():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    state = _parse_mute_flag(data.get("mute", True), default=True)
    try:
        if is_safe_test_mode():
            _safe_vol_state["muted"] = bool(state)
        else:
            _with_volume_retry(lambda vol: vol.SetMute(state, None))
            _invalidate_volume_cache(muted=bool(state))
        log_action("mute" if state else "unmute")
        return jsonify({"message": "Звук выключен" if state else "Звук включён"})
    except Exception as e:
        return _volume_error_response("mute", e)


@volume_bp.route("/app_volumes")
def app_volumes():
    """Список аудио-сессий приложений с их индивидуальной громкостью."""
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    try:
        sessions = _get_audio_sessions()
        result = []
        seen_pids = set()
        for s in sessions:
            try:
                if not s.Process:
                    continue
                pid = s.Process.pid
                if pid in seen_pids:
                    continue
                name = s.Process.name()
                vol = s.SimpleAudioVolume
                pct = round(vol.GetMasterVolume() * 100)
                is_muted = bool(vol.GetMute())
                seen_pids.add(pid)
                result.append({
                    "pid": pid,
                    "name": name,
                    "percent": pct,
                    "muted": is_muted,
                })
            except Exception:
                continue  # skip exiting / protected / stale COM audio sessions
        result.sort(key=lambda p: p["name"].lower())
        return jsonify(result)
    except Exception as e:
        return _volume_error_response("app_volumes", e)


@volume_bp.route("/app_volume", methods=["POST"])
def set_app_volume():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    raw_pid = data.get("pid")
    if raw_pid is None or isinstance(raw_pid, bool):
        return jsonify({"message": "Некорректный PID"}), 400
    try:
        pid = int(raw_pid)
    except (ValueError, TypeError, OverflowError):
        return jsonify({"message": "Некорректный PID"}), 400
    try:
        raw_val = data.get("percent", 50)
        if raw_val is None:
            return jsonify({"message": "Некорректное значение громкости"}), 400
        v = float(raw_val)
        if math.isnan(v) or math.isinf(v):
            return jsonify({"message": "Некорректное значение громкости"}), 400
        percent = max(0, min(100, int(round(v))))
    except (ValueError, TypeError, OverflowError):
        return jsonify({"message": "Некорректное значение громкости"}), 400
    try:
        matched_name = None
        for s in _get_audio_sessions():
            try:
                if s.Process and s.Process.pid == pid:
                    if not is_safe_test_mode():
                        s.SimpleAudioVolume.SetMasterVolume(percent / 100, None)
                    if matched_name is None:
                        matched_name = s.Process.name()
            except Exception:
                continue
        if matched_name is not None:
            log_action("set_app_volume", {"pid": pid, "name": matched_name, "percent": percent})
            return jsonify({"message": f"{matched_name}: {percent}%"})
        return jsonify({"message": "Приложение не найдено среди аудио-сессий"}), 404
    except Exception as e:
        return _volume_error_response("set_app_volume", e)


@volume_bp.route("/app_volume/mute", methods=["POST"])
def mute_app_volume():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    raw_pid = data.get("pid")
    if raw_pid is None or isinstance(raw_pid, bool):
        return jsonify({"message": "Некорректный PID"}), 400
    try:
        pid = int(raw_pid)
    except (ValueError, TypeError, OverflowError):
        return jsonify({"message": "Некорректный PID"}), 400
    state = _parse_mute_flag(data.get("mute", True), default=True)
    try:
        matched_name = None
        for s in _get_audio_sessions():
            try:
                if s.Process and s.Process.pid == pid:
                    if not is_safe_test_mode():
                        s.SimpleAudioVolume.SetMute(state, None)
                    if matched_name is None:
                        matched_name = s.Process.name()
            except Exception:
                continue
        if matched_name is not None:
            log_action("mute_app" if state else "unmute_app", {"pid": pid, "name": matched_name})
            return jsonify({"message": f"{matched_name}: {'выключен' if state else 'включён'}"})
        return jsonify({"message": "Приложение не найдено среди аудио-сессий"}), 404
    except Exception as e:
        return _volume_error_response("mute_app_volume", e)
