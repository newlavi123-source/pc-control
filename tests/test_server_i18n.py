"""QA T-1: server messages in the client's language (core/server_i18n.py + server.after_request)."""

import ast
import unittest
from pathlib import Path

from core.server_i18n import translate

BASE = Path(__file__).resolve().parent.parent
MSG_KEYS = {"message", "error", "title", "details", "hint"}
CYR = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯІЇЄҐ")


def _sample(node: ast.JoinedStr) -> str:
    out = []
    for v in node.values:
        if isinstance(v, ast.Constant):
            out.append(str(v.value))
        else:
            out.append("X1")
    return "".join(out)


def user_facing_messages():
    """(file, text) of Cyrillic literals / f-strings used as message fields of JSON replies."""
    found = []
    for f in sorted((BASE / "modules").glob("*.py")) + [BASE / "server.py"]:
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for d in ast.walk(tree):
            if not isinstance(d, ast.Dict):
                continue
            for k, v in zip(d.keys, d.values):
                if not (isinstance(k, ast.Constant) and k.value in MSG_KEYS):
                    continue
                if isinstance(v, ast.Constant) and isinstance(v.value, str) and set(v.value) & CYR:
                    found.append((f.name, v.value))
                elif isinstance(v, ast.JoinedStr):
                    s = _sample(v)
                    if set(s) & CYR:
                        found.append((f.name, s))
    return found


class TranslateTests(unittest.TestCase):
    def test_exact_and_placeholders(self):
        self.assertEqual(translate("Неверный пароль", "en"), "Wrong password")
        self.assertEqual(translate("Громкость: 40%", "uk"), "Гучність: 40%")
        self.assertEqual(translate("Процесс chrome.exe (PID 12) успешно завершён", "en"), "Process chrome.exe (PID 12) ended")
        self.assertEqual(translate("Spotify.exe: выключен", "en"), "Spotify.exe: off")
        self.assertEqual(translate("Обычный порядок воспроизведения (в плеере)", "en"), "Normal playback order (in the player)")
        self.assertEqual(translate("Настройка Windows Hello уже включена.", "en"), "Windows Hello is already enabled.")

    def test_ru_and_unknown_unchanged(self):
        self.assertEqual(translate("Неверный пароль", "ru"), "Неверный пароль")
        self.assertEqual(translate("Совсем новый текст", "en"), "Совсем новый текст")

    def test_every_user_facing_message_has_a_translation(self):
        missing = sorted({t for _f, t in user_facing_messages() if translate(t, "en") == t})
        self.assertEqual(missing, [], "add these to core/server_i18n.py TEMPLATES")


class ReplyTranslationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.client = server.app.test_client()
        from core.config import get_auth_token
        cls.tok = get_auth_token()

    def test_message_follows_accept_language(self):
        for lang, want in (("en", "Command 'lock' simulated"), ("uk", "Команду 'lock' зімітовано"), ("ru", "Команда 'lock' успешно сымитирована")):
            r = self.client.post("/action", json={"action": "lock"},
                                 headers={"X-Auth-Token": self.tok, "Accept-Language": lang})
            self.assertIn(want, r.get_json()["message"], lang)


if __name__ == "__main__":
    unittest.main()
