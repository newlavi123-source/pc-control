"""QA П-12: a process on the streamer port counts as ours only when it is this installation's
tools/streamer.exe; a foreign process there makes the server start its own streamer on a free port."""

import http.server
import json
import os
import socket
import threading
import unittest
from unittest import mock

import modules.streaming as st


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Foreign(http.server.BaseHTTPRequestHandler):
    service = "something_else"

    def do_GET(self):
        body = json.dumps({"status": "online", "service": self.service}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class StreamerOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.saved = (st._RUST_STREAMER_PROC, st._RUST_STREAMER_PORT, st._RUST_STREAMER_ADOPTED_PID,
                      st.RUST_STREAMER_DEFAULT_PORT)
        st._RUST_STREAMER_PROC = None
        st._RUST_STREAMER_ADOPTED_PID = None
        self.port = _free_port()
        st.RUST_STREAMER_DEFAULT_PORT = self.port  # never the user's live 5051
        st._RUST_STREAMER_PORT = self.port
        self.httpd = None

    def tearDown(self):
        proc = st._RUST_STREAMER_PROC
        if proc is not None and proc is not self.saved[0]:
            try:
                proc.kill()
                proc.wait(5)
            except Exception:
                pass
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        (st._RUST_STREAMER_PROC, st._RUST_STREAMER_PORT, st._RUST_STREAMER_ADOPTED_PID,
         st.RUST_STREAMER_DEFAULT_PORT) = self.saved

    def _start_foreign(self, service="something_else"):
        handler = type("H", (_Foreign,), {"service": service})
        self.httpd = http.server.HTTPServer(("127.0.0.1", self.port), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def test_health_needs_the_streamer_service_name(self):
        self._start_foreign("something_else")
        self.assertFalse(st._streamer_health(self.port, 1.0))

    def test_foreign_process_with_the_right_answer_is_still_not_ours(self):
        # answers like streamer.exe, but the listening PID is this python process, not streamer.exe
        self._start_foreign(st._RUST_STREAMER_SERVICE)
        self.assertTrue(st._streamer_health(self.port, 1.0))
        pid = st._port_listener_pid(self.port)
        self.assertEqual(pid, os.getpid())
        self.assertFalse(st._is_our_streamer_pid(pid))

    def test_foreign_port_gets_another_port(self):
        self._start_foreign(st._RUST_STREAMER_SERVICE)
        with mock.patch.object(st.subprocess, "Popen") as popen, \
                mock.patch.object(st, "_streamer_health", side_effect=lambda p, t: p != self.port):
            popen.return_value.poll.return_value = None
            popen.return_value.pid = 999999
            self.assertTrue(st._ensure_rust_streamer())
        args = popen.call_args[0][0]
        used = int(args[args.index("--port") + 1])
        self.assertNotEqual(used, self.port)
        self.assertEqual(st._RUST_STREAMER_PORT, used)
        self.assertEqual(st._rust_streamer_url(), f"http://127.0.0.1:{used}")
        st._RUST_STREAMER_PROC = None  # mock: nothing to kill

    def test_our_streamer_left_by_a_previous_server_is_reused(self):
        self._start_foreign(st._RUST_STREAMER_SERVICE)
        with mock.patch.object(st, "_is_our_streamer_pid", return_value=True), \
                mock.patch.object(st.subprocess, "Popen") as popen:
            self.assertTrue(st._ensure_rust_streamer())
        popen.assert_not_called()
        self.assertEqual(st._RUST_STREAMER_PORT, self.port)
        self.assertEqual(st._RUST_STREAMER_ADOPTED_PID, os.getpid())

    @unittest.skipUnless(st._streamer_exe().exists(), "tools/streamer.exe missing")
    def test_real_streamer_on_free_port_when_default_is_foreign(self):
        self._start_foreign(st._RUST_STREAMER_SERVICE)
        self.assertTrue(st._ensure_rust_streamer())
        self.assertNotEqual(st._RUST_STREAMER_PORT, self.port)
        pid = st._port_listener_pid(st._RUST_STREAMER_PORT)
        self.assertEqual(pid, st._RUST_STREAMER_PROC.pid)
        self.assertTrue(st._is_our_streamer_pid(pid))
        # the next call reuses it without a new process
        proc = st._RUST_STREAMER_PROC
        self.assertTrue(st._ensure_rust_streamer())
        self.assertIs(st._RUST_STREAMER_PROC, proc)


if __name__ == "__main__":
    unittest.main()
