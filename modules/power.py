"""
PC Control — Модуль управления питанием ПК, таймером выключения и Wake-on-LAN.
"""

import binascii
import ipaddress
import json
import math
import os
import platform
import socket
import subprocess
import threading
import time
from flask import Blueprint, jsonify, request
from core.auth import check_token
from core.config import LOGS_DIR, NO_WINDOW, is_safe_test_mode, load_app_config
from core.logger import log_action, log_error
from core.winpaths import sys_exe  # QA R-14: full System32 paths

power_bp = Blueprint("power", __name__)

_shutdown_lock = threading.Lock()
_shutdown_cancel = threading.Event()
_shutdown_deadline = None  # unix timestamp срабатывания таймера
_shutdown_gen = 0
POWER_DELAY_SEC = 5  # shutdown / reboot grace period (QA P-1 / U-20)

# QA R-12: the shutdown timer survives a server restart (watchdog, update, resource guard).
# The deadline is kept in this file and restore_shutdown_timer() re-arms it at server start.
# Chosen over Windows "shutdown /s /t N": Windows cannot report the remaining time (the app shows it),
# shows its own "Windows will shut down" notice (the timer promises no warnings), refuses a second
# pending shutdown (error 1190), is cancelled by any "shutdown /a" without us knowing, and could not
# be simulated in test mode. The file keeps one state for every case and test mode stays safe.
SHUTDOWN_TIMER_FILE = LOGS_DIR / "shutdown_timer.json"
TIMER_LATE_GRACE_SEC = 60  # restart during the last minute: still shut down (right after the start)
_BOOT_TOLERANCE_SEC = 120  # a different Windows boot -> the timer is stale (the PC was restarted)


def _boot_time() -> float | None:
    try:
        import psutil
        return float(psutil.boot_time())
    except Exception:
        return None


def _save_timer_file(deadline: float, safe: bool, minutes: int) -> None:
    try:
        SHUTDOWN_TIMER_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SHUTDOWN_TIMER_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"deadline": deadline, "safe": bool(safe), "minutes": minutes,
                                   "boot_time": _boot_time(), "created": time.time()}), encoding="utf-8")
        os.replace(tmp, SHUTDOWN_TIMER_FILE)
    except Exception as e:
        log_error("shutdown_timer_save", e)


def _clear_timer_file() -> None:
    try:
        SHUTDOWN_TIMER_FILE.unlink()
    except FileNotFoundError:
        pass
    except Exception as e:
        log_error("shutdown_timer_clear", e)


def _arm_timer(deadline: float, safe: bool, minutes: int | None = None) -> None:
    """Starts the waiting thread for an absolute deadline (replaces a running timer).
    minutes given -> a new timer: also saved to SHUTDOWN_TIMER_FILE."""
    global _shutdown_deadline, _shutdown_cancel, _shutdown_gen
    with _shutdown_lock:
        _shutdown_cancel.set()
        _shutdown_gen += 1
        my_gen = _shutdown_gen
        cancel_ev = threading.Event()
        _shutdown_cancel = cancel_ev
        _shutdown_deadline = deadline
        if minutes is not None:
            _save_timer_file(deadline, safe, minutes)
    threading.Thread(
        target=_delayed_shutdown,
        args=(deadline, my_gen, cancel_ev, safe),
        name="shutdown-timer",
        daemon=True,
    ).start()


def restore_shutdown_timer() -> float | None:
    """Re-arms a timer saved before a server restart (called once at server start).
    A deadline more than TIMER_LATE_GRACE_SEC in the past, or one from another Windows boot, is
    discarded: the PC must never shut down unexpectedly long after the moment the user chose.
    Returns the restored deadline or None."""
    try:
        data = json.loads(SHUTDOWN_TIMER_FILE.read_text(encoding="utf-8"))
        deadline = float(data["deadline"])
        safe = bool(data.get("safe", False))
    except FileNotFoundError:
        return None
    except Exception:
        _clear_timer_file()  # damaged file
        return None
    now = time.time()
    saved_boot = data.get("boot_time")
    cur_boot = _boot_time()
    other_boot = (isinstance(saved_boot, (int, float)) and cur_boot is not None
                  and abs(cur_boot - float(saved_boot)) > _BOOT_TOLERANCE_SEC)
    if other_boot or deadline < now - TIMER_LATE_GRACE_SEC or math.isnan(deadline) or deadline > now + 31536000:
        _clear_timer_file()
        log_action("shutdown_timer_discarded", {"late_sec": int(now - deadline) if deadline == deadline else None,
                                                "other_boot": bool(other_boot)})
        return None
    _arm_timer(max(deadline, now + 1), safe)  # overdue within the grace period: fire right away
    log_action("shutdown_timer_restored", {"remaining_sec": max(0, int(deadline - now)), "safe": safe})
    return deadline


def do_shutdown_now():
    if is_safe_test_mode():
        print("[SAFE_TEST_MODE] do_shutdown_now() suppressed — PC is protected.")
        return
    system = platform.system()
    if system == "Windows":
        # /t 5 without /f: open apps can still save / ask the user (no forced data loss), and a mistaken
        # tap can still be undone on the PC with "shutdown /a".
        res = subprocess.run([sys_exe("shutdown"), "/s", "/t", str(POWER_DELAY_SEC)], check=False,
                             timeout=5, creationflags=NO_WINDOW)
        if res.returncode != 0:
            raise RuntimeError(f"shutdown.exe exited with code {res.returncode}")
    elif system == "Darwin":
        subprocess.run(["osascript", "-e", 'tell app "System Events" to shut down'], check=False, timeout=5)
    else:
        subprocess.run(["sudo", "shutdown", "now"], check=False, timeout=5)


def _delayed_shutdown(deadline: float, my_gen: int, cancel_ev: threading.Event, safe_scheduled: bool = False):
    global _shutdown_deadline
    # Check wall-clock deadline periodically so system sleep/resume doesn't silently drift and
    # unexpectedly shut down the PC hours later.
    while True:
        rem = deadline - time.time()
        if rem <= 0:
            break
        if cancel_ev.wait(min(rem, 15.0)):
            return
    with _shutdown_lock:
        if cancel_ev.is_set() or _shutdown_gen != my_gen:
            return
        _shutdown_deadline = None
        _clear_timer_file()
    # If the PC woke from long sleep way past the deadline, discard instead of shutting down unexpectedly.
    if time.time() - deadline > TIMER_LATE_GRACE_SEC:
        log_action("shutdown_timer_discarded", {"late_sec": int(time.time() - deadline), "after_sleep": True})
        return
    if safe_scheduled or is_safe_test_mode():
        log_action("shutdown_after_timer")
        return
    do_shutdown_now()
    log_action("shutdown_after_timer")


def _default_wol_targets() -> list[str]:
    targets = ["255.255.255.255", "192.168.0.255", "192.168.1.255"]
    try:
        cfg = load_app_config() or {}
        lan_ip = str(cfg.get("lan_ip") or "").strip()
        parts = lan_ip.split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
            if bcast not in targets:
                targets.insert(1, bcast)
            if lan_ip not in targets:
                targets.append(lan_ip)
    except Exception:
        pass
    return targets


def send_wol_magic_packet(mac_str="AA:BB:CC:DD:EE:FF", targets=None):
    """Генерирует и отправляет UDP Magic Packet на широковещательные адреса."""
    clean_mac = mac_str.replace(":", "").replace("-", "").replace(".", "").replace(" ", "").strip()
    if len(clean_mac) != 12:
        raise ValueError(f"Неверный MAC-адрес: {mac_str}")
    hw_addr = binascii.unhexlify(clean_mac)
    magic_packet = b"\xff" * 6 + hw_addr * 16

    if not targets or not isinstance(targets, (list, str)):
        targets = _default_wol_targets()
    elif isinstance(targets, str):
        targets = [t.strip() for t in targets.split(",") if t.strip()]
    else:
        targets = [str(t).strip() for t in targets if isinstance(t, (str, int, float)) and str(t).strip()]
        if not targets:
            targets = _default_wol_targets()

    # Validate IPv4 targets and cap list size to prevent blocking DNS DoS / UDP amplification
    validated = []
    for t in targets[:10]:
        try:
            addr = ipaddress.IPv4Address(t)
            validated.append(str(addr))
        except ValueError:
            raise ValueError(f"Некорректный IP-адрес WOL: {t}")
    targets = validated or _default_wol_targets()

    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(3):
            for t in targets:
                for port in (9, 7):
                    try:
                        s.sendto(magic_packet, (t, port))
                        sent += 1
                    except Exception:
                        pass
            time.sleep(0.05)
    return sent


@power_bp.route("/action", methods=["POST"])
def action():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    act = data.get("action", "")

    if is_safe_test_mode():
        if act in ("shutdown", "sleep", "reboot", "lock"):
            log_action(act)
            return jsonify({"message": f"[SAFE_MODE] Команда '{act}' успешно сымитирована (система защищена)"})

    system = platform.system()
    try:
        if act == "shutdown":
            do_shutdown_now()
            log_action("shutdown")
            return jsonify({"message": "Команда выключения отправлена"})

        elif act == "sleep":
            if system == "Windows":
                # Direct Win32 SetSuspendState(bHibernate=0, bForce=0, bWakeupEventsDisabled=0)
                # in a short delayed thread: rundll32 passed a non-zero HWND causing Hibernation and
                # blocked the HTTP response until the PC woke back up.
                def _do_sleep():
                    time.sleep(0.15)
                    try:
                        import ctypes
                        from ctypes import wintypes
                        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
                        powrprof.SetSuspendState.argtypes = [wintypes.BOOLEAN, wintypes.BOOLEAN, wintypes.BOOLEAN]
                        powrprof.SetSuspendState.restype = wintypes.BOOLEAN
                        powrprof.SetSuspendState(0, 0, 0)
                    except Exception as ex:
                        log_error("sleep_async", ex)
                threading.Thread(target=_do_sleep, name="pc-sleep", daemon=True).start()
            elif system == "Darwin":
                subprocess.run(["pmset", "sleepnow"], check=False, timeout=5)
            else:
                subprocess.run(["systemctl", "suspend"], check=False, timeout=5)
            log_action("sleep")
            return jsonify({"message": "Команда сна отправлена"})

        elif act == "reboot":
            if system == "Windows":
                res = subprocess.run([sys_exe("shutdown"), "/r", "/t", str(POWER_DELAY_SEC)], check=False,
                                     timeout=5, creationflags=NO_WINDOW)
                if res.returncode != 0:
                    return jsonify({"message": f"Ошибка перезагрузки (код {res.returncode})"}), 500
            elif system == "Darwin":
                subprocess.run(["osascript", "-e", 'tell app "System Events" to restart'], check=False, timeout=5)
            else:
                subprocess.run(["sudo", "reboot"], check=False, timeout=5)
            log_action("reboot")
            return jsonify({"message": "Команда перезагрузки отправлена"})

        elif act == "lock":
            if system == "Windows":
                import ctypes
                from ctypes import wintypes
                from modules.system import _attach_input_desktop
                _attach_input_desktop()
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.LockWorkStation.argtypes = []
                u32.LockWorkStation.restype = wintypes.BOOL
                if not u32.LockWorkStation():
                    return jsonify({"message": "Не удалось заблокировать экран"}), 500
            elif system == "Darwin":
                subprocess.run(
                    ["osascript", "-e",
                     'tell application "System Events" to keystroke "q" using {control down, command down}'],
                    check=False, timeout=5,
                )
            else:
                subprocess.run(["loginctl", "lock-session"], check=False, timeout=5)
            log_action("lock")
            return jsonify({"message": "Экран заблокирован"})

        else:
            return jsonify({"message": "Неизвестное действие"}), 400

    except Exception as e:
        log_error("action", e)
        return jsonify({"message": f"Ошибка: {e}"}), 500


@power_bp.route("/shutdown_timer", methods=["POST"])
def shutdown_timer():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    try:
        raw_m = data.get("minutes", 0)
        if isinstance(raw_m, bool) or raw_m is None:
            return jsonify({"message": "Параметр 'minutes' должен быть положительным целым числом"}), 400
        v = float(raw_m)
        if math.isnan(v) or math.isinf(v):
            return jsonify({"message": "Параметр 'minutes' должен быть положительным целым числом"}), 400
        minutes = int(v)
    except (ValueError, TypeError, OverflowError):
        return jsonify({"message": "Параметр 'minutes' должен быть положительным целым числом"}), 400

    if minutes <= 0:
        return jsonify({"message": "Время таймера должно быть больше нуля (минут)"}), 400
    minutes = min(minutes, 525600)

    safe_req = is_safe_test_mode()
    _arm_timer(time.time() + minutes * 60, safe_req, minutes)

    log_action("schedule_shutdown", {"minutes": minutes})
    return jsonify({"message": f"ПК выключится через {minutes} мин (без предупреждений)"})


@power_bp.route("/shutdown_timer/cancel", methods=["POST"])
def cancel_shutdown_timer():
    global _shutdown_deadline, _shutdown_gen
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    with _shutdown_lock:
        _shutdown_gen += 1
        _shutdown_cancel.set()
        _shutdown_deadline = None
        _clear_timer_file()
    log_action("cancel_shutdown")
    return jsonify({"message": "Отложенное выключение отменено"})


@power_bp.route("/shutdown_timer/status")
def shutdown_timer_status():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    with _shutdown_lock:
        deadline = _shutdown_deadline
    if deadline is None:
        return jsonify({"active": False})
    remaining = int(deadline - time.time())
    if remaining <= 0:
        return jsonify({"active": False})
    return jsonify({"active": True, "remaining": remaining})


@power_bp.route("/api/wol", methods=["POST"])
def api_wake_on_lan():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not data or not isinstance(data, dict):
        return jsonify({"ok": False, "message": "Ожидается JSON с параметром 'mac'"}), 400
    mac = data.get("mac")
    if not mac or not isinstance(mac, str) or not mac.strip():
        return jsonify({"ok": False, "message": "Параметр 'mac' обязателен"}), 400
    mac = mac.strip()
    targets = data.get("targets") or _default_wol_targets()
    try:
        count = send_wol_magic_packet(mac, targets)
        log_action("wake_on_lan", {"mac": mac, "sent": count})
        return jsonify({"ok": True, "message": f"Magic Packet отправлен ({count} пакетов)", "sent": count})
    except (ValueError, binascii.Error) as e:
        return jsonify({"ok": False, "message": f"Неверный MAC-адрес: {e}"}), 400
    except Exception as e:
        log_error("wake_on_lan", e)
        return jsonify({"ok": False, "message": f"Ошибка отправки WOL: {e}"}), 500
