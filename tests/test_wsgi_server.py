"""
Production WSGI server (core/wsgi_server.py, QA A-13).

1. Limits from config.json are clamped; PC_CONTROL_HTTP_SERVER=werkzeug forces the fallback.
2. The SAME chunked-body tests as for Werkzeug run through cheroot: /api/input/stream applies frames
   while the body is still arriving, /api/mic/stream survives > MAX_CONTENT_LENGTH (waitress would
   buffer the whole body and fail both).
3. Streaming responses (MJPEG / H.264 / audio) reach the client chunk by chunk, not at the end.
4. Idle / slow connections do not create a thread each (slowloris): the worker pool stays fixed.
5. The isolated test server (tests/conftest.py) really runs on cheroot when it is installed.
"""

import os
import socket
import threading
import time
import unittest
import urllib.request
from unittest import mock

from flask import Flask, Response

from core import wsgi_server

try:
    import cheroot.wsgi  # noqa: F401
    HAVE_CHEROOT = True
except Exception:
    HAVE_CHEROOT = False

import test_input_stream as _tis
import test_mic_stream as _tms
from modules import input_controller


def _start(app, cfg=None):
    server = wsgi_server.make_cheroot_server(app, "127.0.0.1", 0, cfg)
    server.prepare()
    port = server.bind_addr[1]
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    return server, port


class LimitsTests(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(wsgi_server.server_limits({}), wsgi_server.DEFAULTS)
        self.assertEqual(wsgi_server.server_limits(None), wsgi_server.DEFAULTS)

    def test_clamped_and_garbage(self):
        lim = wsgi_server.server_limits({"http_threads": 100000, "http_queue": -5, "http_timeout": "abc",
                                         "http_keepalive_limit": True})
        self.assertEqual(lim["http_threads"], 100)
        self.assertEqual(lim["http_queue"], 16)
        self.assertEqual(lim["http_timeout"], wsgi_server.DEFAULTS["http_timeout"])
        self.assertEqual(lim["http_keepalive_limit"], 4)  # True -> 1 -> clamped

    def test_forced_fallback(self):
        with mock.patch.dict(os.environ, {"PC_CONTROL_HTTP_SERVER": "werkzeug"}):
            self.assertEqual(wsgi_server.choose_backend(), "werkzeug")

    def test_config_flag(self):
        with mock.patch.dict(os.environ, {"PC_CONTROL_HTTP_SERVER": ""}), \
                mock.patch.object(wsgi_server, "cheroot_available", return_value=True):
            self.assertEqual(wsgi_server.choose_backend({"http_server": "werkzeug"}), "werkzeug")
            self.assertEqual(wsgi_server.choose_backend({"http_server": "cheroot"}), "cheroot")
            self.assertEqual(wsgi_server.choose_backend({}), "cheroot")

    def test_timeout_above_input_idle(self):
        from modules.input_controller import INPUT_STREAM_IDLE_TIMEOUT
        self.assertGreater(wsgi_server.server_limits({"http_timeout": 1})["http_timeout"], INPUT_STREAM_IDLE_TIMEOUT)
        self.assertGreater(wsgi_server.DEFAULTS["http_timeout"], INPUT_STREAM_IDLE_TIMEOUT)


class LimiterTests(unittest.TestCase):
    def _env(self, ip="192.168.1.5", path="/api/x", method="GET", **kw):
        e = {"REMOTE_ADDR": ip, "PATH_INFO": path, "REQUEST_METHOD": method}
        e.update(kw)
        return e

    def test_per_ip_and_total_limits_and_release(self):
        def app(environ, start_response):
            start_response("200 OK", [])
            return [b"ok"]
        lim = wsgi_server.ConcurrencyLimiter(app, per_ip=2, total=3)
        statuses = []
        sr = lambda s, h: statuses.append(s)
        a = lim(self._env(), sr)
        b = lim(self._env(), sr)
        c = lim(self._env(), sr)  # third from the same IP
        self.assertTrue(statuses[2].startswith("503"))
        d = lim(self._env(ip="10.0.0.2"), sr)
        e = lim(self._env(ip="10.0.0.3"), sr)  # total 3 reached
        self.assertTrue(statuses[4].startswith("503"))
        # loopback /status always passes (watchdog, QA R-7)
        lim(self._env(ip="127.0.0.1", path="/status"), sr)
        self.assertTrue(statuses[5].startswith("200"))
        for it in (a, b, d):
            list(it)
            it.close()
        self.assertEqual(lim.snapshot(), {"active": 0, "by_ip": {}})
        for it in (c, e):
            list(it)

    def test_release_when_app_raises(self):
        def app(environ, start_response):
            raise RuntimeError("boom")
        lim = wsgi_server.ConcurrencyLimiter(app, per_ip=1, total=1)
        with self.assertRaises(RuntimeError):
            lim(self._env(), lambda s, h: None)
        self.assertEqual(lim.snapshot()["active"], 0)

    def test_chunked_sets_input_terminated(self):
        seen = {}
        def app(environ, start_response):
            seen.update(environ)
            start_response("200 OK", [])
            return []
        lim = wsgi_server.ConcurrencyLimiter(app, 4, 4)
        lim(self._env(method="POST", HTTP_TRANSFER_ENCODING="chunked"), lambda s, h: None).close()
        self.assertTrue(seen.get("wsgi.input_terminated"))

    def test_fallback_when_missing(self):
        with mock.patch.object(wsgi_server, "cheroot_available", return_value=False), \
                mock.patch.dict(os.environ, {"PC_CONTROL_HTTP_SERVER": ""}):
            self.assertEqual(wsgi_server.choose_backend(), "werkzeug")
            app = mock.Mock()
            self.assertEqual(wsgi_server.serve(app, "127.0.0.1", 5299), "werkzeug")
            app.run.assert_called_once_with(host="127.0.0.1", port=5299, threaded=True)

    @unittest.skipUnless(HAVE_CHEROOT, "cheroot is not installed")
    def test_busy_port_raises_oserror(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            port = s.getsockname()[1]
            with self.assertRaises(OSError):
                wsgi_server.serve(Flask("busy"), "127.0.0.1", port)


@unittest.skipUnless(HAVE_CHEROOT, "cheroot is not installed")
class CherootInputStreamHttpTests(_tis.InputStreamHttpTests):
    """All chunked input-stream HTTP tests, through cheroot instead of Werkzeug."""

    @classmethod
    def setUpClass(cls):
        cls.backend = _tis.RecordingBackend()
        input_controller.set_input_backend_factory(lambda: cls.backend)
        app = Flask("test_input_stream_cheroot")
        app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
        app.register_blueprint(input_controller.input_bp)
        cls.server, cls.port = _start(app)
        cls.token = _tis.get_auth_token()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        input_controller.set_input_backend_factory(None)


@unittest.skipUnless(HAVE_CHEROOT, "cheroot is not installed")
class CherootMicStreamTests(_tms.MicStreamTests):
    """All phone-microphone chunked upload tests, through cheroot."""

    @classmethod
    def setUpClass(cls):
        cls.app = Flask("test_mic_stream_cheroot")
        cls.app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024
        cls.app.register_blueprint(_tms.ic.input_bp)
        cls.token = _tms.get_auth_token()
        cls.server, cls.port = _start(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()


@unittest.skipUnless(HAVE_CHEROOT, "cheroot is not installed")
class CherootStreamingAndLimitsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = Flask("test_cheroot_stream")
        cls.release = threading.Event()

        @app.route("/mjpeg")
        def mjpeg():
            def gen():
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\nFIRST\r\n"
                cls.release.wait(5)  # the second part only after the client saw the first one
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\nSECOND\r\n"
            return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")

        @app.route("/ping")
        def ping():
            return "pong"

        cls.server, cls.port = _start(app, {"http_threads": 8, "http_timeout": 5})

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def test_stream_chunks_are_not_buffered(self):
        self.release.clear()
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            s.sendall(b"GET /mjpeg HTTP/1.1\r\nHost: x\r\n\r\n")
            data = b""
            deadline = time.monotonic() + 3
            while b"FIRST" not in data and time.monotonic() < deadline:
                data += s.recv(4096)
            self.assertIn(b"FIRST", data, "first part must arrive before the generator ends")
            self.assertNotIn(b"SECOND", data)
            self.assertIn(b"Transfer-Encoding: chunked", data)
            self.release.set()
            while b"SECOND" not in data and time.monotonic() < deadline + 3:
                data += s.recv(4096)
            self.assertIn(b"SECOND", data)
        finally:
            self.release.set()
            s.close()

    def test_server_header_hides_version(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/ping", timeout=5) as r:
            self.assertEqual(r.read(), b"pong")
            self.assertEqual(r.headers.get("Server"), "PC-Control")

    def test_idle_connections_do_not_spawn_threads(self):
        before = threading.active_count()
        socks = []
        try:
            for _ in range(60):  # slowloris: connect, send nothing
                socks.append(socket.create_connection(("127.0.0.1", self.port), timeout=5))
            time.sleep(0.5)
            grown = threading.active_count() - before
            self.assertLess(grown, 5, f"{grown} new threads for 60 idle connections")
            # The server still answers while they hang around.
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/ping", timeout=5) as r:
                self.assertEqual(r.read(), b"pong")
        finally:
            for s in socks:
                s.close()

    def test_waiting_connections_are_capped(self):
        time.sleep(0.3)  # sockets of earlier tests leave the selector
        socks = []
        with mock.patch.object(wsgi_server, "MAX_WAITING_CONNECTIONS", 5):
            try:
                for _ in range(12):
                    socks.append(socket.create_connection(("127.0.0.1", self.port), timeout=3))
                time.sleep(0.5)
                closed = 0
                for s in socks:
                    s.settimeout(0.5)
                    try:
                        if s.recv(1) == b"":
                            closed += 1
                    except (socket.timeout, TimeoutError):
                        pass
                    except OSError:
                        closed += 1
                self.assertGreaterEqual(closed, 5, "connections over the cap must be refused")
            finally:
                for s in socks:
                    s.close()


@unittest.skipUnless(HAVE_CHEROOT, "cheroot is not installed")
class LiveTestServerBackendTests(unittest.TestCase):
    def test_isolated_server_runs_on_cheroot(self):
        base = os.environ.get("PC_CONTROL_TEST_BASE_URL")
        if not base:
            self.skipTest("no isolated test server")
        with urllib.request.urlopen(base + "/status", timeout=5) as r:
            self.assertEqual(r.headers.get("Server"), "PC-Control")


if __name__ == "__main__":
    unittest.main()
