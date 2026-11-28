"""Per-client registry of long streaming responses (QA R-4).

When the phone changes its route (USB cable pulled -> Wi-Fi, Wi-Fi -> Tailscale) it opens a new
/screen/h264_stream or /audio while the old response is still blocked writing to a dead socket.
Before, the old one kept running ~1.5 min: two captures, two encoders (NVENC sessions!), DIB and
timeBeginPeriod. Now:

  * a new stream with the same key stops the previous one: its stop flag is set (checked between
    chunks) and its socket is shut down (the next write fails);
  * every stream socket gets a write timeout (STREAM_WRITE_TIMEOUT), so a client that vanished
    without a FIN is detected within ~10 s even without a new stream.

Key: the X-Stream-Client header (new apps: a per-process id + role) + the stream kind. Without the
header the H.264 stream falls back to the device session (one screen view per app); audio does not,
because older apps play PC sound and the screen-view sound as two parallel /audio streams of the same
session (they would stop each other). Without a key nothing is registered (old behaviour + timeout).
"""

from __future__ import annotations

import re
import socket
import threading

STREAM_WRITE_TIMEOUT = 10.0  # s: a write that makes no progress this long ends the stream
_CLIENT_RE = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")

_lock = threading.Lock()
_active: dict[str, "StreamHandle"] = {}
_by_session: dict[str, set["StreamHandle"]] = {}


class StreamHandle:
    __slots__ = ("key", "stop", "sock", "_released", "_hlock", "session_id", "_on_kick")

    def __init__(self, key: str | None, sock=None, session_id: str | None = None, on_kick=None):
        self.key = key
        self.stop = threading.Event()
        self.sock = sock
        self._released = False
        self._hlock = threading.Lock()
        self.session_id = session_id
        self._on_kick = on_kick

    def set_on_kick(self, callback) -> None:
        with self._hlock:
            if self._released:
                return
            already_stopped = self.stop.is_set()
            self._on_kick = None if already_stopped else callback
        if already_stopped and callback is not None:
            try:
                callback()
            except Exception:
                pass

    def kick(self) -> None:
        """Stops this stream from another thread (a newer stream of the same client)."""
        self.stop.set()
        cb = None
        with self._hlock:
            s = None if self._released else self.sock
            cb = None if self._released else self._on_kick
            self._on_kick = None
            if s is not None:
                # shutdown() only, never close(): the socket belongs to the HTTP server, and cheroot stops
                # the WHOLE server when it later finds the handle closed (WinError 10038, checked live).
                # Held inside _hlock so release() cannot return a keep-alive socket concurrently.
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def release(self) -> None:
        with self._hlock:
            if self._released:
                return
            self._released = True
            self.sock = None
            self._on_kick = None
        if self.key is None and self.session_id is None:
            return
        with _lock:
            if self.key is not None and _active.get(self.key) is self:
                del _active[self.key]
            if self.session_id:
                s = _by_session.get(self.session_id)
                if s is not None:
                    s.discard(self)
                    if not s:
                        _by_session.pop(self.session_id, None)


def request_socket(environ):
    """The client socket of the current request (cheroot: pcc.socket, Werkzeug: werkzeug.socket)."""
    return environ.get("pcc.socket") or environ.get("werkzeug.socket")


def set_write_timeout(sock, seconds: float = STREAM_WRITE_TIMEOUT, *,
                      nodelay: bool = True, sndbuf: int | None = None) -> None:
    if sock is None:
        return
    try:
        sock.settimeout(seconds)
    except OSError:
        pass
    if nodelay:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
    if sndbuf is not None and sndbuf > 0:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, int(sndbuf))
        except OSError:
            pass


def stream_key(kind: str, client_header: str | None, session_id: str | None,
               session_fallback: bool) -> str | None:
    client = (client_header or "").strip()
    if client and _CLIENT_RE.match(client):
        return f"client:{client}:{kind}"
    if session_fallback and session_id:
        return f"sid:{session_id}:{kind}"
    return None


def claim(key: str | None, sock=None, *, session_id: str | None = None, on_kick=None) -> StreamHandle:
    """Registers a new stream; the previous stream with the same key is stopped."""
    handle = StreamHandle(key, sock, session_id=session_id, on_kick=on_kick)
    old = None
    if key is not None or session_id:
        with _lock:
            if key is not None:
                old = _active.get(key)
                _active[key] = handle
            if session_id:
                _by_session.setdefault(session_id, set()).add(handle)
    if old is not None:
        old.kick()
    return handle


def kick_session(session_ids) -> None:
    """Stops all active streams belonging to one revoked session id or an iterable of ids."""
    if not session_ids:
        return
    ids = [session_ids] if isinstance(session_ids, str) else list(session_ids)
    handles = []
    with _lock:
        for sid in ids:
            if sid:
                handles.extend(_by_session.get(sid, ()))
    for h in handles:
        h.kick()


def guarded(iterable, handle: StreamHandle):
    """Wraps a streaming body: ends it once a newer stream of the same client took over."""
    it = None
    try:
        # Check BEFORE starting the generator so an already-kicked stream does not open encoders/DIB.
        if handle.stop.is_set():
            return
        it = iter(iterable)
        for chunk in it:
            if handle.stop.is_set():
                break
            yield chunk
    finally:
        handle.release()
        close = getattr(it, "close", None) if it is not None else getattr(iterable, "close", None)
        if close is not None:
            close()


def active_keys() -> list[str]:
    with _lock:
        return sorted(_active)


def _reset_for_tests() -> None:
    with _lock:
        _active.clear()
        _by_session.clear()


try:
    from core import sessions as _sessions_mod
    _sessions_mod.on_revoked(kick_session)
except Exception:
    pass
