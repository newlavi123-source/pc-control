"""QA П-11: control panel (port 5055) replies in the panel's language, not always Russian."""

import ast
import unittest
from pathlib import Path
from unittest import mock

from core.server_i18n import translate, translate_reply

BASE = Path(__file__).resolve().parent.parent
CYR = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")
KEYS = {"message", "error_title", "details", "title", "error"}


def _text(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "X1" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):  # "a" + str(x)
        left = _text(node.left)
        return None if left is None else left + "X1"
    return None


def panel_messages():
    found = set()
    for f in (BASE / "scripts" / "control_panel.py", BASE / "scripts" / "full_update.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and k.value in KEYS:
                        t = _text(v)
                        if t and set(t) & CYR and "/" not in t[:40]:
                            found.add(t)
            elif isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 4:
                for v in node.value.elts[2:]:
                    t = _text(v)
                    if t and set(t) & CYR:
                        found.add(t)
    return found


class PanelI18nTests(unittest.TestCase):
    def test_every_panel_message_has_a_translation(self):
        missing = sorted(t for t in panel_messages() if translate(t, "en") == t and translate(t, "uk") == t)
        self.assertEqual(missing, [], "add these to core/server_i18n.py TEMPLATES")

    def test_port_note_and_empty_parts(self):
        self.assertEqual(translate("Сервер успешно запущен на порту 5001.", "en"), "The server started on port 5001.")
        note = (" Порт 5000 был занят другой программой, поэтому выбран свободный порт 5001. Если телефон уже был "
                "подключён — подключите его заново по QR-коду. Правило брандмауэра Windows разрешает только старый "
                "порт: нажмите «Применить правило» в шаге «Брандмауэр Windows», иначе телефон не подключится по Wi-Fi.")
        out = translate("Сервер успешно запущен на порту 5001." + note, "en")
        self.assertTrue(out.startswith("The server started on port 5001. Port 5000 was used by another program"), out)
        self.assertNotRegex(out, "[А-Яа-я]")
        self.assertEqual(translate("Порт 5000 уже занят", "uk"), "Порт 5000 уже зайнятий")

    def test_error_title_is_translated(self):
        d = translate_reply({"error_title": "Сбой при запуске сервера", "message": "Сервер успешно остановлен."}, "en")
        self.assertEqual(d, {"error_title": "The server failed to start", "message": "The server stopped."})

    def test_send_json_uses_the_panel_language(self):
        from scripts import control_panel as cp
        sent = {}

        class H(cp.ControlPanelHandler):
            def __init__(self):
                self.headers = {}
                self.wfile = mock.Mock(write=lambda b: sent.setdefault("body", b))

            def send_response(self, *a):
                pass

            def send_header(self, *a):
                pass

            def end_headers(self):
                pass

        for lang, want in (("en", "Another operation is still running."), ("uk", "Інша операція ще виконується."),
                           ("ru", "Другая операция ещё выполняется.")):
            sent.clear()
            with mock.patch.object(cp, "load_config_data", return_value={"language": lang}):
                H().send_json({"ok": False, "message": "Другая операция ещё выполняется."})
            self.assertIn(want, sent["body"].decode("utf-8"), lang)


if __name__ == "__main__":
    unittest.main()
