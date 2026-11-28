"""
Runs the native Android app's non-UI logic (pure Java) on the desktop JDK of the portable SDK:
JSON parser, i18n dictionary, connection model (URLs, QR deep links, routing, tokens, WOL),
HTTP client against a local HTTP server, icon path data (android_app/test/.../PcAppJvmTests.java).
Skipped when no JDK is available.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SRC = BASE / "android_app" / "src" / "com" / "pccontrol" / "remote"
TEST_SRC = BASE / "android_app" / "test" / "com" / "pccontrol" / "remote" / "PcAppJvmTests.java"
PURE_JAVA = ["PcJson.java", "PcStrings.java", "PcI18n.java", "PcConn.java", "PcHttp.java",
             "PcSvgPath.java", "PcIcons.java", "PcAppIcons.java",
             "PcLayoutMath.java", "PcThrottle.java", "PcMixer.java", "PcUpdate.java",
             "PcRoute.java", "PcLog.java", "PcUsbLink.java"]


def _find_jdk():
    for root in (Path(os.environ.get("PC_CONTROL_SDK_DIR", str(BASE / ".android_sdk"))) / "jdk", Path(os.environ.get("JAVA_HOME", str(BASE / ".android_sdk" / "jdk")))):
        for javac in root.glob("**/bin/javac.exe"):
            java = javac.parent / "java.exe"
            if java.exists():
                return javac, java
    javac, java = shutil.which("javac"), shutil.which("java")
    if javac and java:
        return Path(javac), Path(java)
    return None, None


JAVAC, JAVA = _find_jdk()


@unittest.skipIf(JAVAC is None, "JDK not available")
class AndroidAppJvmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="pcc_app_jvm_")
        sources = [str(SRC / f) for f in PURE_JAVA] + [str(TEST_SRC)]
        res = subprocess.run([str(JAVAC), "-encoding", "UTF-8", "-d", cls.tmp] + sources,
                             capture_output=True, text=True, timeout=180)
        if res.returncode != 0:
            raise AssertionError("javac failed:\n" + res.stdout + res.stderr)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_app_logic(self):
        res = subprocess.run([str(JAVA), "-Dfile.encoding=UTF-8", "-cp", self.tmp,
                              "com.pccontrol.remote.PcAppJvmTests"],
                             capture_output=True, text=True, encoding="utf-8", timeout=120)
        print("\n" + res.stdout.strip())
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("FAILED=0", res.stdout)


if __name__ == "__main__":
    unittest.main()
