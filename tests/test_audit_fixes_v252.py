"""
Regression tests for the v2.5.2 full codebase audit fixes:
- Streaming pipeline (PyAV 17 NVENC close helper, monitor=0 width cap <= 1920)
- Cheroot WSGI gateway closing responses on broken sockets (no ConcurrencyLimiter leak)
- server._safe_get_json() preserving binary upload streams
- core/config lock-free cache & CORS wildcard validation
- core/sessions transient PermissionError preservation
- core/auth is_private_ip edge cases & IPv4-mapped IPv6
- core/system_state CLI parser (single 'status' subcommand)
- core/server_i18n placeholder collision & nested translation
- modules/presets step validation & finished_at eviction
- core/apk_info not caching transient PermissionError
- core/launcher/status BackgroundStatus single-flight deduplication
- core/launcher/apk apk_fingerprint covering relay and app version
"""

import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core import apk_info, auth, config, server_i18n, sessions, system_state, wsgi_server
from core.launcher.apk import apk_fingerprint
from core.launcher.status import BackgroundStatus
from modules import presets, streaming


class StreamingFixesTests(unittest.TestCase):
    def test_compute_stream_dimensions_caps_ultrawide_all_monitors(self):
        # 2x 1920x1080 side-by-side (monitor=0 -> 3840x1080) must cap width to 1920 for mobile MediaCodec
        w, h = streaming._compute_stream_dimensions(3840, 1080, 1080)
        self.assertLessEqual(w, 1920)
        self.assertEqual((w, h), (1920, 540))
        self.assertEqual(w % 2, 0)
        self.assertEqual(h % 2, 0)

    def test_compute_stream_dimensions_preserves_standard_16_9(self):
        self.assertEqual(streaming._compute_stream_dimensions(1920, 1080, 1080), (1920, 1080))
        self.assertEqual(streaming._compute_stream_dimensions(1920, 1080, 720), (1280, 720))
        self.assertEqual(streaming._compute_stream_dimensions(1920, 1080, 0), (1920, 1080))

    def test_close_codec_ctx_handles_pyav_17_without_close_method(self):
        class _FakeCtx:
            pass
        # Must not raise when PyAV 17 CodecContext has no .close()
        streaming._close_codec_ctx(_FakeCtx())

        closed = []
        class _CloseableCtx:
            def close(self):
                closed.append(True)
        streaming._close_codec_ctx(_CloseableCtx())
        self.assertEqual(closed, [True])

    def test_get_detected_encoders_returns_valid_list(self):
        encs = streaming.get_detected_encoders()
        self.assertIsInstance(encs, list)
        self.assertTrue(len(encs) >= 1)
        ids = [e["id"] for e in encs]
        self.assertIn("libx264", ids)


class WsgiGatewayLeakFixTests(unittest.TestCase):
    def test_gateway_closes_response_when_ensure_headers_sent_raises_wsaeshutdown(self):
        closed_events = []

        def inner_app(environ, start_response):
            start_response("200 OK", [("Content-Type", "application/octet-stream")])
            class _Resp:
                def __iter__(self):
                    yield b"chunk"
                def close(self):
                    closed_events.append("closed")
            return _Resp()

        limiter = wsgi_server.ConcurrencyLimiter(inner_app, per_ip=1, total=1)
        server_obj = wsgi_server.make_cheroot_server(limiter, "127.0.0.1", 0)
        gw_cls = server_obj.gateway

        class _FakeReq:
            def __init__(self):
                self.server = server_obj
                self.conn = mock.MagicMock()
                self.conn.rfile = io.BytesIO(b"")
                self.conn.socket = mock.MagicMock()
                self.scheme = b"http"
                self.inheaders = {}
                self.method = b"GET"
                self.path = b"/test"
                self.qs = b""
                self.request_protocol = b"HTTP/1.1"
                self.server_protocol = b"HTTP/1.1"
                self.ready = True
                self.sent_headers = False
                self.chunked_write = False
                self.outheaders = []
                self.status = b"200 OK"
                self.rfile = io.BytesIO(b"")

            def ensure_headers_sent(self):
                err = OSError("socket shutdown")
                err.winerror = 10058
                raise err

            def write(self, chunk):
                err = OSError("socket shutdown")
                err.winerror = 10058
                raise err

        class _TestGw(gw_cls):
            def get_environ(self):
                return {"REQUEST_METHOD": "GET", "PATH_INFO": "/test", "REMOTE_ADDR": "192.168.0.50"}

        gw = _TestGw(_FakeReq())
        try:
            gw.respond()
        except OSError:
            pass

        self.assertEqual(closed_events, ["closed"])
        # The single concurrency slot MUST be released!
        snap = limiter.snapshot()
        self.assertEqual(snap["active"], 0, f"ConcurrencyLimiter leaked a slot: {snap}")
        self.assertEqual(snap["by_ip"], {})


class ServerAndCoreFixesTests(unittest.TestCase):
    def test_safe_get_json_does_not_consume_binary_stream(self):
        import server
        payload = b"\x01\x02\x03\x04\x05\x06\x07\x08"
        with server.app.test_request_context(
            "/api/mic/stream",
            method="POST",
            data=payload,
            content_type="application/octet-stream",
        ):
            parsed = server.request.get_json(silent=True)
            self.assertIsNone(parsed)
            # Stream must remain intact for the route handler
            self.assertEqual(server.request.stream.read(), payload)

    def test_config_fast_cache_returns_isolated_copy(self):
        c1 = config.load_app_config()
        c1["__test_mutation__"] = "poison"
        c2 = config.load_app_config()
        self.assertNotIn("__test_mutation__", c2)

    def test_cors_pattern_too_broad_blocks_glob_metachars(self):
        self.assertTrue(config.cors_pattern_too_broad("http://192.168.0.?"))
        self.assertTrue(config.cors_pattern_too_broad("http://[0-9].example.com"))
        self.assertFalse(config.cors_pattern_too_broad("http://192.168.0.5:5000"))

    def test_sessions_preserves_file_on_transient_permission_error(self):
        tmp = Path(tempfile.mkdtemp(prefix="pcc_sess_perm_"))
        try:
            sf = tmp / "sessions.json"
            sf.write_text(json.dumps({"schema": 1, "sessions": [{"id": "s1"}]}), encoding="utf-8")
            with mock.patch.object(sessions, "LOGS_DIR", tmp), \
                    mock.patch.object(Path, "read_text", side_effect=PermissionError("AV lock")):
                self.assertIsNone(sessions._read_disk(strict=True))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_auth_is_private_ip_edge_cases(self):
        self.assertFalse(auth.is_private_ip(""))
        self.assertFalse(auth.is_private_ip("unknown"))
        self.assertTrue(auth.is_private_ip("::ffff:192.168.0.5"))
        self.assertFalse(auth.is_private_ip("::ffff:8.8.8.8"))

    def test_system_state_cli_status_does_not_crash_with_duplicate_subparser(self):
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = system_state.main(["status"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertIn("journal", parsed)

    def test_server_i18n_no_placeholder_collision_and_nested_reply(self):
        # First placeholder value contains literal '{}' — must not swallow the second placeholder!
        out = server_i18n.translate("Не удалось безопасно проверить/завершить процесс PID {}: bad", "en")
        self.assertIn("{}", out)
        self.assertIn("bad", out)
        reply = {
            "message": "Не удалось заблокировать экран",
            "nested": {"details": "Не удалось заблокировать экран"},
            "items": [{"message": "Не удалось заблокировать экран"}],
        }
        server_i18n.translate_reply(reply, "en")
        self.assertEqual(reply["message"], "Failed to lock the screen")
        self.assertEqual(reply["nested"]["details"], "Failed to lock the screen")
        self.assertEqual(reply["items"][0]["message"], "Failed to lock the screen")

    def test_presets_validation_rejects_dangerous_targets(self):
        self.assertIsNotNone(presets._validate_preset_step({"type": "app", "target": r"\\evil\share\payload.exe"}))
        self.assertIsNotNone(presets._validate_preset_step({"type": "app", "target": r"C:\Temp\evil.ps1"}))
        self.assertIsNotNone(presets._validate_preset_step({"type": "app", "target": r"C:\Temp\evil.bat"}))
        self.assertIsNotNone(presets._validate_preset_step({"type": "url", "target": "javascript:alert(1)"}))
        self.assertIsNone(presets._validate_preset_step({"type": "url", "target": "https://example.com"}))
        self.assertIsNone(presets._validate_preset_step({"type": "app", "target": r"C:\Windows\notepad.exe"}))
        self.assertIsNone(presets._validate_preset_step({"type": "delay", "seconds": 2}))

    def test_apk_info_does_not_cache_transient_permission_error(self):
        from tests.test_apk_info import make_apk
        tmp = Path(tempfile.mkdtemp(prefix="pcc_apk_perm_"))
        try:
            apk = tmp / "PC_Control.apk"
            make_apk(apk, version_code=21, version_name="2.5.2")
            apk_info._cache.clear()
            with mock.patch.object(apk_info, "read_apk_manifest", side_effect=PermissionError("locked")):
                res1 = apk_info.get_apk_info(apk)
            self.assertFalse(res1["available"])
            # Next call once file is unlocked MUST NOT hit a poisoned cache entry
            res2 = apk_info.get_apk_info(apk)
            self.assertTrue(res2["available"])
            self.assertEqual(res2["version_code"], 21)
        finally:
            apk_info._cache.clear()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_background_status_single_flight_deduplication(self):
        bg = BackgroundStatus()
        calls = 0
        calls_lock = threading.Lock()
        started = threading.Event()

        def slow_provider():
            nonlocal calls
            with calls_lock:
                calls += 1
            started.set()
            time.sleep(0.15)
            return {"ok": True, "calls": calls}

        bg.register("slow", slow_provider, 30.0)
        # Mark background thread as running without letting _loop race before our threads
        bg._thread = mock.MagicMock()
        bg._thread.is_alive.return_value = True

        results = []
        def worker():
            results.append(bg.get("slow"))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(len(results), 4)
        self.assertEqual(calls, 1, f"Expected single-flight 1 call, got {calls}")

    def test_apk_fingerprint_tracks_relay_and_version(self):
        fp1 = apk_fingerprint({"lan_ip": "192.168.0.10", "port": 5000, "wol_relay_ip": "100.64.0.2", "relay_port": 5050})
        fp2 = apk_fingerprint({"lan_ip": "192.168.0.10", "port": 5000, "wol_relay_ip": "100.64.0.9", "relay_port": 5050})
        self.assertNotEqual(fp1, fp2)
        self.assertIn("app_version", fp1)
        self.assertIn("2.5.2", fp1["app_version"])


if __name__ == "__main__":
    unittest.main()
