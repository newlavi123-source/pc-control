"""Regression tests for the review findings fixed after 2.4.4 (audit_report R-1 ... R-17)."""

import unittest
from unittest import mock

import server
from core import auth
from core.config import cors_pattern_too_broad, get_auth_token

LAN = {"REMOTE_ADDR": "192.168.1.50"}


class CorsTests(unittest.TestCase):
    """R-2 / R-17"""

    @classmethod
    def setUpClass(cls):
        cls.client = server.app.test_client()

    def acao(self, origin):
        r = self.client.get("/status", headers={"Origin": origin}, environ_base=LAN)
        return r.headers.get("Access-Control-Allow-Origin")

    def test_legacy_webview_origins_refused(self):
        from core.config import DEFAULT_CORS_ORIGINS
        self.assertNotIn("http://pccontrol.local", DEFAULT_CORS_ORIGINS)
        with mock.patch.object(server, "get_cors_allowed_origins", return_value=list(DEFAULT_CORS_ORIGINS)):
            for origin in ("null", "file://", "capacitor://localhost", "http://pccontrol.local"):
                with self.subTest(origin=origin):
                    self.assertIsNone(self.acao(origin))

    def test_same_origin_still_allowed(self):
        self.assertEqual(self.acao("http://localhost"), "http://localhost")

    def test_broad_patterns(self):
        for p in ("*", "http://*", "*://*", "https://*:*", "*.*", " * "):
            self.assertTrue(cors_pattern_too_broad(p), p)
        for p in ("192.168.*", "http://192.168.1.*:5000", "*.example.com", "https://app.local"):
            self.assertFalse(cors_pattern_too_broad(p), p)

    def test_star_pattern_ignored_at_check_time(self):
        with mock.patch.object(server, "get_cors_allowed_origins", return_value=["*"]):
            self.assertIsNone(self.acao("https://evil.example"))


class PrivateNetworkInfoTests(unittest.TestCase):
    """R-1: MAC / IPs / hostname / relay script no longer free for private or loopback addresses
    (over adb reverse every app on the phone is 127.0.0.1)."""

    @classmethod
    def setUpClass(cls):
        cls.client = server.app.test_client()
        cls.tok = get_auth_token()

    def setUp(self):
        auth.clear_lockout()

    def test_requires_auth_from_lan_and_usb_loopback(self):
        # USB: loopback but NOT test mode
        for env, patch_test in ((LAN, False), ({"REMOTE_ADDR": "127.0.0.1"}, True)):
            with mock.patch.object(server, "_local_test_mode", return_value=False):
                for path in ("/api/lan_info", "/api/network/diagnose", "/download/wol_relay.py"):
                    with self.subTest(path=path, ip=env["REMOTE_ADDR"]):
                        self.assertEqual(self.client.get(path, environ_base=env).status_code, 401)
                r = self.client.get("/status", environ_base=env)
                self.assertNotIn("hostname", r.get_json())

    def test_works_with_token(self):
        with mock.patch.object(server, "_local_test_mode", return_value=False):
            h = {"X-Auth-Token": self.tok}
            self.assertEqual(self.client.get("/api/lan_info", headers=h, environ_base=LAN).status_code, 200)
            self.assertEqual(self.client.get("/download/wol_relay.py", headers=h, environ_base=LAN).status_code, 200)
            self.assertIn("hostname", self.client.get("/status", headers=h, environ_base=LAN).get_json())

    def test_status_without_token_is_not_a_failed_login(self):
        with mock.patch.object(auth, "register_failure") as reg:
            self.client.get("/status", headers={"X-Auth-Token": "wrong"}, environ_base=LAN)
            reg.assert_not_called()


class DoubleCountTests(unittest.TestCase):
    """R-8: a POST with X-Request-Id and a wrong password counted twice."""

    def test_wrong_password_counted_once(self):
        client = server.app.test_client()
        auth.clear_lockout()
        with mock.patch.object(auth, "register_failure") as reg:
            client.post("/api/safe_mode", json={}, headers={"X-Auth-Token": "wrong", "X-Request-Id": "r-8-test"},
                        environ_base=LAN)
            self.assertEqual(reg.call_count, 1)

    def test_input_stream_excluded_from_idempotency(self):
        src = open(server.__file__, encoding="utf-8").read()
        self.assertIn('"/api/input/"', src)


class MicRateTests(unittest.TestCase):
    """R-9"""

    def test_non_numeric_rate_is_400(self):
        client = server.app.test_client()
        h = {"X-Auth-Token": get_auth_token()}
        for rate in ("abc", None, [1], 12345):
            with self.subTest(rate=rate):
                r = client.post("/api/mic/status", json={"enable": True, "rate": rate}, headers=h, environ_base=LAN)
                self.assertEqual(r.status_code, 400)


class PresetCancelTests(unittest.TestCase):
    """R-11: cancel kills only processes the preset started (pid + create_time) and their children."""

    def _ctx(self):
        from modules import presets
        ctx = presets.PresetRunContext.__new__(presets.PresetRunContext)
        import threading
        ctx.cancel_lock = threading.Lock()
        ctx.cancel_handled = False
        ctx.status = "running"
        ctx.preset_id = "t"
        ctx.name = "t"
        ctx.launched_pids = set()
        return ctx

    def test_kill_own_and_skip_reused_pid(self):
        import subprocess, sys, psutil
        from modules import presets
        own = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            ctx = self._ctx()
            presets._remember_launched(ctx, own.pid)
            ctx.launched_pids.add((other.pid, psutil.Process(other.pid).create_time() - 100))  # "reused" PID
            presets._handle_preset_cancellation(ctx)
            own.wait(5)
            self.assertIsNotNone(own.poll())
            self.assertIsNone(other.poll(), "a process with the same PID but another start time must survive")
            self.assertEqual(ctx.status, "cancelled")
        finally:
            for p in (own, other):
                if p.poll() is None:
                    p.kill()


class LockoutStrikesTests(unittest.TestCase):
    """R-17: _lockout_strikes is bounded."""

    def test_strikes_pruned(self):
        auth.clear_lockout()
        with mock.patch.object(auth, "_save_persisted_lockouts"), mock.patch.object(auth, "log_action"):
            for i in range(1100):
                auth._lockout_strikes[f"203.0.113.{i}"] = 1
            auth.register_failure("198.51.100.7")
            self.assertLess(len(auth._lockout_strikes), 1000)
        auth.clear_lockout()


if __name__ == "__main__":
    unittest.main()
