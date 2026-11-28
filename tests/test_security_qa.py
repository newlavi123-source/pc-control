"""QA package 3: growing lockout (A-8), safe mode only from this PC (A-9), logout clears cookies (A-10)."""

import unittest

from core import auth


class LockoutGrowthTests(unittest.TestCase):
    def setUp(self):
        auth.clear_lockout()
        self.ip = "192.168.77.5"

    def tearDown(self):
        auth.clear_lockout()

    def lock_once(self):
        for _ in range(auth.LOCKOUT_LAN_MAX):
            auth.register_failure(self.ip)
        return auth.get_lockout_remaining(self.ip)

    def test_each_lockout_doubles_until_reset(self):
        first = self.lock_once()
        self.assertGreater(first, auth.LOCKOUT_LAN_DURATION - 3)
        auth._locked_until.pop(self.ip)  # lockout expired
        second = self.lock_once()
        self.assertGreater(second, 2 * auth.LOCKOUT_LAN_DURATION - 3)
        auth.clear_lockout(self.ip)  # correct password
        self.assertLessEqual(self.lock_once(), auth.LOCKOUT_LAN_DURATION)

    def test_cap(self):
        auth._lockout_strikes[self.ip] = 30
        self.assertLessEqual(self.lock_once(), auth.LOCKOUT_MAX_DURATION)


class ServerRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.client = server.app.test_client()
        from core.config import get_auth_token
        cls.tok = get_auth_token()

    def test_safe_mode_switch_only_from_loopback(self):
        r = self.client.post("/api/safe_mode", json={"enabled": False}, headers={"X-Auth-Token": self.tok},
                             environ_base={"REMOTE_ADDR": "192.168.77.6"})
        self.assertEqual(r.status_code, 403)

    def test_logout_deletes_cookies(self):
        r = self.client.post("/api/auth/logout")
        cookies = " ".join(r.headers.getlist("Set-Cookie"))
        self.assertIn("pc_token=;", cookies)
        self.assertIn("token=;", cookies)

    def test_rotate_rejects_short_password(self):
        r = self.client.post("/api/auth/rotate", json={"new_token": "short"}, headers={"X-Auth-Token": self.tok},
                             environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
