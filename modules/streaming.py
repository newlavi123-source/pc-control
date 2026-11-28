"""
PC Control — Модуль трансляции экрана и системного звука (WebRTC + MJPEG + WASAPI Loopback).
"""

import asyncio
import fractions
import math
import os
import platform
import subprocess
import threading
import time
import atexit
import urllib.request
from flask import Blueprint, Response, jsonify, request
from core.auth import check_token, current_session_id
from core.sessions import revocable as _revocable
from core import stream_registry as _streams
from core.stream_registry import guarded as _guarded
from core.config import BASE_DIR, MIC_DEVICE, NO_WINDOW, is_safe_test_mode, load_app_config, update_config_section
from core.logger import log_action, log_error
from modules.system import _attach_input_desktop

streaming_bp = Blueprint("streaming", __name__)

_RUST_STREAMER_PROC = None
_RUST_STREAMER_LOCK = threading.Lock()
STREAM_NO_FRAME_TIMEOUT = 10.0  # s without a captured frame → end the screen stream (QA A-3)

# Measurements (QA): sampled capture times → logs/stream.log (rotated)
import logging as _logging
_stream_log = _logging.getLogger("pcc.stream")
_stream_log.propagate = False
_stream_log.setLevel(_logging.INFO)
try:
    from logging.handlers import RotatingFileHandler as _RFH
    from core.config import LOGS_DIR as _SLOGS
    _sh = _RFH(_SLOGS / "stream.log", maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    _sh.setFormatter(_logging.Formatter("%(asctime)s.%(msecs)03d %(message)s", "%Y-%m-%d %H:%M:%S"))
    _stream_log.addHandler(_sh)
except Exception:
    pass


RUST_STREAMER_DEFAULT_PORT = 5051
_RUST_STREAMER_PORT = RUST_STREAMER_DEFAULT_PORT
_RUST_STREAMER_ADOPTED_PID = None
_RUST_STREAMER_FAILS = 0
_RUST_STREAMER_SERVICE = "pc_control_rust_streamer"  # "service" field of streamer.exe /health


def _pid_alive(pid) -> bool:
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        return False


def _rust_streamer_url() -> str:
    return f"http://127.0.0.1:{_RUST_STREAMER_PORT}"


def _streamer_exe():
    return BASE_DIR / "tools" / "streamer.exe"


def _streamer_health(port: int, timeout: float) -> bool:
    """/health answers as streamer.exe does (status 200 + service name), not just any HTTP 200."""
    try:
        import json as _json
        req = urllib.request.Request(f"http://127.0.0.1:{port}/health", headers={"User-Agent": "PCControl/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = _json.loads(resp.read(4096).decode("utf-8", "replace") or "{}")
            return isinstance(data, dict) and data.get("service") == _RUST_STREAMER_SERVICE
    except Exception:
        return False


def _port_listener_pid(port: int):
    """PID of the process listening on 127.0.0.1/0.0.0.0:<port> (None: nobody / unknown)."""
    try:
        import psutil
        for c in psutil.net_connections(kind="tcp"):
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port \
                    and c.laddr.ip in ("127.0.0.1", "0.0.0.0", "::", "::1"):
                return c.pid or None
    except Exception:
        pass
    return None


def _port_in_use(port: int) -> bool:
    import socket as _socket
    try:
        with _socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _is_our_streamer_pid(pid) -> bool:
    """QA П-12: the process is THIS installation's tools/streamer.exe (same file), not another copy of
    PC Control (other version) or a foreign program that happens to use the port.
    streamer.exe has no instance token, so ownership is checked through the executable path."""
    if not pid:
        return False
    proc = _RUST_STREAMER_PROC
    if proc is not None and proc.poll() is None and proc.pid == pid:
        return True
    try:
        import psutil
        exe = psutil.Process(pid).exe()
        return os.path.normcase(os.path.realpath(exe)) == os.path.normcase(os.path.realpath(str(_streamer_exe())))
    except Exception:
        return False


def _free_local_port(avoid=()) -> int:
    import socket as _socket
    for _ in range(20):
        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in avoid:
            return port
    return 0


def _ensure_rust_streamer() -> bool:
    """Starts (or reuses) tools/streamer.exe. QA П-12: a process on the streamer port counts as
    "ours" only when it is this installation's streamer.exe; a port taken by anything else makes us
    start our own streamer on a free port instead of talking to the foreign process."""
    global _RUST_STREAMER_PROC, _RUST_STREAMER_PORT, _RUST_STREAMER_ADOPTED_PID, _RUST_STREAMER_FAILS
    proc = _RUST_STREAMER_PROC
    if proc is not None and proc.poll() is None and _streamer_health(_RUST_STREAMER_PORT, 0.3):
        _RUST_STREAMER_FAILS = 0
        return True  # our own child process
    adopted = _RUST_STREAMER_ADOPTED_PID
    if adopted and _pid_alive(adopted) and _streamer_health(_RUST_STREAMER_PORT, 0.3):
        _RUST_STREAMER_FAILS = 0
        return True  # this installation's streamer left by a previous server process (checked once)

    streamer_exe = _streamer_exe()
    if not streamer_exe.exists():
        return False

    with _RUST_STREAMER_LOCK:
        proc = _RUST_STREAMER_PROC
        if proc is not None and proc.poll() is None:
            if _streamer_health(_RUST_STREAMER_PORT, 0.5):
                _RUST_STREAMER_FAILS = 0
                return True
            _RUST_STREAMER_FAILS += 1
            if _RUST_STREAMER_FAILS < 3:
                # Стример жив, но отвечает медленно (занят): второй экземпляр не запускаем
                return True
            # 3 подряд отказа /health — процесс завис: завершаем и перезапускаем
            _RUST_STREAMER_FAILS = 0
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
            _RUST_STREAMER_PROC = None

        port = RUST_STREAMER_DEFAULT_PORT
        if _port_in_use(port):
            pid = _port_listener_pid(port)
            if _is_our_streamer_pid(pid) and _streamer_health(port, 0.3):
                _RUST_STREAMER_PORT = port  # left over by a previous server process of this installation
                _RUST_STREAMER_ADOPTED_PID = pid
                return True
            log_action("rust_streamer_port_foreign", {"port": port, "pid": pid})
            port = _free_local_port(avoid=(RUST_STREAMER_DEFAULT_PORT,))
            if not port:
                return False

        try:
            _RUST_STREAMER_PROC = subprocess.Popen(
                [str(streamer_exe), "--port", str(port)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
                cwd=str(BASE_DIR),
            )
            _RUST_STREAMER_PORT = port
            _RUST_STREAMER_ADOPTED_PID = None
            for _ in range(12):
                time.sleep(0.1)
                if _RUST_STREAMER_PROC.poll() is not None:
                    _RUST_STREAMER_PROC = None
                    return False  # could not bind (the port was taken meanwhile)
                if _streamer_health(port, 0.2):
                    return True
            # Timed out waiting for /health: kill the hung child so later calls don't treat it as healthy.
            try:
                _RUST_STREAMER_PROC.kill()
                _RUST_STREAMER_PROC.wait(timeout=1.0)
            except Exception:
                pass
            _RUST_STREAMER_PROC = None
        except Exception as e:
            _RUST_STREAMER_PROC = None
            log_error("rust_streamer_spawn", e)
            return False

    return False


def _stream_guard(kind: str, session_fallback: bool, *, sndbuf: int | None = None):
    """QA R-4: socket write timeout + TCP_NODELAY (+ bounded SO_SNDBUF for video streams) + client registration."""
    if sndbuf is None and kind in ("h264", "mjpeg"):
        sndbuf = 131072  # 128 KB cap prevents multi-second TCP bufferbloat over Wi-Fi / Tailscale
    sock = _streams.request_socket(request.environ)
    _streams.set_write_timeout(sock, nodelay=True, sndbuf=sndbuf)
    sid = current_session_id()
    key = _streams.stream_key(kind, request.headers.get("X-Stream-Client"), sid, session_fallback)
    # Legacy password auth without X-Stream-Client: still preempt duplicate video streams from the same IP
    if key is None and session_fallback and kind in ("h264", "mjpeg"):
        ip = (request.remote_addr or "local").strip()
        key = f"ip:{ip}:{kind}"
    return _streams.claim(key, sock, session_id=sid)


def _cleanup_rust_streamer():
    global _RUST_STREAMER_PROC
    proc = _RUST_STREAMER_PROC
    _RUST_STREAMER_PROC = None
    if proc is not None:
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except Exception:
            pass


atexit.register(_cleanup_rust_streamer)

_webrtc_loop: asyncio.AbstractEventLoop | None = None
_webrtc_loop_lock = threading.Lock()
_webrtc_pcs_by_source: dict[str, set] = {"loopback": set(), "mic": set(), "screen": set()}
_webrtc_offer_locks: dict[str, asyncio.Lock] = {}

_screen_cfg = {
    "monitor": 1,
    "height": 1080,          # 0 (Original), 480, 720, 1080
    "fps": 60,               # 30, 60, 90
    "quality": "auto",        # Автоматическое максимальное визуальное качество
    "bitrate": 0,            # 0 (Авто), 5, 15, 30, 50 (Мбит/с)
    "codec": "auto",         # Автоматический выбор: NVENC/AMF/QSV -> libx264
    "scaler": "bicubic",
}
_screen_cfg_lock = threading.Lock()

_telemetry_lock = threading.Lock()
_screen_telemetry = {
    "encoder": "Auto",
    "target_resolution": "1080p",
    "target_fps": 60,
    "actual_fps": 0.0,
    "quality": "auto",
    "bitrate_kbps": 18000,
    "dropped_frames": 0,
    "colorspace": "BT.709 (MPEG Range)",
    "hardware_accelerated": True,
    "latency_ms": 0.0,
}

_stream_vol_cfg = {
    "percent": 50,
    "muted": False,
}
_stream_vol_lock = threading.Lock()
# Громкость демонстрации: 0–200 %. Выше 100 % — настоящее усиление сигнала.
STREAM_VOL_MAX = 200
# Пиковый лимитер для усиления > 100 %: потолок пиков и время восстановления.
# Коэффициент мгновенно снижается так, чтобы пик кадра не превысил потолок, и плавно
# возвращается — нет ни обрезания пиков (хрипа), ни искажения формы волны.
_LIMIT_CEIL = 0.97
_LIMIT_RELEASE_S = 0.150


def apply_stream_gain(samples, gain_from: float, gain_to: float, env: float = 1.0,
                      block_seconds: float = 0.02):
    """Громкость 0–200 % для int16-сэмплов (numpy). Изменение усиления плавно растягивается
    на кадр (без щелчков), выше 100 % работает пиковый лимитер. Возвращает (int16, env) —
    env (состояние лимитера) передаётся в следующий вызов."""
    import numpy as np
    x = samples.astype(np.float32) * (1.0 / 32768.0)
    if abs(gain_to - gain_from) > 1e-4 and x.size:
        y = x * np.linspace(gain_from, gain_to, num=x.size, dtype=np.float32)
    else:
        y = x * np.float32(gain_to)
    if x.size:
        peak = float(np.max(np.abs(y)))
        need = min(1.0, _LIMIT_CEIL / peak) if peak > 0 else 1.0
        released = env + (1.0 - env) * (1.0 - math.exp(-block_seconds / _LIMIT_RELEASE_S))
        new_env = min(released, need)
        if new_env < env:
            y *= np.float32(new_env)  # атака: сразу на весь кадр — пик не выйдет за потолок
        elif new_env != 1.0 or env != 1.0:
            # восстановление: плавно, каждое значение ≤ need, поэтому перегруза нет
            y *= np.linspace(env, new_env, num=y.size, dtype=np.float32)
        env = new_env
    out = np.clip(np.round(y * 32767.0), -32768, 32767).astype(np.int16)
    return out, env


def _restore_stream_settings():
    config = load_app_config()
    screen = config.get("screen", {})
    volume = config.get("stream_volume", {})
    if isinstance(screen, dict):
        for key in ("monitor", "height", "fps", "quality", "bitrate", "codec"):
            value = screen.get(key)
            if key == "monitor" and type(value) is int and value >= 0:
                _screen_cfg["monitor"] = value
            elif key == "height" and type(value) is int and value in (0, 480, 720, 1080):
                _screen_cfg["height"] = value
            elif key == "fps" and type(value) is int and value in (30, 60, 90):
                _screen_cfg["fps"] = value
            elif key == "quality":
                _screen_cfg["quality"] = "auto"
            elif key == "bitrate" and type(value) is int and 0 <= value <= 100_000_000:
                _screen_cfg["bitrate"] = value
            elif key == "codec":
                _screen_cfg["codec"] = "auto"
    if isinstance(volume, dict):
        if type(volume.get("percent")) is int and 0 <= volume["percent"] <= STREAM_VOL_MAX:
            _stream_vol_cfg["percent"] = volume["percent"]
        if isinstance(volume.get("muted"), bool):
            _stream_vol_cfg["muted"] = volume["muted"]


_restore_stream_settings()


def _list_monitors() -> list[dict]:
    try:
        import mss
        _attach_input_desktop()
        with mss.MSS() as sct:
            mons = sct.monitors
            out = []
            for idx in range(1, len(mons)):
                m = mons[idx]
                out.append({
                    "id": idx,
                    "label": f"Экран {idx}",
                    "res": f"{m['width']}×{m['height']}",
                    "width": m["width"],
                    "height": m["height"],
                    "primary": bool(m.get("is_primary", idx == 1)),
                })
            if len(mons) > 2:
                all_m = mons[0]
                out.append({
                    "id": 0,
                    "label": "Все экраны",
                    "res": f"{all_m['width']}×{all_m['height']}",
                    "width": all_m["width"],
                    "height": all_m["height"],
                    "primary": False,
                })
            return out
    except Exception:
        return [{"id": 1, "label": "Экран 1", "res": "1920×1080", "width": 1920, "height": 1080, "primary": True}]


def _get_webrtc_loop() -> asyncio.AbstractEventLoop:
    global _webrtc_loop
    with _webrtc_loop_lock:
        if _webrtc_loop is None or not _webrtc_loop.is_running():
            loop = asyncio.new_event_loop()
            t = threading.Thread(target=loop.run_forever, name="webrtc-loop", daemon=True)
            t.start()
            _webrtc_loop = loop
        return _webrtc_loop


def _enhance_opus_sdp(sdp: str) -> str:
    out = []
    for line in sdp.splitlines():
        if line.startswith("a=fmtp:") and "minptime=" in line:
            for param in ("stereo=1", "sprop-stereo=1", "maxaveragebitrate=160000", "useinbandfec=1"):
                key = param.split("=")[0]
                if key not in line:
                    line += ";" + param
        out.append(line)
    return "\r\n".join(out) + "\r\n"


def _find_default_mic_device(pa) -> dict:
    import pyaudiowpatch as pyaudio_mod
    # 1. Приоритетно ищем микрофон через Windows WASAPI (самое высокое качество без потерь и передискретизации)
    try:
        wasapi_info = pa.get_host_api_info_by_type(pyaudio_mod.paWASAPI)
        def_wasapi_in = wasapi_info.get("defaultInputDevice", -1)
        if def_wasapi_in is not None and def_wasapi_in >= 0:
            wdev = pa.get_device_info_by_index(int(def_wasapi_in))
            if wdev.get("maxInputChannels", 0) > 0 and not wdev.get("isLoopbackDevice"):
                return wdev

        wasapi_idx = wasapi_info.get("index", -1)
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d.get("hostApi") == wasapi_idx and d.get("maxInputChannels", 0) > 0 and not d.get("isLoopbackDevice"):
                return d
    except Exception:
        pass

    # 2. Фоллбэк на устройство по умолчанию
    try:
        default_in = pa.get_default_input_device_info()
        short_name = (default_in.get("name") or "").strip()
        if short_name:
            for i in range(pa.get_device_count()):
                d = pa.get_device_info_by_index(i)
                if d.get("maxInputChannels", 0) > 0 and not d.get("isLoopbackDevice"):
                    dname = d.get("name", "")
                    if len(dname) > len(short_name) and dname.startswith(short_name):
                        default_in = dict(default_in)
                        default_in["name"] = dname
                        return default_in
        return default_in
    except Exception:
        return {"index": 0, "name": "Default Microphone", "defaultSampleRate": 48000, "maxInputChannels": 2}


def _create_audio_track(source: str = "loopback"):
    import av
    import numpy as np
    import pyaudiowpatch as pyaudio
    from aiortc import MediaStreamTrack

    class WasapiAudioTrack(MediaStreamTrack):
        kind = "audio"
        SAMPLE_RATE = 48000
        SAMPLES = 960
        BYTES_PER_FRAME = 960 * 2 * 2

        def __init__(self):
            super().__init__()
            # Общий экземпляр PortAudio сервера (см. _shared_pyaudio); не завершается в stop()
            self._pa = _pyaudio_lease(refresh=True)  # QA A-5: instance + lease atomically
            self._pa_entered = True
            try:
                if source == "mic":
                    dev = _find_default_mic_device(self._pa)
                else:
                    dev = self._pa.get_default_wasapi_loopback()
            except Exception as e:
                self._pa_entered = False
                _audio_stream_exit()
                label = "микрофон" if source == "mic" else "WASAPI Loopback"
                raise RuntimeError(f"Не найдено аудиоустройство ({label}): {e}") from e

            self.device_name = dev.get("name", "Microphone" if source == "mic" else "WASAPI Loopback")
            self._dev_rate = int(dev.get("defaultSampleRate", 48000))
            self._dev_channels = max(1, min(2, int(dev.get("maxInputChannels", 2))))
            self._buf = bytearray()
            self._lock = threading.Lock()
            self._closed = False
            self._start_time: float | None = None
            self._pts = 0

            # Буфер на 300 мс (15 кадров), чтобы предотвратить разрывы и щелчки
            self._max_buf_len = self.BYTES_PER_FRAME * 15

            self._resampler = None
            if self._dev_rate != self.SAMPLE_RATE or self._dev_channels != 2:
                layout = "mono" if self._dev_channels == 1 else "stereo"
                self._resampler = av.AudioResampler(format="s16", layout="stereo", rate=self.SAMPLE_RATE)
                self._in_layout = layout

            frames_per_buf = max(480, int(self._dev_rate * 0.020))

            def _cb(in_data, frame_count, time_info, status_flags):
                if self._closed or not in_data:
                    return (None, pyaudio.paContinue)

                if self._dev_rate == self.SAMPLE_RATE and self._dev_channels == 1:
                    # Мгновенная конвертация моно -> стерео без задержек libswresample
                    samples = np.frombuffer(in_data, dtype=np.int16)
                    raw = np.repeat(samples, 2).tobytes()
                elif self._resampler is not None:
                    try:
                        inf = av.AudioFrame(format="s16", layout=self._in_layout, samples=frame_count)
                        inf.planes[0].update(in_data)
                        inf.sample_rate = self._dev_rate
                        pcm_chunks = [bytes(f.planes[0]) for f in self._resampler.resample(inf)]
                        raw = b"".join(pcm_chunks)
                    except Exception:
                        raw = b""
                else:
                    raw = in_data

                if raw:
                    with self._lock:
                        self._buf.extend(raw)
                        if len(self._buf) > self._max_buf_len:
                            del self._buf[:len(self._buf) - self._max_buf_len]
                return (None, pyaudio.paContinue)

            self._prebuffered = False
            try:
                self._stream = self._pa.open(
                    format=pyaudio.paInt16,
                    channels=self._dev_channels,
                    rate=self._dev_rate,
                    frames_per_buffer=frames_per_buf,
                    input=True,
                    input_device_index=dev["index"],
                    stream_callback=_cb,
                    start=True,
                )
            except Exception as e:
                self._pa_entered = False
                _audio_stream_exit()
                raise RuntimeError(f"Не удалось открыть аудиопоток ({self.device_name}): {e}") from e

        async def recv(self):
            if not self._prebuffered:
                # Первоначальный предбуфер на 60 мс для идеально плавного старта
                for _ in range(25):
                    with self._lock:
                        if len(self._buf) >= self.BYTES_PER_FRAME * 3:
                            self._prebuffered = True
                            break
                    await asyncio.sleep(0.004)
                self._prebuffered = True

            if self._start_time is None:
                self._start_time = time.perf_counter()
                self._pts = 0
            else:
                self._pts += self.SAMPLES
                target = self._start_time + (self._pts / self.SAMPLE_RATE)
                wait = target - time.perf_counter()
                if wait > 0:
                    await asyncio.sleep(wait)

            with self._lock:
                buf_len = len(self._buf)
            if 0 < buf_len < self.BYTES_PER_FRAME:
                for _ in range(5):
                    await asyncio.sleep(0.002)
                    with self._lock:
                        if len(self._buf) >= self.BYTES_PER_FRAME:
                            break

            with self._lock:
                if len(self._buf) >= self.BYTES_PER_FRAME:
                    data = bytes(self._buf[:self.BYTES_PER_FRAME])
                    del self._buf[:self.BYTES_PER_FRAME]
                elif len(self._buf) > 0:
                    avail = len(self._buf)
                    data = bytes(self._buf) + b"\x00" * (self.BYTES_PER_FRAME - avail)
                    self._buf.clear()
                else:
                    data = b"\x00" * self.BYTES_PER_FRAME

            if source == "screen":
                with _stream_vol_lock:
                    sv_pct = int(_stream_vol_cfg.get("percent", 50))
                    sv_muted = bool(_stream_vol_cfg.get("muted", False))
                target = 0.0 if sv_muted else max(0.0, min(STREAM_VOL_MAX / 100.0, sv_pct / 100.0))
                prev = getattr(self, "_gain", target)
                self._gain = target
                if target == 0.0 and prev == 0.0:
                    data = b"\x00" * self.BYTES_PER_FRAME
                elif not (prev == 1.0 and target == 1.0 and getattr(self, "_limit_env", 1.0) == 1.0):
                    # Усиление до 200 % с плавным переходом и пиковым лимитером
                    samples = np.frombuffer(data, dtype=np.int16)
                    out, self._limit_env = apply_stream_gain(
                        samples, prev, target, getattr(self, "_limit_env", 1.0),
                        block_seconds=self.SAMPLES / float(self.SAMPLE_RATE))
                    data = out.tobytes()

            frame = av.AudioFrame(format="s16", layout="stereo", samples=self.SAMPLES)
            frame.planes[0].update(data)
            frame.sample_rate = self.SAMPLE_RATE
            frame.pts = self._pts
            frame.time_base = fractions.Fraction(1, self.SAMPLE_RATE)
            return frame

        def stop(self):
            super().stop()
            if self._closed:
                return
            self._closed = True
            try:
                if getattr(self, "_stream", None) is not None:
                    self._stream.stop_stream()
                    self._stream.close()
            except Exception:
                pass
            if getattr(self, "_pa_entered", False):
                self._pa_entered = False
                _audio_stream_exit()

    return WasapiAudioTrack()


_h264_patched = False
_DETECTED_ENCODERS = None
_ENCODERS_LOCK = threading.Lock()
_PREWARM_STARTED = False


def _close_codec_ctx(ctx) -> None:
    """Safely closes a PyAV CodecContext across PyAV versions (PyAV 17 removed .close())."""
    if ctx is None:
        return
    try:
        close_fn = getattr(ctx, "close", None)
        if callable(close_fn):
            close_fn()
    except Exception:
        pass


def prewarm_streaming_async() -> None:
    """Pre-imports PyAV/numpy/mss and probes H.264 encoders in a background daemon thread at startup
    so the first phone connection never stalls on cold 65 MB FFmpeg DLL loads (45s Defender/cache stall)."""
    global _PREWARM_STARTED
    if _PREWARM_STARTED or is_safe_test_mode():
        return
    _PREWARM_STARTED = True

    def _worker():
        try:
            import av  # noqa: F401
            import numpy  # noqa: F401
            import mss  # noqa: F401
            get_detected_encoders()
        except Exception:
            pass

    threading.Thread(target=_worker, name="stream-prewarm", daemon=True).start()


def get_detected_encoders(include_hevc: bool = False) -> list[dict]:
    """
    Определяет реально функционирующие кодировщики на текущей машине.
    В отличие от наивной проверки наличия av.CodecContext.create, производит
    тестовое открытие контекста, отсекая видеоадаптеры других вендоров.
    Защищено блокировкой (single-flight) и совместимо с PyAV 17+ (без ctx.close()).
    """
    global _DETECTED_ENCODERS
    if _DETECTED_ENCODERS is not None and (not include_hevc or any(e["codec"] == "hevc" for e in _DETECTED_ENCODERS)):
        return _DETECTED_ENCODERS

    with _ENCODERS_LOCK:
        if _DETECTED_ENCODERS is not None and (not include_hevc or any(e["codec"] == "hevc" for e in _DETECTED_ENCODERS)):
            return _DETECTED_ENCODERS

        import av
        # Probe H.264 encoders only by default (Android/WebRTC use H.264; saves ~150-300ms & driver loads).
        candidates = [
            ("h264_nvenc", "NVIDIA NVENC H.264 (Hardware)", "h264", "nvidia", "yuv420p"),
            ("h264_amf", "AMD AMF H.264 (Hardware)", "h264", "amd", "yuv420p"),
            ("h264_qsv", "Intel QuickSync H.264 (Hardware)", "h264", "intel", "nv12"),
        ]
        if include_hevc:
            candidates.extend([
                ("hevc_nvenc", "NVIDIA NVENC HEVC (Hardware)", "hevc", "nvidia", "yuv420p"),
                ("hevc_amf", "AMD AMF HEVC (Hardware)", "hevc", "amd", "yuv420p"),
                ("hevc_qsv", "Intel QuickSync HEVC (Hardware)", "hevc", "intel", "nv12"),
            ])
        candidates.append(("libx264", "Software x264 (CPU)", "h264", "software", "yuv420p"))

        detected = []
        for enc_name, label, codec_family, vendor, probe_pix_fmt in candidates:
            ctx = None
            try:
                ctx = av.CodecContext.create(enc_name, "w")
                ctx.width = 1280
                ctx.height = 720
                ctx.pix_fmt = probe_pix_fmt
                ctx.framerate = fractions.Fraction(60, 1)
                ctx.time_base = fractions.Fraction(1, 60)
                ctx.open()
                detected.append({
                    "id": enc_name,
                    "label": label,
                    "codec": codec_family,
                    "vendor": vendor,
                    "hardware": vendor != "software",
                    "pix_fmt": probe_pix_fmt,
                })
            except Exception:
                pass
            finally:
                _close_codec_ctx(ctx)
                ctx = None

        if not any(d["id"] == "libx264" for d in detected):
            detected.append({
                "id": "libx264",
                "label": "Software x264 (CPU)",
                "codec": "h264",
                "vendor": "software",
                "hardware": False,
                "pix_fmt": "yuv420p",
            })

        _DETECTED_ENCODERS = detected
        return _DETECTED_ENCODERS


def pick_best_encoder(preferred_codec: str = "auto", bitrate_bps: int = 0) -> tuple[str, str, dict]:
    """
    Выбирает лучший гарантированно рабочий энкодер с нулевой буферизацией (max_b_frames=0),
    повтором SPS/PPS на каждом IDR и без NAL-12 Filler Data (VBR с VBV-лимитом).
    Приоритет 1: Аппаратный H.264 (NVENC / AMF / QSV).
    Приоритет 2: Высокооптимизированный программный libx264 (ultrafast, zerolatency).
    """
    pref = (preferred_codec or "auto").lower()
    encoders = get_detected_encoders(include_hevc=pref in ("hevc", "h265"))
    avail = {e["id"]: e for e in encoders}
    maxrate = max(2_000_000, int(bitrate_bps)) if bitrate_bps > 0 else 14_000_000
    bufsize = max(1_000_000, maxrate // 2)
    maxrate_k = max(2000, maxrate // 1000)
    bufsize_k = max(1000, bufsize // 1000)

    if pref in ("hevc", "h265"):
        if "hevc_nvenc" in avail:
            return "hevc_nvenc", "main", {
                "preset": "p1", "tune": "ull", "rc": "vbr",
                "maxrate": str(maxrate), "bufsize": str(bufsize),
                "zerolatency": "1", "delay": "0", "forced-idr": "1", "bf": "0",
            }
        if "hevc_amf" in avail:
            return "hevc_amf", "main", {
                "usage": "ultralowlatency", "rc": "vbr_latency",
                "header_insertion_mode": "idr", "bf": "0",
            }
        if "hevc_qsv" in avail:
            return "hevc_qsv", "main", {
                "preset": "veryfast", "async_depth": "1",
                "look_ahead": "0", "forced_idr": "1", "bf": "0",
            }

    if pref != "software":
        if "h264_nvenc" in avail:
            # rc=vbr + maxrate/bufsize avoids NVENC cbr_ld_hq NAL-12 filler stuffing (463x less
            # traffic on static screens while preserving instant low-latency IDR/P encoding).
            return "h264_nvenc", "high", {
                "preset": "p1", "tune": "ull", "rc": "vbr",
                "maxrate": str(maxrate), "bufsize": str(bufsize),
                "profile": "high", "zerolatency": "1", "delay": "0",
                "forced-idr": "1", "bf": "0",
            }
        if "h264_amf" in avail:
            return "h264_amf", "high", {
                "usage": "ultralowlatency", "rc": "vbr_latency",
                "header_insertion_mode": "idr", "profile": "high", "bf": "0",
            }
        if "h264_qsv" in avail:
            return "h264_qsv", "high", {
                "preset": "veryfast", "async_depth": "1",
                "look_ahead": "0", "forced_idr": "1", "profile": "high", "bf": "0",
            }

    return "libx264", "high", {
        "preset": "ultrafast", "tune": "zerolatency", "profile": "high",
        "x264-params": (
            f"scenecut=0:rc-lookahead=0:sync-lookahead=0:repeat-headers=1:"
            f"bframes=0:vbv-maxrate={maxrate_k}:vbv-bufsize={bufsize_k}:threads=4"
        ),
    }


def compute_target_bitrate(height: int, fps: int, quality: str = "auto", manual_bps: int = 0) -> int:
    """
    Вычисляет целевой битрейт:
    - Если пользователь выбрал битрейт (5M, 15M, 30M, 50M) — применяет точное значение.
    - В автоматическом режиме подбирает оптимальный VBR-битрейт для чёткого текста и низкой задержки по Wi-Fi.
    """
    if manual_bps > 0:
        if manual_bps <= 100:
            return int(manual_bps) * 1_000_000
        return max(1_000_000, min(100_000_000, int(manual_bps)))

    # Сбалансированный VBR-потолок: чёткий текст без Wi-Fi/Tailscale TCP bufferbloat
    if height <= 0 or height >= 1440:
        base = 16_000_000
    elif height <= 480:
        base = 3_000_000
    elif height <= 720:
        base = 6_000_000
    elif height <= 1080:
        base = 10_000_000
    else:
        base = 14_000_000

    fps_factor = max(0.5, min(1.6, fps / 60.0))
    calc = int(base * fps_factor)
    return max(2_000_000, min(40_000_000, calc))


def _configure_h264_context(codec_ctx, width: int, height: int, bitrate: int,
                            target_fps: int, opts: dict, profile: str) -> str:
    """Configures a PyAV video encoder for zero-latency H.264 output and returns its pixel format."""
    pix_fmt = "nv12" if "qsv" in codec_ctx.name else "yuv420p"
    codec_ctx.width = width
    codec_ctx.height = height
    codec_ctx.bit_rate = bitrate
    codec_ctx.pix_fmt = pix_fmt
    codec_ctx.framerate = fractions.Fraction(target_fps, 1)
    codec_ctx.time_base = fractions.Fraction(1, target_fps)
    codec_ctx.gop_size = target_fps
    codec_ctx.max_b_frames = 0
    # Match BT.709 MPEG range produced by swscale reformatter
    try:
        codec_ctx.color_primaries = 1
        codec_ctx.color_trc = 1
        codec_ctx.colorspace = 1
        codec_ctx.color_range = 1
    except Exception:
        pass
    codec_ctx.options = dict(opts)
    if profile and codec_ctx.name == "libx264":
        codec_ctx.profile = profile
    codec_ctx.open()
    return pix_fmt


def _patch_aiortc_h264():
    global _h264_patched
    if _h264_patched:
        return
    import fractions
    import av
    import aiortc.codecs.h264 as h264

    h264.MAX_FRAME_RATE = 120
    h264.DEFAULT_BITRATE = 18_000_000
    h264.MIN_BITRATE = 1_500_000
    h264.MAX_BITRATE = 80_000_000

    def _fast_encode_frame(self, frame: av.VideoFrame, force_keyframe: bool):
        with _screen_cfg_lock:
            target_fps = int(_screen_cfg.get("fps", 60))
            manual_bps = int(_screen_cfg.get("bitrate", 0))
            user_codec = str(_screen_cfg.get("codec", "auto"))

        target_bitrate = compute_target_bitrate(frame.height, target_fps, "auto", manual_bps)
        cached_enc = getattr(self, "_cached_enc_spec", None)
        if cached_enc is None or cached_enc[0] != user_codec or cached_enc[1] != target_bitrate:
            enc_name, profile, opts = pick_best_encoder(user_codec, target_bitrate)
            self._cached_enc_spec = (user_codec, target_bitrate, enc_name, profile, opts)
        else:
            _, _, enc_name, profile, opts = cached_enc

        if self.codec and (
            frame.width != self.codec.width
            or frame.height != self.codec.height
            or getattr(self, "_active_enc_name", None) != enc_name
            or abs(target_bitrate - self.codec.bit_rate) / max(1, self.codec.bit_rate) > 0.25
        ):
            self.buffer_data = b""
            self.buffer_pts = None
            _close_codec_ctx(self.codec)
            self.codec = None

        if force_keyframe:
            frame.pict_type = av.video.frame.PictureType.I
        else:
            frame.pict_type = av.video.frame.PictureType.NONE

        if self.codec is None:
            try:
                c = av.CodecContext.create(enc_name, "w")
                self._active_pix_fmt = _configure_h264_context(
                    c, frame.width, frame.height, target_bitrate, target_fps, opts, profile
                )
                self.codec = c
                self._active_enc_name = enc_name
            except Exception as e:
                log_error("webrtc_h264_hw_fallback", e)
                enc_name, profile, opts = pick_best_encoder("software", target_bitrate)
                c = av.CodecContext.create("libx264", "w")
                self._active_pix_fmt = _configure_h264_context(
                    c, frame.width, frame.height, target_bitrate, target_fps, opts, profile
                )
                self.codec = c
                self._active_enc_name = "libx264"

            with _telemetry_lock:
                _screen_telemetry["encoder"] = enc_name
                _screen_telemetry["bitrate_kbps"] = target_bitrate // 1000
                _screen_telemetry["hardware_accelerated"] = enc_name != "libx264"

        enc_frame = frame
        if getattr(self, "_active_pix_fmt", "yuv420p") != frame.format.name:
            enc_frame = frame.reformat(format=self._active_pix_fmt)
            enc_frame.pict_type = frame.pict_type
        data_to_send = b""
        for package in self.codec.encode(enc_frame):
            data_to_send += bytes(package)

        if data_to_send:
            yield from self._split_bitstream(data_to_send)

    h264.H264Encoder._encode_frame = _fast_encode_frame
    _h264_patched = True


def _create_screen_track():
    import fractions
    import av
    import mss
    import numpy as np
    from av.video.reformatter import Colorspace, ColorRange, Interpolation
    from aiortc import MediaStreamTrack

    _patch_aiortc_h264()

    class ScreenVideoTrack(MediaStreamTrack):
        kind = "video"

        def __init__(self):
            super().__init__()
            self.device_name = "Screen Capture (Hardware Accelerated H.264)"
            self._closed = False
            self._start_time: float | None = None
            self._next_frame_ts: float | None = None
            # Black initial YUV frame (Y=16, U=128, V=128) instead of uninitialized green Y=0,U=0,V=0
            black = av.VideoFrame(1280, 720, "yuv420p")
            black.planes[0].update(bytes([16]) * (black.planes[0].line_size * 720))
            black.planes[1].update(bytes([128]) * (black.planes[1].line_size * 360))
            black.planes[2].update(bytes([128]) * (black.planes[2].line_size * 360))
            self._latest_frame = black
            self._lock = threading.Lock()
            self._fps_history = []
            self._last_fps_calc = time.perf_counter()
            self._frames_count = 0
            self._thread = threading.Thread(target=self._capture_worker, name="screen-capture-worker", daemon=True)
            self._thread.start()

        def _capture_worker(self):
            _attach_input_desktop()
            # Захват с курсором мыши (GDI DIB + DrawIconEx), как в нативном потоке;
            # mss остаётся запасным вариантом (в нём курсора нет).
            self._dib = None
            self._dib_key = None
            self._dib_vf = None
            try:
                self._capture_loop()
            finally:
                if self._dib is not None:
                    self._dib.close()
                    self._dib = None

        def _grab_bgra_frame(self, sct, mon):
            """Кадр монитора с курсором (DIB); при сбое — mss без курсора."""
            key = (mon["left"], mon["top"], mon["width"], mon["height"])
            if key != self._dib_key:
                if self._dib is not None:
                    self._dib.close()
                self._dib, self._dib_key, self._dib_vf = None, key, None
                try:
                    self._dib = _FastDIBSection(*key)
                    self._dib_vf = av.VideoFrame(mon["width"], mon["height"], "bgra")
                except Exception as ex:
                    log_error("webrtc_dib_init_failed", ex)
                    self._dib = None
            if self._dib is not None:
                try:
                    if self._dib.grab_into(self._dib_vf):
                        return self._dib_vf
                except Exception:
                    pass
            raw_shot = sct.grab(mon)
            arr_bgra = np.frombuffer(raw_shot.raw, dtype=np.uint8).reshape((raw_shot.height, raw_shot.width, 4))
            return av.VideoFrame.from_ndarray(arr_bgra, format="bgra")

        def _capture_loop(self):
            with mss.MSS() as sct:
                while not self._closed:
                    t0 = time.perf_counter()
                    with _screen_cfg_lock:
                        mon_idx = int(_screen_cfg.get("monitor", 1))
                        target_h = int(_screen_cfg.get("height", 1080))
                        fps = int(_screen_cfg.get("fps", 60))

                    mons = sct.monitors
                    if mon_idx < 0 or mon_idx >= len(mons):
                        mon_idx = 1 if len(mons) > 1 else 0
                    mon = mons[mon_idx]

                    if target_h <= 0:
                        target_h = mon["height"]
                    target_w, target_h_even = _compute_stream_dimensions(mon["width"], mon["height"], target_h)

                    try:
                        # BT.709 ITU-R color matrix with MPEG TV range and FAST_BILINEAR for low latency
                        vf = self._grab_bgra_frame(sct, mon).reformat(
                            width=target_w,
                            height=target_h_even,
                            format="yuv420p",
                            dst_colorspace=Colorspace.ITU709,
                            dst_color_range=ColorRange.MPEG,
                            interpolation=Interpolation.FAST_BILINEAR
                        )
                        with self._lock:
                            self._latest_frame = vf
                        self._frames_count += 1
                        now = time.perf_counter()
                        self._fps_history.append(now)
                        if len(self._fps_history) > 60:
                            self._fps_history.pop(0)
                        if now - self._last_fps_calc >= 0.5 and len(self._fps_history) >= 2:
                            span = self._fps_history[-1] - self._fps_history[0]
                            meas_fps = round((len(self._fps_history) - 1) / max(0.001, span), 1)
                            self._last_fps_calc = now
                            with _telemetry_lock:
                                _screen_telemetry["actual_fps"] = meas_fps
                                _screen_telemetry["resolution"] = f"{target_w}x{target_h_even}"
                                _screen_telemetry["latency_ms"] = round((now - t0) * 1000.0, 1)
                    except Exception:
                        pass

                    interval = 1.0 / max(10, min(120, fps))
                    elapsed = time.perf_counter() - t0
                    if elapsed < interval:
                        time.sleep(interval - elapsed)

        async def recv(self):
            with _screen_cfg_lock:
                fps = int(_screen_cfg.get("fps", 60))
            interval = 1.0 / max(10, min(120, fps))

            if self._start_time is None:
                self._start_time = time.perf_counter()
                self._next_frame_ts = self._start_time
            else:
                self._next_frame_ts += interval
                now = time.perf_counter()
                wait = self._next_frame_ts - now
                if wait > 0:
                    await asyncio.sleep(wait)
                elif wait < -0.1:
                    # QoS queue flush: if frame delivery falls behind, skip backlog
                    self._next_frame_ts = now
                    with _telemetry_lock:
                        _screen_telemetry["dropped_frames"] += 1

            with self._lock:
                vf = self._latest_frame

            pts = int((time.perf_counter() - self._start_time) * 90000)
            vf.pts = pts
            vf.time_base = fractions.Fraction(1, 90000)
            return vf

        def stop(self):
            super().stop()
            self._closed = True

    return ScreenVideoTrack()


async def _handle_webrtc_offer(offer_sdp: str, offer_type: str, source: str = "loopback", session_id: str | None = None) -> dict:
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

    src_key = source if source in ("loopback", "mic", "screen") else "loopback"
    offer_lock = _webrtc_offer_locks.get(src_key)
    if offer_lock is None:
        offer_lock = asyncio.Lock()
        _webrtc_offer_locks[src_key] = offer_lock

    async with offer_lock:
        pc_set = _webrtc_pcs_by_source[src_key]

        for old_pc in list(pc_set):
            try:
                for sender in old_pc.getSenders():
                    if sender.track:
                        sender.track.stop()
                await old_pc.close()
            except Exception:
                pass
        pc_set.clear()

        tracks_to_stop = []
        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        pc._pcc_session_id = session_id

        def _stop_all_tracks():
            for t in tracks_to_stop:
                try:
                    t.stop()
                except Exception:
                    pass

        try:
            if src_key == "screen":
                video_track = _create_screen_track()
                tracks_to_stop.append(video_track)
                pc.addTrack(video_track)
                device_label = video_track.device_name
                if "m=audio" in offer_sdp:
                    try:
                        audio_track = _create_audio_track("screen")
                        tracks_to_stop.append(audio_track)
                        pc.addTrack(audio_track)
                        device_label = f"{video_track.device_name} + {audio_track.device_name}"
                    except Exception as e:
                        log_error("screen_audio_track", e)
            else:
                track = _create_audio_track(src_key)
                tracks_to_stop.append(track)
                pc.addTrack(track)
                device_label = track.device_name

            pc_set.add(pc)

            @pc.on("connectionstatechange")
            async def on_state_change():
                if pc.connectionState in ("failed", "closed"):
                    _stop_all_tracks()
                    pc_set.discard(pc)
                    try:
                        await pc.close()
                    except Exception:
                        pass
                elif pc.connectionState == "disconnected":
                    # Brief grace period for transient Wi-Fi packet loss before tearing down tracks
                    await asyncio.sleep(2.5)
                    if pc.connectionState in ("disconnected", "failed", "closed"):
                        _stop_all_tracks()
                        pc_set.discard(pc)
                        try:
                            await pc.close()
                        except Exception:
                            pass

            await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type=offer_type))
            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)
        except Exception:
            _stop_all_tracks()
            pc_set.discard(pc)
            try:
                await pc.close()
            except Exception:
                pass
            raise

        return {
            "sdp": _enhance_opus_sdp(pc.localDescription.sdp),
            "type": pc.localDescription.type,
            "device": device_label,
            "source": src_key,
        }


async def _close_all_webrtc(source: str | None = None, session_ids: set[str] | None = None):
    keys = [source] if source in ("loopback", "mic", "screen") else ["loopback", "mic", "screen"]
    for k in keys:
        offer_lock = _webrtc_offer_locks.get(k)
        if offer_lock is None:
            offer_lock = asyncio.Lock()
            _webrtc_offer_locks[k] = offer_lock
        async with offer_lock:
            pc_set = _webrtc_pcs_by_source.get(k, set())
            for pc in list(pc_set):
                if session_ids is not None and getattr(pc, "_pcc_session_id", None) not in session_ids:
                    continue
                pc_set.discard(pc)
                try:
                    for sender in pc.getSenders():
                        if sender.track:
                            sender.track.stop()
                    await pc.close()
                except Exception:
                    pass


def _on_sessions_revoked_webrtc(session_ids) -> None:
    """Закрывает активные WebRTC-потоки при отзыве сессии устройства."""
    if not session_ids:
        return
    ids = {session_ids} if isinstance(session_ids, str) else {s for s in session_ids if s}
    if not ids:
        return
    with _webrtc_loop_lock:
        loop = _webrtc_loop
    if loop is not None and loop.is_running():
        try:
            asyncio.run_coroutine_threadsafe(_close_all_webrtc(session_ids=ids), loop)
        except Exception:
            pass


try:
    from core import sessions as _sessions_mod_rtc
    _sessions_mod_rtc.on_revoked(_on_sessions_revoked_webrtc)
except Exception:
    pass


_PA_SHARED = None
_PA_LOCK = threading.RLock()
_PA_ACTIVE_STREAMS = 0
_PA_CREATED_AT = 0.0


def _shared_pyaudio(refresh: bool = False):
    """Один экземпляр PortAudio на процесс. Раньше на КАЖДЫЙ запрос /audio создавались и
    уничтожались два экземпляра; при обрывах клиента это оставляло потоки ОС (~3 на запрос) —
    телефон, переподключающийся каждые несколько секунд, разгонял сервер до сотен потоков.
    refresh=True пересоздаёт экземпляр, только если сейчас нет активных потоков и он старше
    30 с — чтобы увидеть смену устройства вывода по умолчанию."""
    global _PA_SHARED, _PA_CREATED_AT
    import pyaudiowpatch as pyaudio
    with _PA_LOCK:
        if (_PA_SHARED is not None and refresh and _PA_ACTIVE_STREAMS == 0
                and time.monotonic() - _PA_CREATED_AT > 30):
            try:
                _PA_SHARED.terminate()
            except Exception:
                pass
            _PA_SHARED = None
        if _PA_SHARED is None:
            _PA_SHARED = pyaudio.PyAudio()
            _PA_CREATED_AT = time.monotonic()
        return _PA_SHARED


def _pyaudio_lease(refresh: bool = False):
    """QA A-5: shared PortAudio instance AND a lease on it in one atomic step. Before, a request got
    the instance, and only later (when the response started streaming) counted itself as active — a
    second request in between could terminate() the instance under it (crash with «Звук ПК» + mic).
    Every lease must be returned with _audio_stream_exit()."""
    global _PA_ACTIVE_STREAMS
    with _PA_LOCK:
        pa = _shared_pyaudio(refresh=refresh)  # _PA_LOCK is re-entrant (RLock)
        _PA_ACTIVE_STREAMS += 1
        return pa


def _audio_stream_enter():
    global _PA_ACTIVE_STREAMS
    with _PA_LOCK:
        _PA_ACTIVE_STREAMS += 1


def _audio_stream_exit():
    global _PA_ACTIVE_STREAMS
    with _PA_LOCK:
        _PA_ACTIVE_STREAMS = max(0, _PA_ACTIVE_STREAMS - 1)


@streaming_bp.route("/audio")
def audio():
    if not check_token(allow_stream_query=True):
        return jsonify({"message": "Неверный пароль"}), 401

    if request.method == "HEAD" or is_safe_test_mode():
        return jsonify({"status": "safe_mode", "stream": "audio_simulated"})

    log_action("listen_mic")
    # QA R-4: write timeout + "a newer /audio of the same app stops this one" (X-Stream-Client only)
    guard = _stream_guard("audio:mic" if request.args.get("mic") == "1" else "audio:pc", session_fallback=False)

    # Звук ПК по умолчанию захватывается здесь же (WASAPI loopback, pyaudiowpatch): первые
    # данные через ~0,1 с, ровно реальное время. Внешний tools/streamer.exe отвечал на
    # /audio/loopback с задержкой 6–10+ с и копил зависшие соединения: прокси обрывался по
    # таймауту, и звук ПК в приложении не играл вовсе. Rust-путь — только по явному флагу.
    if os.environ.get("PC_CONTROL_RUST_AUDIO") == "1" and _ensure_rust_streamer():
        use_mic = bool(request.args.get("mic") == "1")
        target_path = "/audio/mic" if use_mic else "/audio/loopback"
        rust_url = f"{_rust_streamer_url()}{target_path}"

        def proxy_rust_audio():
            try:
                req = urllib.request.Request(rust_url)
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    guard.set_on_kick(resp.close)
                    while not guard.stop.is_set():
                        chunk = resp.read(8192)
                        if not chunk:
                            break
                        yield chunk
            except Exception as e:
                log_error("rust_audio_proxy", e)

        resp = Response(
            _revocable(_guarded(proxy_rust_audio(), guard), current_session_id()),
            mimetype="audio/wav",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
        )
        resp.call_on_close(guard.release)
        return resp

    system = platform.system()

    if system == "Windows" and not MIC_DEVICE:
        use_mic = bool(request.args.get("mic") == "1")
        import queue as _queue
        # Low-latency bounded queue (~240ms max); drop OLDEST chunk on overflow instead of newest.
        q = _queue.Queue(maxsize=12)
        try:
            import struct
            import pyaudiowpatch as pyaudio
            pa = _pyaudio_lease(refresh=True)
        except Exception as e:
            guard.release()
            return jsonify({"message": f"Не удалось открыть аудиоустройство: {e}"}), 500

        released = [False]

        def _release_lease():
            if not released[0]:
                released[0] = True
                _audio_stream_exit()

        # QA P-4: the device is opened BEFORE answering. Before, opening failed inside the generator
        # (OSError -9999 for the PC microphone) after a 200 had been sent: the phone got an empty body,
        # treated it as a network drop and reconnected forever («Проверка…»).
        try:
            dev = _find_default_mic_device(pa) if use_mic else pa.get_default_wasapi_loopback()
            rate = int(dev.get("defaultSampleRate", 48000))
            raw_channels = max(1, int(dev.get("maxInputChannels", 2)))
            # Spatial/surround (5.1/7.1) WASAPI loopback devices often require opening with their
            # native channel count (e.g. 6/8); downmix to stereo before streaming WAV to phone.
            open_channels = raw_channels if (not use_mic and raw_channels > 2) else min(2, raw_channels)
            out_channels = 2 if open_channels > 2 else open_channels
            dev_idx = dev["index"]

            def _on_audio(in_data, frame_count, time_info, status):
                pcm_bytes = in_data
                if open_channels > 2 and in_data:
                    try:
                        import numpy as _np
                        arr = _np.frombuffer(in_data, dtype=_np.int16).reshape(-1, open_channels)
                        pcm_bytes = arr[:, :2].copy().tobytes()
                    except Exception:
                        pass
                try:
                    q.put_nowait(pcm_bytes)
                except _queue.Full:
                    try:
                        q.get_nowait()
                    except _queue.Empty:
                        pass
                    try:
                        q.put_nowait(pcm_bytes)
                    except _queue.Full:
                        pass
                return (None, pyaudio.paContinue)

            stream = pa.open(
                format=pyaudio.paInt16,
                channels=open_channels,
                rate=rate,
                frames_per_buffer=960,
                input=True,
                input_device_index=dev_idx,
                stream_callback=_on_audio,
                start=True,
            )
        except Exception as e:
            _release_lease()
            guard.release()
            log_error("wasapi_open", e)
            what = "Микрофон ПК недоступен" if use_mic else "Звук ПК недоступен"
            return jsonify({"message": f"{what}: {e}", "error": "audio_device"}), 503

        def _build_wav_header(sample_rate: int, num_channels: int) -> bytes:
            byte_rate = sample_rate * num_channels * 2
            block_align = num_channels * 2
            data_size = 0x7FFFFFFF
            return struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF",
                data_size + 36,
                b"WAVE",
                b"fmt ",
                16,
                1,  # PCM
                num_channels,
                sample_rate,
                byte_rate,
                block_align,
                16,  # bits per sample
                b"data",
                data_size,
            )

        def generate_wasapi_wav():
            # WASAPI loopback НЕ отдаёт данных, пока на ПК ничего не звучит: блокирующий
            # stream.read() висел бесконечно, сервер не замечал отключения телефона, зависшие
            # запросы копились и блокировали открытие новых потоков — звук ПК не возвращался.
            # Поэтому захват через callback (без блокирующего чтения), а в паузах сервер сам
            # отдаёт тишину в реальном времени: соединение живо, обрыв клиента виден сразу.
            try:
                yield _build_wav_header(rate, out_channels)
                bytes_per_sec = rate * out_channels * 2
                frame_align = out_channels * 2
                last = time.monotonic()
                while not guard.stop.is_set():
                    try:
                        pcm = q.get(timeout=0.08)
                        last = time.monotonic()
                    except _queue.Empty:
                        now = time.monotonic()
                        # Cap silence burst to 120ms so a brief stall never injects seconds of lag
                        dt = min(now - last, 0.12)
                        n = int(dt * bytes_per_sec)
                        n -= n % frame_align
                        last = now
                        pcm = b"\x00" * n  # тишина за прошедшее время
                    if pcm:
                        yield pcm
            except GeneratorExit:
                pass
            except Exception as e:
                log_error("wasapi_wav_stream", e)
            finally:
                _close_stream()

        closed = [False]

        def _close_stream():
            # Idempotent: runs from the generator's finally AND from Response.call_on_close (a client
            # that disconnects before the first byte never starts the generator).
            if closed[0]:
                return
            closed[0] = True
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
            _release_lease()

        resp = Response(
            _revocable(_guarded(generate_wasapi_wav(), guard), current_session_id()),
            mimetype="audio/wav",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Connection": "close",
            },
        )
        resp.call_on_close(_close_stream)
        resp.call_on_close(guard.release)
        return resp

    if not MIC_DEVICE:
        guard.release()
        return jsonify({"message": "Микрофон не настроен (MIC_DEVICE_NAME)"}), 400

    if system == "Windows":
        cmd = [
            "ffmpeg", "-f", "dshow", "-i", f"audio={MIC_DEVICE}",
            "-acodec", "libmp3lame", "-b:a", "128k", "-f", "mp3", "-",
        ]
    elif system == "Darwin":
        cmd = [
            "ffmpeg", "-f", "avfoundation", "-i", f":{MIC_DEVICE}",
            "-acodec", "libmp3lame", "-b:a", "128k", "-f", "mp3", "-",
        ]
    else:
        cmd = [
            "ffmpeg", "-f", "alsa", "-i", MIC_DEVICE,
            "-acodec", "libmp3lame", "-b:a", "128k", "-f", "mp3", "-",
        ]

    def generate():
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW
        )
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                yield chunk
        finally:
            proc.kill()

    resp = Response(_revocable(_guarded(generate(), guard), current_session_id()), mimetype="audio/mpeg")
    resp.call_on_close(guard.release)
    return resp


@streaming_bp.route("/screen/monitors")
def screen_monitors():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    with _screen_cfg_lock:
        cfg = dict(_screen_cfg)
    return jsonify({"monitors": _list_monitors(), "config": cfg})


@streaming_bp.route("/screen/config", methods=["POST"])
def screen_config():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    with _screen_cfg_lock:
        previous = dict(_screen_cfg)
        if "monitor" in data and data["monitor"] is not None and not isinstance(data["monitor"], bool):
            try:
                _screen_cfg["monitor"] = max(0, int(data["monitor"]))
            except (ValueError, TypeError, OverflowError):
                pass
        if "height" in data and data["height"] is not None and not isinstance(data["height"], bool):
            try:
                h = int(data["height"])
                # Допустимые пользовательские разрешения: 480, 720, 1080, 0 (Исходное)
                if h in (0, 480, 720, 1080):
                    _screen_cfg["height"] = h
                elif h >= 900:
                    _screen_cfg["height"] = 1080
                elif h >= 600:
                    _screen_cfg["height"] = 720
                elif h > 0:
                    _screen_cfg["height"] = 480
                else:
                    _screen_cfg["height"] = 0
            except (ValueError, TypeError, OverflowError):
                pass
        if "fps" in data and data["fps"] is not None and not isinstance(data["fps"], bool):
            try:
                f = int(data["fps"])
                # Допустимые значения FPS: 30, 60, 90
                if f in (30, 60, 90):
                    _screen_cfg["fps"] = f
                elif f >= 75:
                    _screen_cfg["fps"] = 90
                elif f >= 45:
                    _screen_cfg["fps"] = 60
                else:
                    _screen_cfg["fps"] = 30
            except (ValueError, TypeError, OverflowError):
                pass
        # Качество и кодек всегда выбираются автоматически для наилучшей стабильности и картинки
        _screen_cfg["quality"] = "auto"
        _screen_cfg["codec"] = "auto"
        if "bitrate" in data and data["bitrate"] is not None and not isinstance(data["bitrate"], bool):
            try:
                b = int(data["bitrate"])
                _screen_cfg["bitrate"] = max(0, min(100_000_000, b))
            except (ValueError, TypeError, OverflowError):
                pass

        cfg = dict(_screen_cfg)

    # Never hold _screen_cfg_lock across disk persistence or encoder probing.
    if not update_config_section("screen", cfg):
        with _screen_cfg_lock:
            _screen_cfg.update(previous)
        return jsonify({"message": "Could not save screen settings"}), 500

    # Never block POST /screen/config on cold PyAV/GPU encoder probing (caused 45s cold-start stall).
    if _DETECTED_ENCODERS is not None:
        enc_name, _, _ = pick_best_encoder(cfg.get("codec", "auto"))
    else:
        prewarm_streaming_async()
        enc_name = "auto"
    with _telemetry_lock:
        _screen_telemetry["target_resolution"] = f"{cfg['height']}p" if cfg['height'] > 0 else "Исходное"
        _screen_telemetry["target_fps"] = cfg["fps"]
        _screen_telemetry["quality"] = "auto"

    res_lbl = f"{cfg['height']}p" if cfg['height'] > 0 else "Исходное"
    return jsonify({
        "config": cfg,
        "encoder": enc_name,
        "message": f"Экран {cfg['monitor']} · {res_lbl} · {cfg['fps']} FPS"
    })


@streaming_bp.route("/screen/telemetry")
@streaming_bp.route("/screen/stats")
def screen_stats():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    with _screen_cfg_lock:
        cfg = dict(_screen_cfg)
    if _DETECTED_ENCODERS is not None:
        enc_name, _, _ = pick_best_encoder(cfg.get("codec", "auto"))
    else:
        prewarm_streaming_async()
        enc_name = "auto"
    with _telemetry_lock:
        stats = dict(_screen_telemetry)
    active_video = any(k.endswith((":h264", ":mjpeg")) for k in _streams.active_keys())
    stats["active"] = bool(active_video or _webrtc_pcs_by_source["screen"])
    stats["target_resolution"] = f"{cfg['height']}p" if cfg['height'] > 0 else "Исходное"
    stats["target_fps"] = cfg["fps"]
    stats["quality"] = "auto"
    stats["active_codec"] = "h264"
    if stats.get("encoder") in ("Auto", "Detecting..."):
        stats["encoder"] = enc_name
    stats["hardware_accelerated"] = "nvenc" in enc_name or "amf" in enc_name or "qsv" in enc_name
    return jsonify(stats)


@streaming_bp.route("/screen/encoders")
def screen_encoders():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    return jsonify({
        "encoders": get_detected_encoders(),
        "recommended": pick_best_encoder("auto")[0]
    })


class _CursorPainter:
    """Draws the current Windows mouse pointer into a GDI memory DC (screen capture frames).
    Hotspots are cached per cursor handle; nothing is allocated per frame."""

    DI_NORMAL = 0x0003
    CURSOR_SHOWING = 0x00000001

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class CURSORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("hCursor", ctypes.c_void_p), ("ptScreenPos", wintypes.POINT)]

        class ICONINFO(ctypes.Structure):
            _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                        ("hbmMask", ctypes.c_void_p), ("hbmColor", ctypes.c_void_p)]

        self._ctypes = ctypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
        self.user32.GetCursorInfo.restype = wintypes.BOOL
        self.user32.GetIconInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(ICONINFO)]
        self.user32.GetIconInfo.restype = wintypes.BOOL
        self.user32.DrawIconEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                           ctypes.c_int, ctypes.c_int, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        self.user32.DrawIconEx.restype = wintypes.BOOL
        self.gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        self.ci = CURSORINFO()
        self._ci_size = ctypes.sizeof(CURSORINFO)
        self.ci.cbSize = self._ci_size
        self._ICONINFO = ICONINFO
        self._hotspots: dict[int, tuple[int, int]] = {}

    def _hotspot(self, hcursor: int) -> tuple[int, int]:
        hs = self._hotspots.get(hcursor)
        if hs is None:
            ii = self._ICONINFO()
            hs = (0, 0)
            if self.user32.GetIconInfo(hcursor, self._ctypes.byref(ii)):
                hs = (int(ii.xHotspot), int(ii.yHotspot))
                for bm in (ii.hbmMask, ii.hbmColor):
                    if bm:
                        self.gdi32.DeleteObject(bm)
            if len(self._hotspots) > 64:
                self._hotspots.clear()
            self._hotspots[hcursor] = hs
        return hs

    def draw(self, hdc, origin_x: int, origin_y: int) -> bool:
        """Draws the pointer at its screen position relative to (origin_x, origin_y).
        Returns True if something was drawn."""
        try:
            # cbSize задаём перед КАЖДЫМ вызовом: Windows обнуляет его в структуре после
            # GetCursorInfo, и все следующие вызовы падали с ERROR_INVALID_PARAMETER (87) —
            # курсор рисовался только в самом первом кадре, а на телефоне его не было видно.
            self.ci.cbSize = self._ci_size
            if not self.user32.GetCursorInfo(self._ctypes.byref(self.ci)):
                return False
            if not (self.ci.flags & self.CURSOR_SHOWING) or not self.ci.hCursor:
                return False
            hx, hy = self._hotspot(self.ci.hCursor)
            if isinstance(hdc, int) and hdc < 0:
                hdc += 1 << 64  # handle returned through a c_int restype: restore sign extension
            x = self.ci.ptScreenPos.x - hx - origin_x
            y = self.ci.ptScreenPos.y - hy - origin_y
            return bool(self.user32.DrawIconEx(hdc, x, y, self.ci.hCursor, 0, 0, 0, None, self.DI_NORMAL))
        except Exception:
            return False


def copy_bgra_into_plane(plane, src, width: int, height: int) -> None:
    """Copies a tightly packed BGRA image (width*4 bytes per row) into a PyAV plane.

    QA A-2: PyAV pads every row to its own line_size (1366 px → 5472 bytes per row, not 5464), so
    plane.update() rejected the frame ("got 4196352 bytes; need 4202496") on screens whose width*4 is
    not a multiple of 32 — the phone got a black screen and endless reconnects."""
    row = width * 4
    if plane.line_size == row:
        plane.update(src)
        return
    import numpy as np
    dst = np.frombuffer(plane, dtype=np.uint8).reshape(-1, plane.line_size)
    srcv = np.frombuffer(src, dtype=np.uint8, count=row * height).reshape(height, row)
    dst[:height, :row] = srcv


def _compute_stream_dimensions(mon_w: int, mon_h: int, req_h: int) -> tuple[int, int]:
    """Computes even (width, height) preserving monitor aspect ratio while capping extreme
    ultrawide / multi-monitor (monitor=0 = 3840x1080) widths that break mobile MediaCodec."""
    mon_w = max(2, int(mon_w))
    mon_h = max(2, int(mon_h))
    if req_h <= 0 or req_h >= mon_h:
        target_w = mon_w
        target_h = mon_h
    else:
        target_h = int(req_h)
        target_w = int(round(mon_w * (target_h / mon_h)))
    # Cap width so dual-monitor 3840x1080 scales cleanly to 1920x540 (or 2560x720 for Original)
    # instead of exceeding Android H.264 hardware decoder limits (Level 5.2 / max width 1920-2560).
    max_w = 2560 if req_h <= 0 else max(1920, int(round(req_h * (16.0 / 9.0))))
    if target_w > max_w:
        scale = max_w / float(target_w)
        target_w = max_w
        target_h = max(2, int(round(target_h * scale)))
    target_w = max(2, (target_w // 2) * 2)
    target_h = max(2, (target_h // 2) * 2)
    return target_w, target_h


class _FastDIBSection:
    """Высокопроизводительный прямой захват экрана Windows через DIB-секцию без промежуточных аллокаций памяти."""
    def __init__(self, left: int, top: int, width: int, height: int):
        import ctypes
        from ctypes import wintypes
        self.left = int(left)
        self.top = int(top)
        self.width = int(width)
        self.height = int(height)
        self.srcdc = None
        self.memdc = None
        self.dib = None
        self._old_bmp = None

        # Private WinDLL instances with strict 64-bit pointer/handle prototypes (prevents c_int truncation)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.user32.GetDC.argtypes = [wintypes.HWND]
        self.user32.GetDC.restype = wintypes.HDC
        self.user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        self.user32.ReleaseDC.restype = ctypes.c_int
        self.gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        self.gdi32.CreateCompatibleDC.restype = wintypes.HDC
        self.gdi32.DeleteDC.argtypes = [wintypes.HDC]
        self.gdi32.DeleteDC.restype = wintypes.BOOL
        self.gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        self.gdi32.SelectObject.restype = wintypes.HGDIOBJ
        self.gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        self.gdi32.DeleteObject.restype = wintypes.BOOL
        self.gdi32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        self.gdi32.BitBlt.restype = wintypes.BOOL
        self.gdi32.GdiFlush.argtypes = []
        self.gdi32.GdiFlush.restype = wintypes.BOOL

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]

        self.gdi32.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        self.gdi32.CreateDIBSection.restype = wintypes.HBITMAP

        try:
            self.srcdc = self.user32.GetDC(None)
            if not self.srcdc:
                raise RuntimeError("GetDC(0) failed")
            self.memdc = self.gdi32.CreateCompatibleDC(self.srcdc)
            if not self.memdc:
                raise RuntimeError("CreateCompatibleDC failed")

            self.bmi = BITMAPINFO()
            self.bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            self.bmi.bmiHeader.biWidth = self.width
            self.bmi.bmiHeader.biHeight = -self.height  # top-down DIB
            self.bmi.bmiHeader.biPlanes = 1
            self.bmi.bmiHeader.biBitCount = 32
            self.bmi.bmiHeader.biCompression = 0

            self.dib_bits = ctypes.c_void_p()
            self.dib = self.gdi32.CreateDIBSection(
                self.memdc,
                ctypes.byref(self.bmi),
                0,
                ctypes.byref(self.dib_bits),
                None,
                0,
            )
            if not self.dib or not self.dib_bits.value:
                raise RuntimeError("Failed to create DIB section for screen capture")
            self._old_bmp = self.gdi32.SelectObject(self.memdc, self.dib)
            size = self.width * self.height * 4
            self.buf = (ctypes.c_char * size).from_address(self.dib_bits.value)
            self.draw_cursor_enabled = True
            self._cursor = _CursorPainter()
        except Exception:
            self.close()
            raise

    def grab_into(self, vf) -> bool:
        SRCCOPY = 0x00CC0020
        res = self.gdi32.BitBlt(
            self.memdc, 0, 0, self.width, self.height, self.srcdc, self.left, self.top, SRCCOPY
        )
        if not res:
            return False
        if self.draw_cursor_enabled:
            # BitBlt never contains the mouse pointer (it is a hardware overlay):
            # draw it into the frame, otherwise the phone sees no cursor.
            self._cursor.draw(self.memdc, self.left, self.top)
        self.gdi32.GdiFlush()
        copy_bgra_into_plane(vf.planes[0], self.buf, self.width, self.height)
        return True

    def close(self):
        try:
            if getattr(self, "memdc", None):
                if getattr(self, "_old_bmp", None):
                    self.gdi32.SelectObject(self.memdc, self._old_bmp)
                    self._old_bmp = None
                if getattr(self, "dib", None):
                    self.gdi32.DeleteObject(self.dib)
                    self.dib = None
                self.gdi32.DeleteDC(self.memdc)
                self.memdc = None
            if getattr(self, "srcdc", None):
                self.user32.ReleaseDC(None, self.srcdc)
                self.srcdc = None
        except Exception:
            pass


class _DxgiCapturer:
    """Zero-dependency pure-ctypes Windows DXGI Desktop Duplication capturer (~1.5 ms/frame on 1080p,
    10-12x faster than GDI BitBlt). Uses a tiny 96x96 GDI patch to composite the real Windows mouse
    cursor reliably on every frame, and reuses the clean desktop frame on DXGI_ERROR_WAIT_TIMEOUT."""

    _DXGI_ERROR_WAIT_TIMEOUT = -2005270489  # 0x887A0027
    _PATCH_SIZE = 96

    def __init__(self, left: int, top: int, width: int, height: int):
        import ctypes
        from ctypes import wintypes
        import numpy as np

        self._ctypes = ctypes
        self._np = np
        self.left = int(left)
        self.top = int(top)
        self.width = int(width)
        self.height = int(height)
        self.lost = False
        self._has_frame = False
        self._com_objs: list = []
        self._dupl = None
        self._context = None
        self._staging = None
        self._patch_dib = None
        self._clean_bgra = np.zeros((self.height, self.width * 4), dtype=np.uint8)
        self.draw_cursor_enabled = True
        self._cursor = _CursorPainter()

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", ctypes.c_uint32),
                ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8),
            ]

            @classmethod
            def from_str(cls, s: str):
                import uuid
                u = uuid.UUID(s)
                b = u.bytes_le
                return cls.from_buffer_copy(b)

        class DXGI_OUTPUT_DESC(ctypes.Structure):
            _fields_ = [
                ("DeviceName", ctypes.c_wchar * 32),
                ("DesktopCoordinates", wintypes.RECT),
                ("AttachedToDesktop", wintypes.BOOL),
                ("Rotation", ctypes.c_uint32),
                ("Monitor", ctypes.c_void_p),
            ]

        class DXGI_SAMPLE_DESC(ctypes.Structure):
            _fields_ = [("Count", ctypes.c_uint32), ("Quality", ctypes.c_uint32)]

        class D3D11_TEXTURE2D_DESC(ctypes.Structure):
            _fields_ = [
                ("Width", ctypes.c_uint32),
                ("Height", ctypes.c_uint32),
                ("MipLevels", ctypes.c_uint32),
                ("ArraySize", ctypes.c_uint32),
                ("Format", ctypes.c_uint32),
                ("SampleDesc", DXGI_SAMPLE_DESC),
                ("Usage", ctypes.c_uint32),
                ("BindFlags", ctypes.c_uint32),
                ("CPUAccessFlags", ctypes.c_uint32),
                ("MiscFlags", ctypes.c_uint32),
            ]

        class DXGI_OUTDUPL_POINTER_POSITION(ctypes.Structure):
            _fields_ = [("Position", wintypes.POINT), ("Visible", wintypes.BOOL)]

        class DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
            _fields_ = [
                ("LastPresentTime", ctypes.c_int64),
                ("LastMouseUpdateTime", ctypes.c_int64),
                ("AccumulatedFrames", ctypes.c_uint32),
                ("RectsCoalesced", wintypes.BOOL),
                ("ProtectedContentMaskedOut", wintypes.BOOL),
                ("PointerPosition", DXGI_OUTDUPL_POINTER_POSITION),
                ("TotalMetadataBufferSize", ctypes.c_uint32),
                ("PointerShapeBufferSize", ctypes.c_uint32),
            ]

        class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
            _fields_ = [
                ("pData", ctypes.c_void_p),
                ("RowPitch", ctypes.c_uint32),
                ("DepthPitch", ctypes.c_uint32),
            ]

        self._GUID = GUID
        self._FRAME_INFO = DXGI_OUTDUPL_FRAME_INFO
        self._MAPPED = D3D11_MAPPED_SUBRESOURCE
        self._IID_TEXTURE2D = GUID.from_str("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

        try:
            dxgi = ctypes.WinDLL("dxgi")
            d3d11 = ctypes.WinDLL("d3d11")
            dxgi.CreateDXGIFactory1.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
            dxgi.CreateDXGIFactory1.restype = ctypes.c_long
            d3d11.D3D11CreateDevice.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            d3d11.D3D11CreateDevice.restype = ctypes.c_long

            iid_factory1 = GUID.from_str("770aae78-f26f-4dba-a829-253c83d1b387")
            iid_output1 = GUID.from_str("00cddea8-939b-4b83-a340-a685226666cc")

            factory = ctypes.c_void_p()
            hr = dxgi.CreateDXGIFactory1(ctypes.byref(iid_factory1), ctypes.byref(factory))
            if hr != 0 or not factory.value:
                raise RuntimeError(f"CreateDXGIFactory1 failed: 0x{hr & 0xFFFFFFFF:08x}")
            self._com_objs.append(factory)

            matched_adapter = None
            matched_output = None
            idx_a = 0
            while idx_a < 16:
                adapter = ctypes.c_void_p()
                hr = self._com_call(factory, 12, ctypes.c_long, [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
                                    idx_a, ctypes.byref(adapter))
                if hr != 0 or not adapter.value:
                    break
                idx_o = 0
                found = False
                while idx_o < 16:
                    output = ctypes.c_void_p()
                    hr_o = self._com_call(adapter, 7, ctypes.c_long, [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
                                          idx_o, ctypes.byref(output))
                    if hr_o != 0 or not output.value:
                        break
                    desc = DXGI_OUTPUT_DESC()
                    hr_d = self._com_call(output, 7, ctypes.c_long, [ctypes.POINTER(DXGI_OUTPUT_DESC)],
                                          ctypes.byref(desc))
                    if hr_d == 0 and desc.AttachedToDesktop:
                        rc = desc.DesktopCoordinates
                        if (rc.left == self.left and rc.top == self.top
                                and (rc.right - rc.left) == self.width
                                and (rc.bottom - rc.top) == self.height):
                            matched_adapter = adapter
                            matched_output = output
                            found = True
                            break
                    self._com_release(output)
                    idx_o += 1
                if found:
                    break
                self._com_release(adapter)
                idx_a += 1

            if not matched_adapter or not matched_output:
                raise RuntimeError("No matching DXGI output for requested monitor bounds")
            self._com_objs.extend([matched_adapter, matched_output])

            device = ctypes.c_void_p()
            context = ctypes.c_void_p()
            feature_level = ctypes.c_uint32()
            hr = d3d11.D3D11CreateDevice(
                matched_adapter, 0, None, 0, None, 0, 7,  # D3D_DRIVER_TYPE_UNKNOWN=0, D3D11_SDK_VERSION=7
                ctypes.byref(device), ctypes.byref(feature_level), ctypes.byref(context),
            )
            if hr != 0 or not device.value or not context.value:
                raise RuntimeError(f"D3D11CreateDevice failed: 0x{hr & 0xFFFFFFFF:08x}")
            self._com_objs.extend([device, context])

            output1 = ctypes.c_void_p()
            hr = self._com_call(matched_output, 0, ctypes.c_long,
                                [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                                ctypes.byref(iid_output1), ctypes.byref(output1))
            if hr != 0 or not output1.value:
                raise RuntimeError(f"QI IDXGIOutput1 failed: 0x{hr & 0xFFFFFFFF:08x}")
            self._com_objs.append(output1)

            dupl = ctypes.c_void_p()
            hr = self._com_call(output1, 22, ctypes.c_long,
                                [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                                device, ctypes.byref(dupl))
            if hr != 0 or not dupl.value:
                raise RuntimeError(f"DuplicateOutput failed: 0x{hr & 0xFFFFFFFF:08x}")
            self._com_objs.append(dupl)

            tex_desc = D3D11_TEXTURE2D_DESC()
            tex_desc.Width = self.width
            tex_desc.Height = self.height
            tex_desc.MipLevels = 1
            tex_desc.ArraySize = 1
            tex_desc.Format = 87  # DXGI_FORMAT_B8G8R8A8_UNORM
            tex_desc.SampleDesc = DXGI_SAMPLE_DESC(1, 0)
            tex_desc.Usage = 3  # D3D11_USAGE_STAGING
            tex_desc.BindFlags = 0
            tex_desc.CPUAccessFlags = 0x20000  # D3D11_CPU_ACCESS_READ
            tex_desc.MiscFlags = 0

            staging = ctypes.c_void_p()
            hr = self._com_call(device, 5, ctypes.c_long,
                                [ctypes.POINTER(D3D11_TEXTURE2D_DESC), ctypes.c_void_p,
                                 ctypes.POINTER(ctypes.c_void_p)],
                                ctypes.byref(tex_desc), None, ctypes.byref(staging))
            if hr != 0 or not staging.value:
                raise RuntimeError(f"CreateTexture2D(staging) failed: 0x{hr & 0xFFFFFFFF:08x}")
            self._com_objs.append(staging)

            self._dupl = dupl
            self._context = context
            self._staging = staging

            # Tiny 96x96 DIB scratch surface for fast cursor compositing (~0.15 ms)
            try:
                self._patch_dib = _FastDIBSection(0, 0, self._PATCH_SIZE, self._PATCH_SIZE)
                self._patch_dib.draw_cursor_enabled = False
            except Exception:
                self._patch_dib = None
        except Exception:
            self.close()
            raise

    def _com_call(self, obj, index: int, restype, argtypes, *args):
        ctypes = self._ctypes
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return proto(vtable[index])(obj, *args)

    def _com_release(self, obj):
        if obj and obj.value:
            try:
                self._com_call(obj, 2, self._ctypes.c_ulong, [])
            except Exception:
                pass
            obj.value = None

    def _composite_cursor(self, plane) -> None:
        if not self.draw_cursor_enabled or self._patch_dib is None:
            return
        ctypes = self._ctypes
        np = self._np
        try:
            self._cursor.ci.cbSize = self._cursor._ci_size
            if not self._cursor.user32.GetCursorInfo(ctypes.byref(self._cursor.ci)):
                return
            if not (self._cursor.ci.flags & self._cursor.CURSOR_SHOWING) or not self._cursor.ci.hCursor:
                return
            hx, hy = self._cursor._hotspot(self._cursor.ci.hCursor)
            cx = self._cursor.ci.ptScreenPos.x - hx - self.left
            cy = self._cursor.ci.ptScreenPos.y - hy - self.top
            ps = self._PATCH_SIZE
            if cx >= self.width or cy >= self.height or cx + ps <= 0 or cy + ps <= 0:
                return
            px0 = max(0, min(self.width - ps, cx))
            py0 = max(0, min(self.height - ps, cy))
            pw = min(ps, self.width - px0)
            ph = min(ps, self.height - py0)
            if pw <= 0 or ph <= 0:
                return
            dst = np.frombuffer(plane, dtype=np.uint8).reshape(-1, plane.line_size)
            patch = np.frombuffer(self._patch_dib.buf, dtype=np.uint8).reshape(ps, ps * 4)
            patch[:ph, :pw * 4] = dst[py0:py0 + ph, px0 * 4:(px0 + pw) * 4]
            self._cursor.user32.DrawIconEx(
                self._patch_dib.memdc, cx - px0, cy - py0,
                self._cursor.ci.hCursor, 0, 0, 0, None, self._cursor.DI_NORMAL,
            )
            self._patch_dib.gdi32.GdiFlush()
            dst[py0:py0 + ph, px0 * 4:(px0 + pw) * 4] = patch[:ph, :pw * 4]
        except Exception:
            pass

    def grab_into(self, vf, timeout_ms: int = 8) -> bool:
        if self.lost or self._dupl is None:
            return False
        ctypes = self._ctypes
        np = self._np
        frame_info = self._FRAME_INFO()
        desktop_res = ctypes.c_void_p()
        hr = self._com_call(
            self._dupl, 8, ctypes.c_long,
            [ctypes.c_uint32, ctypes.POINTER(self._FRAME_INFO), ctypes.POINTER(ctypes.c_void_p)],
            timeout_ms, ctypes.byref(frame_info), ctypes.byref(desktop_res),
        )
        if hr == 0:
            tex = ctypes.c_void_p()
            try:
                hr_qi = self._com_call(
                    desktop_res, 0, ctypes.c_long,
                    [ctypes.POINTER(self._GUID), ctypes.POINTER(ctypes.c_void_p)],
                    ctypes.byref(self._IID_TEXTURE2D), ctypes.byref(tex),
                )
                if hr_qi != 0 or not tex.value:
                    return False
                # CopyResource (ID3D11DeviceContext vtable slot 47)
                self._com_call(self._context, 47, None, [ctypes.c_void_p, ctypes.c_void_p],
                               self._staging, tex)
            finally:
                self._com_release(tex)
                self._com_release(desktop_res)
                self._com_call(self._dupl, 14, ctypes.c_long, [])  # ReleaseFrame

            mapped = self._MAPPED()
            hr_map = self._com_call(
                self._context, 14, ctypes.c_long,
                [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                 ctypes.POINTER(self._MAPPED)],
                self._staging, 0, 1, 0, ctypes.byref(mapped),  # D3D11_MAP_READ = 1
            )
            if hr_map != 0 or not mapped.pData:
                return False
            try:
                row_bytes = self.width * 4
                pitch = int(mapped.RowPitch)
                raw_buf = (ctypes.c_uint8 * (pitch * self.height)).from_address(mapped.pData)
                src_view = np.frombuffer(raw_buf, dtype=np.uint8).reshape(self.height, pitch)
                self._clean_bgra[:, :] = src_view[:, :row_bytes]
                self._has_frame = True
            finally:
                self._com_call(self._context, 15, None, [ctypes.c_void_p, ctypes.c_uint32],
                               self._staging, 0)  # Unmap
        elif hr == self._DXGI_ERROR_WAIT_TIMEOUT:
            if not self._has_frame:
                return False
        else:
            # DXGI_ERROR_ACCESS_LOST (0x887A0026) on UAC / mode change / lock screen
            self.lost = True
            return False

        copy_bgra_into_plane(vf.planes[0], self._clean_bgra, self.width, self.height)
        self._composite_cursor(vf.planes[0])
        return True

    def close(self):
        if getattr(self, "_patch_dib", None) is not None:
            try:
                self._patch_dib.close()
            except Exception:
                pass
            self._patch_dib = None
        for obj in reversed(getattr(self, "_com_objs", [])):
            self._com_release(obj)
        self._com_objs = []
        self._dupl = None
        self._context = None
        self._staging = None


@streaming_bp.route("/screen/h264_stream")
def screen_h264_stream():
    """
    Прямой низколатентный H.264 видеопоток для нативного Android-плеера (MediaCodec + SurfaceView).
    Поддерживает как фреймированный поток PC01 (быстрый разбор без аллокаций), так и сырой Annex-B поток.
    Конвейер: DXGI Desktop Duplication (~1.5 мс, с фоллбеком на GDI DIB/mss) в Thread 1 + аппаратный
    NVENC/AMF/QSV (VBR zero-latency, max_b_frames=0) или libx264 в Thread 2.
    """
    if not check_token(allow_stream_query=True):
        return jsonify({"message": "Неверный пароль"}), 401
    if platform.system() != "Windows":
        return jsonify({"message": "Демонстрация экрана доступна только на Windows"}), 400

    log_action("screen_h264_stream")

    import fractions
    import struct
    import queue
    import av
    import mss
    from av.video.reformatter import Colorspace, ColorRange, Interpolation

    with _screen_cfg_lock:
        cfg = dict(_screen_cfg)

    # Запрос параметров с проверкой границ
    req_mon = request.args.get("monitor", type=int, default=cfg["monitor"])
    req_h = request.args.get("height", type=int, default=cfg["height"])
    req_fps = request.args.get("fps", type=int, default=cfg["fps"])
    req_bitrate = request.args.get("bitrate", type=int, default=cfg["bitrate"])
    is_framed = (request.args.get("format") != "raw")

    # Determine target monitor & dimensions up front so we can advertise X-Video-Width/Height headers
    # before the first byte and cap SO_SNDBUF=128KB (prevents multi-second TCP bufferbloat on Wi-Fi).
    target_fps = 90 if req_fps >= 75 else (60 if req_fps >= 45 else 30)
    mon_snapshot = None
    try:
        _attach_input_desktop()
        with mss.MSS() as _probe_sct:
            _mons = _probe_sct.monitors
            _mon_idx = req_mon if (0 <= req_mon < len(_mons)) else (1 if len(_mons) > 1 else 0)
            mon_snapshot = dict(_mons[_mon_idx])
    except Exception:
        mon_snapshot = {"left": 0, "top": 0, "width": 1920, "height": 1080}

    target_w, target_h_even = _compute_stream_dimensions(mon_snapshot["width"], mon_snapshot["height"], req_h)
    bitrate = compute_target_bitrate(target_h_even, target_fps, "auto", req_bitrate)

    # QA R-4: register & preempt old stream BEFORE probing/opening encoders so a superseded stream
    # never wastes GPU NVENC sessions or blocks on cold init.
    guard = _stream_guard("h264", session_fallback=True)
    enc_name, profile, enc_opts = pick_best_encoder("auto", bitrate)

    def generate_h264_stream():
        if guard.stop.is_set():
            return
        _attach_input_desktop()
        codec_ctx = None
        has_winmm = False
        cap_thread = None
        stop_capture = threading.Event()
        guard.set_on_kick(stop_capture.set)
        try:
            try:
                import ctypes
                if hasattr(ctypes, "windll") and hasattr(ctypes.windll, "winmm"):
                    ctypes.windll.winmm.timeBeginPeriod(1)
                    has_winmm = True
            except Exception:
                has_winmm = False

            mon = dict(mon_snapshot)
            mon_w, mon_h = mon["width"], mon["height"]

            # Надежная инициализация кодека с защитой от сбоя драйвера GPU
            opened_enc = enc_name
            enc_pix_fmt = "yuv420p"
            try:
                codec_ctx = av.CodecContext.create(enc_name, "w")
                enc_pix_fmt = _configure_h264_context(
                    codec_ctx, target_w, target_h_even, bitrate, target_fps, enc_opts, profile
                )
            except Exception as e:
                log_error("hw_encoder_open_failed", e)
                _close_codec_ctx(codec_ctx)
                opened_enc = "libx264"
                sw_name, sw_prof, sw_opts = pick_best_encoder("software", bitrate)
                codec_ctx = av.CodecContext.create(sw_name, "w")
                enc_pix_fmt = _configure_h264_context(
                    codec_ctx, target_w, target_h_even, bitrate, target_fps, sw_opts, sw_prof
                )

            with _telemetry_lock:
                _screen_telemetry["encoder"] = opened_enc
                _screen_telemetry["bitrate_kbps"] = bitrate // 1000
                _screen_telemetry["target_resolution"] = f"{target_w}x{target_h_even}"
                _screen_telemetry["target_fps"] = target_fps
                _screen_telemetry["hardware_accelerated"] = opened_enc != "libx264"

            # QA A-4: pool of 3 buffers + queue of free ones prevents capture/encoder tearing.
            free_bufs = queue.Queue()
            for _ in range(3):
                free_bufs.put(av.VideoFrame(mon_w, mon_h, "bgra"))
            frame_queue = queue.Queue(maxsize=1)

            cap_stats = [0.0, 0]

            def capture_worker():
                # Own DXGI / DIB / MSS strictly inside capture_worker's try/finally so the main
                # thread can NEVER free GDI memory while BitBlt/DXGI is still running (eliminates UAF).
                _attach_input_desktop()
                dxgi_cap = None
                dib_cap = None
                sct_local = None
                dxgi_retry_at = 0.0
                try:
                    if platform.system() == "Windows" and req_mon != 0:
                        try:
                            dxgi_cap = _DxgiCapturer(mon["left"], mon["top"], mon_w, mon_h)
                        except Exception:
                            dxgi_cap = None
                    if dxgi_cap is None and platform.system() == "Windows":
                        try:
                            dib_cap = _FastDIBSection(mon["left"], mon["top"], mon_w, mon_h)
                        except Exception as ex:
                            log_error("fast_dib_section_init_failed", ex)
                            dib_cap = None
                    if dxgi_cap is None and dib_cap is None:
                        try:
                            sct_local = mss.MSS()
                        except Exception:
                            sct_local = None

                    cap_interval = 1.0 / target_fps
                    next_cap = time.perf_counter()

                    while not stop_capture.is_set() and not guard.stop.is_set():
                        try:
                            cur_vf = free_bufs.get(timeout=min(0.05, cap_interval))
                        except queue.Empty:
                            continue  # encoder holds all buffers: skip this tick

                        grab_ok = False
                        backend_name = "mss"
                        t_grab = time.perf_counter()

                        if dxgi_cap is not None and not dxgi_cap.lost:
                            try:
                                grab_ok = dxgi_cap.grab_into(cur_vf, timeout_ms=max(2, int(cap_interval * 500)))
                                if grab_ok:
                                    backend_name = "dxgi"
                            except Exception:
                                dxgi_cap.lost = True
                                grab_ok = False
                            if dxgi_cap.lost:
                                dxgi_cap.close()
                                dxgi_cap = None
                                dxgi_retry_at = time.monotonic() + 2.0
                        elif dxgi_cap is None and req_mon != 0 and dxgi_retry_at and time.monotonic() >= dxgi_retry_at:
                            dxgi_retry_at = 0.0
                            try:
                                dxgi_cap = _DxgiCapturer(mon["left"], mon["top"], mon_w, mon_h)
                            except Exception:
                                dxgi_cap = None

                        if not grab_ok and platform.system() == "Windows":
                            if dib_cap is None:
                                try:
                                    dib_cap = _FastDIBSection(mon["left"], mon["top"], mon_w, mon_h)
                                except Exception:
                                    dib_cap = None
                            if dib_cap is not None:
                                try:
                                    grab_ok = dib_cap.grab_into(cur_vf)
                                    if grab_ok:
                                        backend_name = "dib"
                                except Exception:
                                    grab_ok = False

                        if not grab_ok:
                            if sct_local is None:
                                try:
                                    sct_local = mss.MSS()
                                except Exception:
                                    sct_local = None
                            if sct_local is not None:
                                try:
                                    raw = sct_local.grab(mon)
                                    copy_bgra_into_plane(cur_vf.planes[0], raw.raw, mon_w, mon_h)
                                    grab_ok = True
                                    backend_name = "mss"
                                except Exception:
                                    _attach_input_desktop()
                                    grab_ok = False

                        if grab_ok:
                            t_done = time.perf_counter()
                            cap_stats[0] += t_done - t_grab
                            cap_stats[1] += 1
                            if cap_stats[1] >= 120:
                                avg_ms = cap_stats[0] * 1000 / cap_stats[1]
                                with _telemetry_lock:
                                    _screen_telemetry["capture_ms"] = round(avg_ms, 2)
                                _stream_log.info("capture avg %.2f ms over %d frames (%s)", avg_ms, cap_stats[1], backend_name)
                                cap_stats[0], cap_stats[1] = 0.0, 0
                            # Drop any stale queued frame so latency never accumulates
                            try:
                                old_vf, _ = frame_queue.get_nowait()
                                free_bufs.put(old_vf)
                            except queue.Empty:
                                pass
                            try:
                                frame_queue.put_nowait((cur_vf, t_done))
                            except queue.Full:
                                free_bufs.put(cur_vf)
                        else:
                            free_bufs.put(cur_vf)

                        next_cap += cap_interval
                        sleep_time = next_cap - time.perf_counter()
                        if sleep_time > 0:
                            stop_capture.wait(sleep_time)
                        elif sleep_time < -cap_interval:
                            next_cap = time.perf_counter()
                finally:
                    if dxgi_cap is not None:
                        dxgi_cap.close()
                    if dib_cap is not None:
                        dib_cap.close()
                    if sct_local is not None:
                        try:
                            sct_local.close()
                        except Exception:
                            pass

            cap_thread = threading.Thread(target=capture_worker, name="pc-capture-worker", daemon=True)
            cap_thread.start()

            frame_idx = 0
            stream_t0 = None
            last_idr_at = 0.0
            last_frame_at = time.monotonic()
            fps_win_start = last_frame_at
            fps_win_frames = 0
            consecutive_enc_errors = 0
            extradata_prefix = bytes(codec_ctx.extradata) if getattr(codec_ctx, "extradata", None) else b""
            reformatter = None
            try:
                from av.video.reformatter import VideoReformatter
                reformatter = VideoReformatter()
            except Exception:
                reformatter = None

            while not stop_capture.is_set() and not guard.stop.is_set():
                try:
                    vf, t_cap = frame_queue.get(timeout=0.5)
                    last_frame_at = time.monotonic()
                except queue.Empty:
                    if stop_capture.is_set() or guard.stop.is_set() or (time.monotonic() - last_frame_at > STREAM_NO_FRAME_TIMEOUT):
                        break
                    continue

                try:
                    t_enc_start = time.perf_counter()
                    try:
                        if reformatter is not None:
                            yuv = reformatter.reformat(
                                vf,
                                width=target_w,
                                height=target_h_even,
                                format=enc_pix_fmt,
                                dst_colorspace=Colorspace.ITU709,
                                dst_color_range=ColorRange.MPEG,
                                interpolation=Interpolation.FAST_BILINEAR,
                            )
                        else:
                            yuv = vf.reformat(
                                width=target_w,
                                height=target_h_even,
                                format=enc_pix_fmt,
                                dst_colorspace=Colorspace.ITU709,
                                dst_color_range=ColorRange.MPEG,
                                interpolation=Interpolation.FAST_BILINEAR,
                            )
                    finally:
                        free_bufs.put(vf)  # converted into a new frame: capture buffer is free again

                    now_mono = time.monotonic()
                    if stream_t0 is None:
                        stream_t0 = t_cap
                    yuv.pts = frame_idx

                    # Force IDR keyframe at start and every ~1.0 s in real time (even if capture FPS < target_fps)
                    need_idr = (frame_idx == 0) or (now_mono - last_idr_at >= 1.0)
                    if need_idr:
                        yuv.pict_type = av.video.frame.PictureType.I
                        last_idr_at = now_mono
                    else:
                        yuv.pict_type = av.video.frame.PictureType.NONE
                    frame_idx += 1

                    pts_us = max(0, int((t_cap - stream_t0) * 1_000_000))
                    if frame_idx == 1 and pts_us == 0:
                        pts_us = int(1_000_000 / target_fps)

                    for pkt in codec_ctx.encode(yuv):
                        payload = bytes(pkt)
                        if not payload:
                            continue
                        is_key = bool(pkt.is_keyframe) or (frame_idx == 1)
                        if extradata_prefix and is_key:
                            if b"\x00\x00\x00\x01\x67" not in payload[:64] and b"\x00\x00\x01\x67" not in payload[:64]:
                                payload = extradata_prefix + payload
                        consecutive_enc_errors = 0
                        fps_win_frames += 1
                        if now_mono - fps_win_start >= 1.0:
                            span = now_mono - fps_win_start
                            meas_fps = round(fps_win_frames / max(0.001, span), 1)
                            lat_ms = round((time.perf_counter() - t_enc_start) * 1000.0, 1)
                            with _telemetry_lock:
                                _screen_telemetry["actual_fps"] = meas_fps
                                _screen_telemetry["latency_ms"] = lat_ms
                            fps_win_start = now_mono
                            fps_win_frames = 0
                        if is_framed:
                            header = struct.pack(">4sIBQ", b"PC01", len(payload), 1 if is_key else 0, pts_us)
                            yield header + payload
                        else:
                            yield payload
                except GeneratorExit:
                    break
                except Exception as e:
                    consecutive_enc_errors += 1
                    if consecutive_enc_errors <= 2:
                        log_error("h264_encode_loop", e)
                    if consecutive_enc_errors >= 5:
                        # Recover from GPU driver/TDR crash by falling back to libx264 once, else terminate cleanly
                        if opened_enc != "libx264":
                            _close_codec_ctx(codec_ctx)
                            opened_enc = "libx264"
                            sw_name, sw_prof, sw_opts = pick_best_encoder("software", bitrate)
                            codec_ctx = av.CodecContext.create(sw_name, "w")
                            enc_pix_fmt = _configure_h264_context(
                                codec_ctx, target_w, target_h_even, bitrate, target_fps, sw_opts, sw_prof
                            )
                            consecutive_enc_errors = 0
                            last_idr_at = 0.0
                        else:
                            break

        finally:
            stop_capture.set()
            if cap_thread is not None and cap_thread.is_alive():
                cap_thread.join(timeout=1.5)
            if has_winmm:
                try:
                    ctypes.windll.winmm.timeEndPeriod(1)
                except Exception:
                    pass
            _close_codec_ctx(codec_ctx)

    resp = Response(_revocable(_guarded(generate_h264_stream(), guard), current_session_id()), mimetype="video/x-h264")
    resp.call_on_close(guard.release)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    resp.headers["Connection"] = "close"
    resp.headers["X-Video-Width"] = str(target_w)
    resp.headers["X-Video-Height"] = str(target_h_even)
    resp.headers["X-Video-Fps"] = str(target_fps)
    return resp


@streaming_bp.route("/screen/volume", methods=["GET", "POST"])
def screen_volume():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    if request.method == "POST":
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            data = {}
        with _stream_vol_lock:
            previous = dict(_stream_vol_cfg)
            if "percent" in data and data["percent"] is not None and not isinstance(data["percent"], bool):
                try:
                    v = float(data["percent"])
                    if not (math.isnan(v) or math.isinf(v)):
                        _stream_vol_cfg["percent"] = max(0, min(STREAM_VOL_MAX, int(round(v))))
                except (ValueError, TypeError, OverflowError):
                    pass
            if "muted" in data:
                raw_m = data["muted"]
                if isinstance(raw_m, bool):
                    _stream_vol_cfg["muted"] = raw_m
                elif isinstance(raw_m, (int, float)) and raw_m in (0, 1):
                    _stream_vol_cfg["muted"] = bool(raw_m)
                elif isinstance(raw_m, str):
                    low_m = raw_m.strip().lower()
                    if low_m in ("true", "1", "yes", "on"):
                        _stream_vol_cfg["muted"] = True
                    elif low_m in ("false", "0", "no", "off"):
                        _stream_vol_cfg["muted"] = False
            vol = dict(_stream_vol_cfg)
        if not update_config_section("stream_volume", vol):
            with _stream_vol_lock:
                _stream_vol_cfg.update(previous)
            return jsonify({"message": "Could not save stream volume"}), 500
        return jsonify({"percent": vol["percent"], "muted": vol["muted"], "message": f"Громкость трансляции: {vol['percent']}%"})
    with _stream_vol_lock:
        vol = dict(_stream_vol_cfg)
    return jsonify({"percent": vol["percent"], "muted": vol["muted"]})


@streaming_bp.route("/screen/stream")
def screen_stream():
    if not check_token(allow_stream_query=True):
        return jsonify({"message": "Неверный пароль"}), 401
    if platform.system() != "Windows":
        return jsonify({"message": "Демонстрация экрана доступна только на Windows"}), 400

    if request.method == "HEAD" or is_safe_test_mode():
        return jsonify({"status": "safe_mode", "stream": "screen_simulated"})

    log_action("screen_stream")
    guard = _stream_guard("mjpeg", session_fallback=True, sndbuf=131072)

    if _ensure_rust_streamer():
        with _screen_cfg_lock:
            mon_idx = int(_screen_cfg.get("monitor", 1))
            target_h = int(_screen_cfg.get("height", 1080))
            fps = int(_screen_cfg.get("fps", 60))

        rust_url = f"{_rust_streamer_url()}/screen/mjpeg?monitor={mon_idx}&height={target_h}&fps={fps}"

        def proxy_rust_mjpeg():
            try:
                req = urllib.request.Request(rust_url)
                with urllib.request.urlopen(req, timeout=5) as resp:
                    guard.set_on_kick(resp.close)
                    while not guard.stop.is_set():
                        chunk = resp.read(16384)
                        if not chunk:
                            break
                        yield chunk
            except Exception as e:
                log_error("rust_mjpeg_proxy", e)

        resp = Response(
            _revocable(_streams.guarded(proxy_rust_mjpeg(), guard), current_session_id()),
            mimetype="multipart/x-mixed-replace; boundary=frame",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Connection": "close",
            },
        )
        resp.call_on_close(guard.release)
        return resp

    def generate_mjpeg():
        import fractions
        import av
        import mss
        import numpy as np

        _attach_input_desktop()
        enc = None
        enc_w = 0
        enc_h = 0
        pts = 0

        last_yield = time.monotonic()
        try:
            with mss.MSS() as sct:
                while not guard.stop.is_set():
                    t0 = time.perf_counter()
                    # QA A-3: frames keep failing → nothing is written and a gone client is never noticed
                    if time.monotonic() - last_yield > STREAM_NO_FRAME_TIMEOUT:
                        break
                    with _screen_cfg_lock:
                        mon_idx = int(_screen_cfg.get("monitor", 1))
                        target_h = int(_screen_cfg.get("height", 1080))
                        fps = int(_screen_cfg.get("fps", 60))

                    mons = sct.monitors
                    if mon_idx < 0 or mon_idx >= len(mons):
                        mon_idx = 1 if len(mons) > 1 else 0
                    mon = mons[mon_idx]
                    if target_h <= 0:
                        target_h = mon["height"]
                    try:
                        raw = sct.grab(mon)
                        arr = np.frombuffer(raw.raw, dtype=np.uint8).reshape((raw.height, raw.width, 4))
                        target_w, target_h_even = _compute_stream_dimensions(raw.width, raw.height, target_h)

                        if enc is None or enc_w != target_w or enc_h != target_h_even:
                            _close_codec_ctx(enc)
                            enc = av.CodecContext.create("mjpeg", "w")
                            enc.width = target_w
                            enc.height = target_h_even
                            enc.pix_fmt = "yuvj420p"
                            enc.time_base = fractions.Fraction(1, 60)
                            enc.qmin = 4
                            enc.qmax = 7
                            enc.open()
                            enc_w = target_w
                            enc_h = target_h_even

                        frame_bgra = av.VideoFrame.from_ndarray(arr, format="bgra")
                        if raw.width == target_w and raw.height == target_h_even:
                            vf = frame_bgra.reformat(format="yuvj420p")
                        else:
                            vf = frame_bgra.reformat(
                                width=target_w,
                                height=target_h_even,
                                format="yuvj420p",
                                interpolation="FAST_BILINEAR",
                            )
                        vf.pts = pts
                        pts += 1
                        packets = enc.encode(vf)
                        if packets:
                            jpg_bytes = b"".join(bytes(p) for p in packets)
                            last_yield = time.monotonic()
                            yield (
                                b"--frame\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                b"Content-Length: " + str(len(jpg_bytes)).encode("ascii") + b"\r\n\r\n"
                                + jpg_bytes + b"\r\n"
                            )
                    except GeneratorExit:
                        break
                    except Exception:
                        time.sleep(0.05)

                    interval = 1.0 / max(10, min(60, fps))
                    elapsed = time.perf_counter() - t0
                    if elapsed < interval:
                        guard.stop.wait(interval - elapsed)
        finally:
            _close_codec_ctx(enc)

    resp = Response(
        _revocable(_streams.guarded(generate_mjpeg(), guard), current_session_id()),
        mimetype="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Connection": "close",
        },
    )
    resp.call_on_close(guard.release)
    return resp


@streaming_bp.route("/webrtc/offer", methods=["POST"])
def webrtc_offer():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    if platform.system() != "Windows":
        return jsonify({"message": "WebRTC аудио доступно только на Windows"}), 400

    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    sdp = data.get("sdp", "")
    type_ = data.get("type", "offer")
    raw_source = data.get("source")
    if not raw_source:
        return jsonify({"message": "Не указан источник трансляции (source)"}), 400
    source = str(raw_source).lower()
    if source not in ("loopback", "mic", "screen"):
        return jsonify({"message": f"Неизвестный источник трансляции: {source}"}), 400
    if not sdp or not isinstance(sdp, str):
        return jsonify({"message": "Пустой SDP offer"}), 400
    if source == "screen" and "m=video" not in sdp:
        return jsonify({"message": "Некорректный SDP offer: отсутствует m=video"}), 400
    if source in ("loopback", "mic") and "m=audio" not in sdp:
        return jsonify({"message": "Некорректный SDP offer: отсутствует m=audio"}), 400

    try:
        loop = _get_webrtc_loop()
        sid = current_session_id()
        fut = asyncio.run_coroutine_threadsafe(_handle_webrtc_offer(sdp, type_, source, session_id=sid), loop)
        ans = fut.result(timeout=10)
        log_action("listen_mic" if source == "mic" else ("screen_webrtc" if source == "screen" else "listen_pc_webrtc"))
        return jsonify(ans)
    except (ValueError, AssertionError) as e:
        # Разборщик SDP aiortc проверяет строки через assert: искажённый offer давал 500 и трассировку
        return jsonify({"message": f"Некорректный SDP offer: {e or 'parse error'}"}), 400
    except Exception as e:
        if type(e).__name__ == "InvalidStateError":
            # Телефон прислал /webrtc/close одновременно с новым offer (переподключение) и
            # закрыл ещё не согласованное соединение. Это не сбой сервера: клиент повторит запрос.
            return jsonify({"message": "Соединение закрыто во время подключения, повторите", "retry": True}), 409
        log_error("webrtc_offer", e)
        return jsonify({"message": f"Ошибка запуска WebRTC ({source}): {e}"}), 500


@streaming_bp.route("/webrtc/close", methods=["POST"])
def webrtc_close():
    if not check_token():
        return jsonify({"message": "Неверный пароль"}), 401
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        data = {}
    source = data.get("source")
    try:
        loop = _get_webrtc_loop()
        asyncio.run_coroutine_threadsafe(_close_all_webrtc(source), loop).result(timeout=5)
        return jsonify({"message": "ok"})
    except Exception as e:
        log_error("webrtc_close", e)
        return jsonify({"message": f"Ошибка: {e}"}), 500
