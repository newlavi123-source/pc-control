"""QA L2-1: uninstall.bat calls manage_server.py with exactly one valid action (a message glued to the
command line used to make argparse exit with code 2, so the profiles were never cleaned)."""

import re
import shlex
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


class UninstallBatTests(unittest.TestCase):
    def test_manage_server_calls_have_one_valid_action(self):
        src = (BASE / "scripts" / "manage_server.py").read_text(encoding="utf-8")
        m = re.search(r'choices=\(([^)]*)\)', src)
        choices = set(re.findall(r'"([a-z-]+)"', m.group(1)))
        lines = [ln.strip() for ln in (BASE / "uninstall.bat").read_text(encoding="utf-8").splitlines()
                 if "manage_server.py" in ln and not ln.strip().lower().startswith("rem")]
        self.assertTrue(lines)
        for ln in lines:
            args = shlex.split(ln.split("manage_server.py", 1)[1], posix=False)
            args = [a for a in args if not a.startswith(("&", "|", ">", "2>"))]
            if args and args[0].lower() in ("if", "("):
                continue
            self.assertEqual(len(args), 1, ln)
            self.assertIn(args[0], choices, ln)

    def test_echo_lines_are_not_glued_to_commands(self):
        for ln in (BASE / "uninstall.bat").read_text(encoding="utf-8").splitlines():
            if "python.exe" in ln:
                self.assertNotRegex(ln, r"\s-\s+\w", ln)


if __name__ == "__main__":
    unittest.main()
