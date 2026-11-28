"""QA R-4: a new stream of the same client stops the previous one; stream sockets get a write timeout."""

import socket
import threading
import time
import unittest

from core import stream_registry as sr


class StreamRegistryTests(unittest.TestCase):
    def setUp(self):
        sr._reset_for_tests()

    def test_keys(self):
        self.assertEqual(sr.stream_key("h264", "abc123:video", "sid1", True), "client:abc123:video:h264")
        self.assertEqual(sr.stream_key("h264", None, "sid1", True), "sid:sid1:h264")
        self.assertIsNone(sr.stream_key("audio:pc", None, "sid1", False))  # old apps: two parallel /audio
        self.assertIsNone(sr.stream_key("h264", None, None, True))  # password login, no header
        self.assertIsNone(sr.stream_key("h264", "bad header value!", None, True))
        self.assertIsNone(sr.stream_key("h264", "x" * 200, None, True))

    def test_new_stream_stops_the_old_one(self):
        first = sr.claim("k")
        out = []

        def body():
            i = 0
            while True:
                i += 1
                yield i
        g = sr.guarded(body(), first)
        out.append(next(g))
        second = sr.claim("k")
        self.assertTrue(first.stop.is_set())
        self.assertEqual(list(g), [])  # the old body ends at its next chunk
        self.assertEqual(sr.active_keys(), ["k"])  # only the new one is registered
        second.release()
        self.assertEqual(sr.active_keys(), [])

    def test_old_release_does_not_drop_the_new_entry(self):
        first = sr.claim("k")
        second = sr.claim("k")
        first.release()
        self.assertEqual(sr.active_keys(), ["k"])
        second.release()
        self.assertEqual(sr.active_keys(), [])

    def test_other_keys_untouched(self):
        a = sr.claim("client:x:h264")
        b = sr.claim("client:x:audio:pc")
        c = sr.claim("client:y:h264")
        self.assertFalse(a.stop.is_set() or b.stop.is_set() or c.stop.is_set())

    def test_kick_shuts_down_but_never_closes_the_socket(self):
        """close() from another thread made cheroot stop the whole server (WinError 10038)."""
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        cli = socket.create_connection(srv.getsockname())
        conn, _ = srv.accept()
        try:
            sr.claim("k2", conn)
            sr.claim("k2")
            self.assertNotEqual(conn.fileno(), -1)  # still open for its owner (the HTTP server)
            with self.assertRaises(OSError):
                conn.sendall(b"x" * 10)  # but the old stream's next write fails at once
            conn.shutdown(socket.SHUT_RDWR)  # the server's own close sequence still works
        finally:
            for s_ in (cli, conn, srv):
                s_.close()

    def test_write_timeout_ends_a_dead_client(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        cli = socket.create_connection(srv.getsockname())
        conn, _ = srv.accept()
        try:
            sr.set_write_timeout(conn, 0.5)
            t0 = time.monotonic()
            with self.assertRaises(OSError):
                while True:
                    conn.sendall(b"x" * 65536)
            self.assertLess(time.monotonic() - t0, 10)
        finally:
            for s in (cli, conn, srv):
                s.close()


class StreamingRouteTests(unittest.TestCase):
    def test_routes_use_the_guard(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "modules" / "streaming.py").read_text(encoding="utf-8")
        self.assertIn('_stream_guard("h264", session_fallback=True)', src)
        self.assertIn('session_fallback=False)', src)
        self.assertEqual(src.count("_guarded("), 4)  # h264 + 3 audio paths
        self.assertGreaterEqual(src.count("call_on_close(guard.release)"), 4)

    def test_guard_registers_by_header(self):
        import server
        from modules import streaming
        sr._reset_for_tests()
        with server.app.test_request_context("/screen/h264_stream", headers={"X-Stream-Client": "abc:video"}):
            h1 = streaming._stream_guard("h264", session_fallback=True)
        with server.app.test_request_context("/screen/h264_stream", headers={"X-Stream-Client": "abc:video"}):
            h2 = streaming._stream_guard("h264", session_fallback=True)
        self.assertTrue(h1.stop.is_set())
        self.assertFalse(h2.stop.is_set())
        h2.release()


if __name__ == "__main__":
    unittest.main()
