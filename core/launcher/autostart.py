"""Windows Startup shortcut management for PC Control Server.

Manages ``%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\PC_Control_Server.lnk``
pointing to ``runtime\\pythonw.exe -E -s "<BASE_DIR>\\scripts\\manage_server.py" autostart``
(with ``start_silent.vbs`` fallback when bundled runtime is absent).

Requires no administrator privileges (current user's Startup folder) and detects stale or
broken shortcuts pointing to moved/deleted folders so the Control Panel can repair them in
one click.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import subprocess
import threading
from pathlib import Path

from core.winpaths import sys_exe

NO_WINDOW = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
SHORTCUT_NAME = "PC_Control_Server.lnk"

_cache_lock = threading.Lock()
_inspect_cache: dict[str, tuple[tuple[int, int], dict]] = {}


def get_startup_dir() -> Path | None:
    """Return the current user's Windows Startup folder, or None on non-Windows."""
    if platform.system() != "Windows":
        return None
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 7, None, 0, buf) == 0 and buf.value:
            p = Path(buf.value)
            if p.is_dir():
                return p
    except Exception:
        pass
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        cand = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        if cand.is_dir():
            return cand
    return None


def _expected_command(base_dir: Path) -> tuple[str, str]:
    base = base_dir.resolve()
    pyw = base / "runtime" / "pythonw.exe"
    manage = base / "scripts" / "manage_server.py"
    if pyw.is_file() and manage.is_file():
        return str(pyw), f'-E -s "{manage}" autostart'
    vbs = base / "scripts" / "start_silent.vbs"
    return sys_exe("wscript.exe"), f'"{vbs}"'


def _read_shortcut_via_powershell(shortcut_path: Path) -> dict:
    """Read .lnk target, arguments, and working directory without external Python deps."""
    ps_script = (
        "$sh = New-Object -ComObject WScript.Shell; "
        "$sc = $sh.CreateShortcut($env:PCC_LNK_PATH); "
        "@{ target = [string]$sc.TargetPath; args = [string]$sc.Arguments; wd = [string]$sc.WorkingDirectory } "
        "| ConvertTo-Json -Compress"
    )
    env = dict(os.environ)
    env["PCC_LNK_PATH"] = str(shortcut_path)
    try:
        res = subprocess.run(
            [sys_exe("powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            env=env,
            creationflags=NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout.strip())
            if isinstance(data, dict):
                return {
                    "target": str(data.get("target") or ""),
                    "arguments": str(data.get("args") or ""),
                    "working_dir": str(data.get("wd") or ""),
                }
    except Exception:
        pass
    return {"target": "", "arguments": "", "working_dir": ""}


def _inspect_shortcut_cached(shortcut_path: Path) -> dict:
    try:
        st = shortcut_path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {"target": "", "arguments": "", "working_dir": ""}
    key = str(shortcut_path).lower()
    with _cache_lock:
        entry = _inspect_cache.get(key)
        if entry is not None and entry[0] == sig:
            return dict(entry[1])
    info = _read_shortcut_via_powershell(shortcut_path)
    with _cache_lock:
        _inspect_cache[key] = (sig, dict(info))
    return info


def invalidate_cache() -> None:
    with _cache_lock:
        _inspect_cache.clear()


def _is_shortcut_valid(base_dir: Path, info: dict) -> bool:
    target = (info.get("target") or "").strip()
    args = (info.get("arguments") or "").strip()
    if not target:
        return False
    target_path = Path(target)
    if not target_path.is_file():
        return False
    base_norm = str(base_dir.resolve()).lower().rstrip("\\/")
    target_norm = str(target_path.resolve()).lower()
    args_norm = args.lower()
    if target_norm.startswith(base_norm) and "manage_server.py" in args_norm and "autostart" in args_norm:
        return (base_dir / "scripts" / "manage_server.py").is_file()
    if target_path.name.lower() == "wscript.exe" and base_norm in args_norm and "start_silent.vbs" in args_norm:
        return (base_dir / "scripts" / "start_silent.vbs").is_file()
    return False


def get_autostart_status(base_dir: Path) -> dict:
    """Return Windows autostart status for this PC Control installation."""
    startup_dir = get_startup_dir()
    if startup_dir is None:
        return {
            "supported": False,
            "enabled": False,
            "valid": False,
            "needs_repair": False,
            "shortcut_path": "",
            "target": "",
            "arguments": "",
        }
    shortcut_path = startup_dir / SHORTCUT_NAME
    if not shortcut_path.is_file():
        return {
            "supported": True,
            "enabled": False,
            "valid": False,
            "needs_repair": False,
            "shortcut_path": str(shortcut_path),
            "target": "",
            "arguments": "",
        }
    info = _inspect_shortcut_cached(shortcut_path)
    valid = _is_shortcut_valid(base_dir, info)
    return {
        "supported": True,
        "enabled": True,
        "valid": valid,
        "needs_repair": not valid,
        "shortcut_path": str(shortcut_path),
        "target": info.get("target", ""),
        "arguments": info.get("arguments", ""),
    }


def set_autostart_enabled(base_dir: Path, enabled: bool) -> tuple[bool, str, dict]:
    """Create/repair or remove the Windows Startup shortcut for PC Control Server."""
    startup_dir = get_startup_dir()
    if startup_dir is None:
        return False, "Автозапуск Windows поддерживается только в ОС Windows.", get_autostart_status(base_dir)

    shortcut_path = startup_dir / SHORTCUT_NAME
    invalidate_cache()

    if not enabled:
        try:
            shortcut_path.unlink(missing_ok=True)
        except OSError as e:
            return False, f"Не удалось удалить ярлык автозапуска: {e}", get_autostart_status(base_dir)
        return True, "Автозапуск сервера при включении Windows отключён.", get_autostart_status(base_dir)

    target, args = _expected_command(base_dir)
    if not Path(target).is_file():
        return False, f"Не найден исполняемый файл для автозапуска: {target}", get_autostart_status(base_dir)

    try:
        from core.system_state import capture_shortcut
        capture_shortcut("shortcut.startup", str(shortcut_path), target, "Ярлык автозагрузки PC_Control_Server.lnk")
    except Exception:
        pass

    ps_script = (
        "$sh = New-Object -ComObject WScript.Shell; "
        "$sc = $sh.CreateShortcut($env:PCC_LNK_PATH); "
        "$sc.TargetPath = $env:PCC_LNK_TARGET; "
        "$sc.Arguments = $env:PCC_LNK_ARGS; "
        "$sc.WorkingDirectory = $env:PCC_LNK_WD; "
        "$sc.Description = 'PC Control Server Auto-Start'; "
        "$sc.Save()"
    )
    env = dict(os.environ)
    env["PCC_LNK_PATH"] = str(shortcut_path)
    env["PCC_LNK_TARGET"] = target
    env["PCC_LNK_ARGS"] = args
    env["PCC_LNK_WD"] = str(base_dir.resolve())

    try:
        res = subprocess.run(
            [sys_exe("powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            env=env,
            creationflags=NO_WINDOW,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
            return False, f"Не удалось создать ярлык автозапуска: {err}", get_autostart_status(base_dir)
    except Exception as e:
        return False, f"Не удалось создать ярлык автозапуска: {e}", get_autostart_status(base_dir)

    invalidate_cache()
    status = get_autostart_status(base_dir)
    if status.get("enabled") and status.get("valid"):
        return True, "Автозапуск сервера при включении Windows включён.", status
    return False, "Ярлык автозапуска создан, но не прошёл проверку.", status
