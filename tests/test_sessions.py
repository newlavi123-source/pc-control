"""
Per-device session tokens (plan 5.2, core/sessions.py) — backward compatibility is the point:

* the password keeps working everywhere (old APKs send it as X-Auth-Token / ?token=);
* /api/auth/login returns the password in "token" (old clients) AND a new "session";
* /api/pair/exchange returns a SESSION token in "token" (the QR no longer hands out the password),
  which old clients store and send back -> must be accepted by every protected endpoint;
* revoked / expired / unknown session tokens are refused and count as failed attempts;
* legacy_password_auth=false switches the password off as an access token (login still works);
* revocation closes open streams; only hashes are stored.
"""

import json
import time
import unittest
from unittest import mock

import server
from core import auth, sessions
from core.config import get_auth_token

LAN = {"REMOTE_ADDR": "192.168.1.50"}


class SessionTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = server.app.test_client()
        cls.pwd = get_auth_token()

    def setUp(self):
        auth.clear_lockout()
        sessions.revoke(all_sessions=True)

    def tearDown(self):
        auth.clear_lockout()

    # ---- helpers
    def login(self, **extra):
        r = self.client.post("/api/auth/login", json={"password": self.pwd, **extra}, environ_base=LAN)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return r.get_json()

    def verify(self, token, **kw):
        return self.client.get("/api/auth/verify", headers={"X-Auth-Token": token}, environ_base=LAN, **kw).status_code

    def pair(self):
        r = self.client.post("/api/pair/ticket", headers={"X-Auth-Token": self.pwd}, environ_base=LAN)
        ticket = r.get_json()["ticket"]
        r = self.client.post("/api/pair/exchange", json={"ticket": ticket, "device_name": "Pixel 8"}, environ_base=LAN)
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    # ---- compatibility
    def test_password_still_works_everywhere(self):
        self.assertEqual(self.verify(self.pwd), 200)
        r = self.client.get("/history?limit=1", headers={"X-Auth-Token": self.pwd}, environ_base=LAN)
        self.assertEqual(r.status_code, 200)

    def test_login_returns_password_and_session(self):
        data = self.login(device_name="Galaxy S24")
        self.assertEqual(data["token"], self.pwd)  # old clients store this
        self.assertTrue(data["session"].startswith("pcs1_"))
        self.assertEqual(data["expires_in"], sessions.IDLE_EXPIRY_DAYS * 86400)
        self.assertEqual(self.verify(data["session"]), 200)
        names = [s["name"] for s in sessions.list_sessions()]
        self.assertIn("Galaxy S24", names)

    def test_login_cookie_carries_session_not_password(self):
        r = self.client.post("/api/auth/login", json={"password": self.pwd}, environ_base=LAN)
        cookie = r.headers.get("Set-Cookie", "")
        self.assertIn("pc_token=pcs1_", cookie)
        self.assertNotIn(self.pwd, cookie)
        self.assertIn("HttpOnly", cookie)

    def test_pair_exchange_gives_session_not_password(self):
        data = self.pair()
        self.assertNotEqual(data["token"], self.pwd)
        self.assertTrue(data["token"].startswith("pcs1_"))
        self.assertEqual(data["token"], data["session"])
        # an old APK stores "token" and sends it as X-Auth-Token and ?token= (streams)
        self.assertEqual(self.verify(data["token"]), 200)
        r = self.client.get("/history?limit=1", headers={"X-Auth-Token": data["token"]}, environ_base=LAN)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(auth_check_query(data["token"]))
        self.assertEqual(sessions.list_sessions()[0]["kind"], "pairing")

    def test_route_key_unchanged_by_session_login(self):
        from core import route_auth
        before = route_auth.route_key()
        tok = self.login()["session"]
        r = self.client.get("/api/route/key", headers={"X-Auth-Token": tok}, environ_base=LAN)
        if r.status_code == 404:
            self.skipTest("no /api/route/key")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(route_auth.route_key(), before)
        self.assertIn(before, r.get_data(as_text=True))

    # ---- refusal
    def test_wrong_and_unknown_tokens_refused(self):
        self.assertEqual(self.verify("pcs1_" + "x" * 43), 401)
        self.assertEqual(self.verify("wrong-password"), 401)

    def test_unknown_session_counts_as_failed_attempt(self):
        with mock.patch.object(auth, "register_failure") as reg:
            self.verify("pcs1_doesnotexist")
            reg.assert_called_once_with("192.168.1.50")

    def test_revoke_one(self):
        a = self.login(device_name="A")["session"]
        b = self.login(device_name="B")["session"]
        sid_a = [s for s in sessions.list_sessions() if s["name"] == "A"][0]["id"]
        r = self.client.post("/api/auth/sessions/revoke", json={"id": sid_a}, headers={"X-Auth-Token": b}, environ_base=LAN)
        self.assertEqual(r.get_json()["revoked"], 1)
        self.assertEqual(self.verify(a), 401)
        self.assertEqual(self.verify(b), 200)
        self.assertEqual(self.verify(self.pwd), 200)  # the password is not a session

    def test_revoke_all_and_list(self):
        tok = self.login(device_name="Phone")["session"]
        r = self.client.get("/api/auth/sessions", headers={"X-Auth-Token": tok}, environ_base=LAN)
        data = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(data["current"])
        self.assertEqual(data["sessions"][0]["name"], "Phone")
        self.assertNotIn("hash", data["sessions"][0])
        self.assertNotIn("pcs1_", json.dumps(data))
        self.client.post("/api/auth/sessions/revoke", json={"all": True}, headers={"X-Auth-Token": self.pwd}, environ_base=LAN)
        self.assertEqual(self.verify(tok), 401)
        self.assertEqual(sessions.list_sessions(), [])

    def test_sessions_api_requires_auth(self):
        self.assertEqual(self.client.get("/api/auth/sessions", environ_base=LAN).status_code, 401)
        r = self.client.post("/api/auth/sessions/revoke", json={"all": True}, environ_base=LAN)
        self.assertEqual(r.status_code, 401)

    def test_logout_revokes_current_session(self):
        tok = self.login()["session"]
        self.client.post("/api/auth/logout", headers={"X-Auth-Token": tok}, environ_base=LAN)
        self.assertEqual(self.verify(tok), 401)

    def test_idle_expiry(self):
        tok = self.login()["session"]
        future = time.time() + sessions.IDLE_EXPIRY + 10
        with mock.patch("core.sessions.time.time", return_value=future):
            self.assertIsNone(sessions.lookup(tok))
        self.assertIsNotNone(sessions.lookup(tok))

    def test_rotate_can_revoke_sessions(self):
        tok = self.login()["session"]
        new_pwd = "NewPassw0rd-123"
        try:
            r = self.client.post("/api/auth/rotate", json={"new_token": new_pwd, "revoke_sessions": True},
                                 headers={"X-Auth-Token": self.pwd}, environ_base=LAN)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(self.verify(tok), 401)
        finally:
            r = self.client.post("/api/auth/rotate", json={"new_token": self.pwd}, headers={"X-Auth-Token": new_pwd},
                                 environ_base=LAN)
            self.assertEqual(r.status_code, 200)

    def test_legacy_password_can_be_switched_off(self):
        tok = self.login()["session"]
        with mock.patch.object(auth, "legacy_password_allowed", return_value=False):
            self.assertEqual(self.verify(self.pwd), 401)
            self.assertEqual(self.verify(tok), 200)
            # logging in with the password still works and yields a session
            data = self.login()
            self.assertEqual(self.verify(data["session"]), 200)

    # ---- storage
    def test_only_hashes_on_disk(self):
        tok = self.login()["session"]
        raw = sessions.sessions_file().read_text(encoding="utf-8")
        self.assertNotIn(tok, raw)
        self.assertNotIn(self.pwd, raw)
        self.assertIn(sessions._hash(tok), raw)

    def test_external_revocation_is_seen(self):
        """The control panel revokes in its own process: the server notices via the file."""
        tok = self.login(device_name="Ext")["session"]
        data = json.loads(sessions.sessions_file().read_text(encoding="utf-8"))
        for s in data["sessions"]:
            s["revoked"] = True
        time.sleep(0.02)
        sessions.sessions_file().write_text(json.dumps(data), encoding="utf-8")
        sessions._reset_for_tests()
        self.assertEqual(self.verify(tok), 401)

    # ---- streams
    def test_revocable_stops_stream(self):
        tok, rec = sessions.create("S", "", "password")
        closed = []

        def gen():
            try:
                for i in range(1000):
                    yield b"x"
                    time.sleep(0.001)
            finally:
                closed.append(True)
        out = []
        for i, chunk in enumerate(sessions.revocable(gen(), rec["id"], check_every=0)):
            out.append(chunk)
            if i == 5:
                sessions.revoke(rec["id"])
        self.assertLess(len(out), 20)
        self.assertEqual(closed, [True])

    def test_revocation_listener_closes_input_socket(self):
        from modules import input_controller as ic
        sock = mock.Mock()
        ic._register_stream_socket("k", "sid-123", sock)
        try:
            ic._close_revoked_streams({"sid-123"})
            sock.shutdown.assert_called_once()
        finally:
            ic._unregister_stream_socket("k")

    def test_device_name_is_sanitised(self):
        tok, rec = sessions.create("x" * 500 + "\x00\n", "", "password")
        self.assertLessEqual(len(rec["name"]), sessions.NAME_MAX)
        self.assertNotIn("\x00", rec["name"])


def auth_check_query(token):
    """?token= on a stream endpoint (allow_stream_query) accepts the session token."""
    with server.app.test_request_context(f"/audio?token={token}", environ_base=LAN):
        return auth.check_token(allow_stream_query=True)


if __name__ == "__main__":
    unittest.main()
