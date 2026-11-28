"""QA R-10: the web client never writes the password / token into document.cookie; the login cookies
are set by the server only, HttpOnly + SameSite=Strict."""

import re
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


class WebCookieTests(unittest.TestCase):
    def test_no_document_cookie_in_web_scripts(self):
        hits = []
        for f in sorted((BASE / "web").rglob("*")):
            if f.suffix not in (".js", ".html") or not f.is_file():
                continue
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if re.search(r"document\.cookie\s*=", line):
                    hits.append(f"{f.relative_to(BASE)}:{n}")
        self.assertEqual(hits, [])

    def test_stream_urls_carry_the_token_query(self):
        src = (BASE / "web" / "js" / "stream.js").read_text(encoding="utf-8")
        for path in ("/audio?t=", "/audio?mic=1", "/screen/stream?t="):
            for m in re.finditer(re.escape(path) + r"[^\n]*", src):
                self.assertIn("token=", m.group(0), path)

    def test_server_login_cookies_httponly_strict(self):
        import server
        from core.config import get_auth_token
        from core.auth import create_pairing_ticket
        c = server.app.test_client()
        r = c.post("/api/auth/login", json={"password": get_auth_token(), "device_name": "cookie test"})
        self.assertEqual(r.status_code, 200)
        r2 = c.post("/api/pair/exchange", json={"ticket": create_pairing_ticket()})
        self.assertEqual(r2.status_code, 200)
        cookies = r.headers.getlist("Set-Cookie") + r2.headers.getlist("Set-Cookie")
        self.assertTrue(cookies)
        for ck in cookies:
            self.assertIn("HttpOnly", ck)
            self.assertIn("SameSite=Strict", ck)
        for tok in (r.get_json().get("session"), r2.get_json().get("session")):
            c.post("/api/auth/logout", headers={"X-Auth-Token": tok})  # revokes the test sessions


if __name__ == "__main__":
    unittest.main()
