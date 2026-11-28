"""
tests/test_qa_regressions.py
Регрессии проверки QA:
1. COMError «A device attached to the system is not functioning» в /volume давал 500 и полную
   трассировку в журнал на каждый запрос — теперь 503 с понятным сообщением, журнал — раз в 5 мин.
2. В тестовом режиме (POST /api/safe_mode) /api/pair/ticket выдавал билет без пароля, а билет
   меняется на настоящий пароль; /download/apk отдавал APK (с паролем) любому адресу сети.
3. Сбой psutil в /processes/kill в тестовом режиме вёл к настоящему taskkill /F.
"""

import os
import unittest
from unittest import mock

from core.config import get_auth_token


class _FakeCOMError(Exception):
    def __init__(self, hresult):
        super().__init__(hresult, "A device attached to the system is not functioning.", (None, None, None, 0, None))
        self.hresult = hresult


class QaRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server
        cls.client = server.app.test_client()
        cls.token = get_auth_token()

    def setUp(self):
        env = mock.patch.dict(os.environ, {"PC_CONTROL_TEST_MODE": "1"})
        env.start()
        self.addCleanup(env.stop)

    def test_volume_device_failure_is_503_and_log_throttled(self):
        from modules import volume
        err = _FakeCOMError(-2147024865)
        volume._last_device_log.clear()
        with mock.patch.object(volume, "is_safe_test_mode", return_value=False), \
                mock.patch.object(volume, "_with_volume_retry", side_effect=err), \
                mock.patch.object(volume, "log_error") as log:
            for _ in range(3):
                r = self.client.post("/volume", json={"percent": 40}, headers={"X-Auth-Token": self.token})
                self.assertEqual(r.status_code, 503)
                self.assertTrue(r.get_json()["device_unavailable"])
            volume._vol_cache["ts"] = 0.0
            r = self.client.get("/volume", headers={"X-Auth-Token": self.token})
            self.assertEqual(r.status_code, 503)
        self.assertEqual(log.call_count, 2)  # один раз set_volume и один раз get_volume
        self.assertTrue(volume.is_audio_device_unavailable(_FakeCOMError(0x88890004)))
        self.assertFalse(volume.is_audio_device_unavailable(ValueError("x")))

    def test_volume_other_errors_still_500(self):
        from modules import volume
        with mock.patch.object(volume, "is_safe_test_mode", return_value=False), \
                mock.patch.object(volume, "_with_volume_retry", side_effect=RuntimeError("boom")), \
                mock.patch.object(volume, "log_error"):
            r = self.client.post("/volume", json={"percent": 40}, headers={"X-Auth-Token": self.token})
        self.assertEqual(r.status_code, 500)

    def test_pair_ticket_needs_password_even_in_test_mode(self):
        for ip in ("127.0.0.1", "192.168.0.50"):
            r = self.client.get("/api/pair/ticket", environ_base={"REMOTE_ADDR": ip})
            self.assertEqual(r.status_code, 401, ip)
        r = self.client.get("/api/pair/ticket", headers={"X-Auth-Token": self.token})
        self.assertEqual(r.status_code, 200)

    def test_test_mode_does_not_open_apk_to_network(self):
        r = self.client.get("/download/apk", environ_base={"REMOTE_ADDR": "192.168.0.50"})
        self.assertEqual(r.status_code, 401)
        r = self.client.get("/download/apk", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertIn(r.status_code, (200, 404))
        r.close()

    def test_csp_has_only_valid_frame_ancestors(self):
        csp = self.client.get("/status").headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors", csp)
        for src in csp.split("frame-ancestors", 1)[1].strip(" ;").split():
            # В CSP «*» допустим только как порт или левая метка домена — не «192.168.*»
            self.assertNotRegex(src, r"\d\.\*", src)

    def test_malformed_sdp_is_400(self):
        from concurrent.futures import Future
        from modules import streaming
        fut = Future()
        fut.set_exception(AssertionError())

        def fake_submit(coro, loop):
            coro.close()
            return fut
        with mock.patch.object(streaming.asyncio, "run_coroutine_threadsafe", side_effect=fake_submit), \
                mock.patch.object(streaming, "_get_webrtc_loop"), mock.patch.object(streaming, "log_error") as log:
            r = self.client.post("/webrtc/offer", json={"sdp": "m=audio garbage", "type": "offer", "source": "mic"},
                                 headers={"X-Auth-Token": self.token})
        self.assertEqual(r.status_code, 400)
        log.assert_not_called()

    def test_cors_list_keeps_only_strings(self):
        from core import config
        before = config.get_cors_allowed_origins()
        self.addCleanup(config.update_cors_origins, before)
        r = self.client.post("/api/cors", json={"origins": [1, None, {"a": 1}, " http://x.local "]},
                             headers={"X-Auth-Token": self.token})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["origins"], ["http://x.local"])

    def test_kill_fallback_is_simulated_in_test_mode(self):
        from modules import system
        with mock.patch.object(system.psutil, "Process", side_effect=RuntimeError("psutil broke")), \
                mock.patch.object(system.subprocess, "run") as run:
            r = self.client.post("/processes/kill", json={"pid": 4242}, headers={"X-Auth-Token": self.token})
        self.assertEqual(r.status_code, 200)
        self.assertIn("SAFE_MODE", r.get_json()["message"])
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
