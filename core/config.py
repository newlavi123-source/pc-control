"""
PC Control — Конфигурация и глобальные параметры.
"""

import copy
import json
import os
import platform
import secrets
import subprocess
import threading
import tempfile
import time
from pathlib import Path
from core.secure_config import decode_config, encode_config, CredentialStorageError

# Базовые директории проекта
BASE_DIR = Path(__file__).resolve().parent.parent
# Папка пользовательских данных (config.json, журналы, сценарии, история). По умолчанию — папка
# проекта. Тесты задают PC_CONTROL_DATA_DIR: раньше они писали в НАСТОЯЩИЕ настройки
# пользователя (например, выключали звук трансляции и меняли её параметры).
DATA_DIR = Path(os.environ["PC_CONTROL_DATA_DIR"]).resolve() if os.environ.get("PC_CONTROL_DATA_DIR") else BASE_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"
LOGS_DIR = DATA_DIR / "logs"
LOGS_DIR.mkdir(exist_ok=True)
ERROR_LOG_FILE = LOGS_DIR / "error_log.txt"

LOG_FILE = DATA_DIR / "actions_log.jsonl"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
SCREENSHOTS_DIR.mkdir(exist_ok=True)

WEB_DIR = BASE_DIR / "web"
WEB_INDEX_FILE = WEB_DIR / "index.html"

# Настройки устройств и системы
MIC_DEVICE = os.environ.get("MIC_DEVICE_NAME", "")
NO_WINDOW = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

def auto_detect_network_params() -> dict:
    import re
    import socket

    lan_ip = "192.168.1.10"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        lan_ip = s.getsockname()[0]
    except Exception:
        pass
    finally:
        s.close()

    vpn_ip = ""
    ts_paths = [
        Path(os.environ.get("ProgramFiles", "C:\\Program Files")) / "Tailscale" / "tailscale.exe",
        Path("C:\\Program Files\\Tailscale\\tailscale.exe"),
    ]
    for p in ts_paths:
        if p.exists():
            try:
                out = subprocess.check_output([str(p), "ip", "-4"], text=True, timeout=3, creationflags=NO_WINDOW).strip()
                if out:
                    vpn_ip = out.splitlines()[0].strip()
                    break
            except Exception:
                pass

    if not vpn_ip and platform.system() == "Windows":
        try:
            cmd = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-Command", 'Get-NetIPAddress -InterfaceAlias *Tailscale* -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -ExpandProperty IPAddress']
            out = subprocess.check_output(cmd, env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}, stderr=subprocess.DEVNULL, text=True, timeout=4, creationflags=NO_WINDOW).strip()
            if out:
                vpn_ip = out.splitlines()[0].strip()
        except Exception:
            pass

    from scripts.network_setup import detect_network
    detected = detect_network()
    lan_ip = detected['lan_ip']
    mac_address = detected['mac_address']

    # Генерируем криптографически стойкий 16-значный токен для нового конфига
    gen_token = secrets.token_hex(8)

    return {
        "auto_network": True,
        "token": gen_token,
        "legacy_password_auth": False,
        "lan_ip": lan_ip,
        "vpn_ip": vpn_ip,
        "wol_relay_ip": "",
        "mac_address": mac_address,
        "port": 5000,
        "relay_port": 5050,
        "language": default_language(),
        "cors_allowed_origins": list(DEFAULT_CORS_ORIGINS),
    }


# Единые значения по умолчанию для всех, кто создаёт config.json (панель, сервер, сборщик APK).
# Раньше панель и core/config.py создавали его по-разному: язык из Windows или всегда «ru»,
# разные списки CORS — итог зависел от того, кто первым дотронулся до файла.
DEFAULT_CORS_ORIGINS = (
    "http://localhost:*",
    "http://127.0.0.1:*",
    "http://192.168.*",
    "http://172.*",
    "http://100.*",
    "http://10.*",
    "https://localhost:*",
    "https://127.0.0.1:*",
)


def default_language() -> str:
    """Язык при первом запуске: язык интерфейса Windows, затем региональный формат."""
    primary = {0x19: "ru", 0x22: "uk", 0x23: "ru", 0x3F: "ru"}  # ru, uk, be, kk
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        for lang_id in (k32.GetUserDefaultUILanguage(), k32.GetUserDefaultLangID()):
            lang = primary.get(lang_id & 0x3FF)
            if lang:
                return lang
    except Exception:
        pass
    return "en"


class InterProcessRLock:
    """Блокировка config.json между процессами панели и сервера (+ реентерабельная внутри процесса).
    Раньше каждый процесс защищал «прочитать → изменить → записать» только своей блокировкой:
    панель (синхронизация сети раз в 10 с) могла перезаписать только что сменённый сервером пароль."""

    def __init__(self, lock_path: Path):
        self._thread_lock = threading.RLock()
        self._path = lock_path
        self._depth = 0
        self._fh = None

    def __enter__(self):
        self._thread_lock.acquire()
        try:
            if self._depth == 0:
                self._fh = None
                try:
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    fh = open(self._path, "a+b")
                    try:
                        import msvcrt
                        fh.seek(0)
                        for _ in range(500):  # до ~5 с
                            try:
                                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                                self._fh = fh
                                break
                            except OSError:
                                time.sleep(0.01)
                    except ImportError:
                        try:
                            import fcntl
                            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                            self._fh = fh
                        except Exception:
                            pass
                    if self._fh is None:
                        fh.close()
                        raise TimeoutError(f"Could not acquire inter-process lock: {self._path}")
                except TimeoutError:
                    raise
                except Exception:
                    self._fh = None
            self._depth += 1
            return self
        except BaseException:
            self._thread_lock.release()
            raise

    def __exit__(self, *exc):
        self._depth -= 1
        if self._depth == 0 and self._fh is not None:
            try:
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            except ImportError:
                try:
                    import fcntl
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            except Exception:
                pass
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        self._thread_lock.release()
        return False

    def acquire(self):
        self.__enter__()
        return True

    def release(self):
        self.__exit__(None, None, None)


CONFIG_LOCK = InterProcessRLock(LOGS_DIR / "config.lock")
_config_lock = CONFIG_LOCK
_cache_lock = threading.Lock()
_cached_config: dict | None = None
_cached_config_mtime: int = -1
_cached_config_size: int = -1


def load_app_config() -> dict:
    global _cached_config, _cached_config_mtime, _cached_config_size
    cfg_file = CONFIG_FILE
    # Fast lock-free-of-OS-file-lock read path: writers replace config.json atomically via
    # os.replace(), so readers only need stat + in-process lock (no config.lock open/lock/close
    # syscall storm on every HTTP request!).
    try:
        st = cfg_file.stat()
        mtime, size = st.st_mtime_ns, st.st_size
        with _cache_lock:
            if (_cached_config is not None and mtime == _cached_config_mtime
                    and size == _cached_config_size):
                return copy.deepcopy(_cached_config)
        data = None
        for attempt in range(4):
            try:
                with open(cfg_file, "r", encoding="utf-8-sig") as f:
                    data = decode_config(json.load(f))
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.01)
        if isinstance(data, dict):
            with _cache_lock:
                _cached_config = copy.deepcopy(data)
                _cached_config_mtime = mtime
                _cached_config_size = size
            return data
    except CredentialStorageError:
        raise
    except FileNotFoundError:
        pass
    except Exception:
        with _cache_lock:
            if _cached_config is not None:
                return copy.deepcopy(_cached_config)
        return {}

    # File does not exist yet: serialize initial creation across processes under _config_lock.
    with _config_lock:
        if cfg_file.exists():
            try:
                st = cfg_file.stat()
                with open(cfg_file, "r", encoding="utf-8-sig") as f:
                    data = decode_config(json.load(f))
                if isinstance(data, dict):
                    with _cache_lock:
                        _cached_config = copy.deepcopy(data)
                        _cached_config_mtime = st.st_mtime_ns
                        _cached_config_size = st.st_size
                    return data
            except CredentialStorageError:
                raise
            except Exception:
                with _cache_lock:
                    if _cached_config is not None:
                        return copy.deepcopy(_cached_config)
                return {}
        try:
            cfg = auto_detect_network_params()
            tmp_file = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cfg_file.parent,
                                                 prefix="config-", suffix=".tmp", delete=False) as f:
                    tmp_file = Path(f.name)
                    json.dump(encode_config(cfg), f, indent=2, ensure_ascii=False)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                os.replace(tmp_file, cfg_file)
                tmp_file = None
            finally:
                if tmp_file is not None:
                    try:
                        tmp_file.unlink(missing_ok=True)
                    except OSError:
                        pass
            try:
                st = cfg_file.stat()
                mtime, size = st.st_mtime_ns, st.st_size
            except Exception:
                mtime, size = -1, -1
            with _cache_lock:
                _cached_config = copy.deepcopy(cfg)
                _cached_config_mtime = mtime
                _cached_config_size = size
            print("[INFO] Персональный config.json создан с авто-определением параметров сети.")
            return copy.deepcopy(cfg)
        except CredentialStorageError:
            raise
        except Exception:
            pass
    with _cache_lock:
        return copy.deepcopy(_cached_config) if _cached_config is not None else {}


APP_CONFIG = load_app_config()


def save_app_config(cfg: dict) -> bool:
    global APP_CONFIG, AUTH_TOKEN, _cached_config, _cached_config_mtime, _cached_config_size
    cfg_file = CONFIG_FILE
    with _config_lock:
        tmp_file = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cfg_file.parent,
                                             prefix="config-", suffix=".tmp", delete=False) as f:
                tmp_file = Path(f.name)
                json.dump(encode_config(cfg), f, indent=2, ensure_ascii=False)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            for attempt in range(5):
                try:
                    os.replace(tmp_file, cfg_file)
                    tmp_file = None
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)
            try:
                st = cfg_file.stat()
                mtime, size = st.st_mtime_ns, st.st_size
            except Exception:
                mtime, size = -1, -1
            snap = copy.deepcopy(cfg)
            with _cache_lock:
                _cached_config = snap
                _cached_config_mtime = mtime
                _cached_config_size = size
            APP_CONFIG = copy.deepcopy(snap)
            AUTH_TOKEN = str(cfg.get("token", "")).strip()
            return True
        except Exception as e:
            print(f"[ERROR] Не удалось сохранить config.json: {e}")
            return False
        finally:
            if tmp_file is not None:
                try:
                    tmp_file.unlink(missing_ok=True)
                except OSError:
                    pass


def get_auth_token() -> str:
    env_token = os.environ.get("PC_REMOTE_TOKEN")
    if env_token:
        return env_token.strip()
    cfg = load_app_config()
    if cfg and "token" in cfg and str(cfg["token"]).strip():
        return str(cfg["token"]).strip()
    return ""


def _load_for_update() -> dict | None:
    """Config to modify and save back, or None when config.json exists but could not be read (QA A-11:
    an empty read used to be saved back with one section — every other setting and the password lost)."""
    cfg = load_app_config()
    if not cfg and CONFIG_FILE.exists():
        return None
    return cfg


def update_config_section(key: str, values: dict) -> bool:
    """Merge a section against the latest disk configuration under our write lock."""
    with _config_lock:
        cfg = _load_for_update()
        if cfg is None:
            return False
        cfg[key] = dict(values)
        return save_app_config(cfg)


def update_auth_token(new_token: str) -> bool:
    global AUTH_TOKEN
    new_token = str(new_token).strip()
    if not new_token:
        return False
    with _config_lock:
        cfg = _load_for_update()
        if cfg is None:
            return False
        cfg["token"] = new_token
        ok = save_app_config(cfg)
    if ok:
        AUTH_TOKEN = new_token
        if "PC_REMOTE_TOKEN" in os.environ:
            os.environ["PC_REMOTE_TOKEN"] = new_token
    return ok

def get_cors_allowed_origins() -> list[str]:
    cfg = load_app_config() or {}
    origins = cfg.get("cors_allowed_origins")
    if isinstance(origins, list):
        return [str(o).strip() for o in origins if str(o).strip()]
    return list(DEFAULT_CORS_ORIGINS)

def cors_pattern_too_broad(pattern: str) -> bool:
    """A CORS pattern whose host part is only wildcards ("*", "http://*", "*://*:*", "?*", "[a-z]*")
    matches every site; with Access-Control-Allow-Credentials that hands the API to any web page."""
    p = str(pattern or "").strip().lower()
    if "?" in p or "[" in p or "]" in p:
        return True
    if "://" in p:
        p = p.split("://", 1)[1]
    host = p.split("/", 1)[0].rsplit(":", 1)[0] if not p.startswith("[") else p
    return not host.replace("*", "").replace(".", "").strip()


def update_cors_origins(origins: list[str]) -> bool:
    with _config_lock:
        cfg = _load_for_update()
        if cfg is None:
            return False
        # Только строки: раньше числа/null/объекты сохранялись как "1", "None", "{'a': 1}"
        cleaned = [o.strip() for o in origins if isinstance(o, str) and o.strip()
                   and not cors_pattern_too_broad(o)]  # QA R-17: no "*" (= every site)
        cfg["cors_allowed_origins"] = cleaned
        return save_app_config(cfg)

AUTH_TOKEN = get_auth_token()

def is_safe_test_mode() -> bool:
    """Тестовый режим включается ИСКЛЮЧИТЕЛЬНО через переменные окружения (PC_CONTROL_TEST_MODE=1 или SAFE_TEST_MODE=1)."""
    return os.environ.get("PC_CONTROL_TEST_MODE") == "1" or os.environ.get("SAFE_TEST_MODE") == "1"


def set_safe_test_mode(value: bool):
    """Устанавливает или снимает флаг тестового режима в окружении процесса."""
    if value:
        os.environ["PC_CONTROL_TEST_MODE"] = "1"
        os.environ["SAFE_TEST_MODE"] = "1"
    else:
        os.environ.pop("PC_CONTROL_TEST_MODE", None)
        os.environ.pop("SAFE_TEST_MODE", None)
