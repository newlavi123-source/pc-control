"""scripts/release_check.py (plan 5.7): pre-release checks on disposable fixtures."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from scripts import release_check as rc

CFG = {"token": "SuperSecret-Pass1", "lan_ip": "192.168.77.5", "vpn_ip": "100.101.102.103",
       "mac_address": "AA-BB-CC-11-22-33"}


def make_apk(path: Path, defaults=None, extra=None):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"\x00")
        zf.writestr("assets/pc_defaults.json", json.dumps(defaults or {"lan": "", "token": ""}))
        zf.writestr("classes.dex", b"dex\n035\x00" + (extra or b"plain code"))


class ApkScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.env = mock.patch.dict("os.environ", {"USERNAME": "someuser", "USERPROFILE": r"C:\Users\someuser"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def check(self):
        rep = rc.Report()
        rc.check_apk_clean(self.base, rep, cfg=CFG)
        return rep

    def test_clean_apk_passes(self):
        make_apk(self.base / "PC_Control.apk")
        self.assertEqual(self.check().failures, [])

    def test_personal_build_defaults_fail(self):
        make_apk(self.base / "PC_Control.apk", defaults={"lan": "192.168.77.5", "token": "x"})
        self.assertTrue(any("personal build" in f for f in self.check().failures))

    def test_embedded_secrets_are_found_anywhere(self):
        cases = {
            "password": b"SuperSecret-Pass1",
            "lan_ip": b"http://192.168.77.5:5000",
            "vpn_ip": "100.101.102.103".encode("utf-16-le"),
            "mac_address": b"aa:bb:cc:11:22:33",
            "profile_path": b"C:/Users/someuser/Downloads/serverPS",
            "windows_user": b"SomeUser",
        }
        for name, blob in cases.items():
            with self.subTest(name=name):
                make_apk(self.base / "PC_Control.apk", extra=blob)
                fails = self.check().failures
                self.assertTrue(any(name in f for f in fails), fails)

    def test_missing_apk_fails(self):
        self.assertTrue(self.check().failures)


class VersionTests(unittest.TestCase):
    def test_manifest_versions(self):
        self.assertEqual(rc.manifest_versions('android:versionCode="18"\n android:versionName="2.4.4">'), ("2.4.4", 18))

    def test_repo_versions_consistent(self):
        rep = rc.Report()
        rc.check_versions(rc.BASE_DIR, rep)
        self.assertEqual(rep.failures, [])

    def test_stale_version_in_strings_detected(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / "web" / "js").mkdir(parents=True)
            (base / "android_app").mkdir()
            (base / "version.json").write_text(json.dumps({"version": "2.4.4", "version_tuple": [2, 4, 4, 0]}))
            (base / "android_app" / "AndroidManifest.xml").write_text('android:versionCode="1" android:versionName="2.4.4"')
            (base / "build-info.json").write_text(json.dumps({"commit": "$Format:%H$"}))
            (base / "web" / "js" / "i18n.js").write_text("a: 'New in v2.1.0', b: '192.168.0.x', // v2.3.5 comment\n", encoding="utf-8")
            rep = rc.Report()
            rc.check_versions(base, rep)
            stale = [f for f in rep.failures if "i18n.js" in f]
            self.assertEqual(len(stale), 1, rep.failures)
            self.assertIn("2.1.0", stale[0])
            self.assertNotIn("2.3.5", stale[0])
            self.assertNotIn("192.168.0", stale[0])


class PackageContentTests(unittest.TestCase):
    def test_package_root_files_accepted_by_updater(self):
        """QA R-6: a root file the installed updater does not know makes the whole update fail."""
        from scripts import build_installer, full_update, package_windows
        self.assertLessEqual(set(package_windows.ROOT_FILES), set(full_update.ROOT_FILES))
        self.assertLessEqual(set(build_installer.ROOT_FILES), set(full_update.ROOT_FILES))
        # R-6 step 2 (2.5.1): the 2.5.0 updater accepts it, so the release now ships it
        self.assertIn("LICENSE-THIRD-PARTY.md", full_update.ROOT_FILES)
        self.assertIn("LICENSE-THIRD-PARTY.md", package_windows.ROOT_FILES)
        self.assertIn("LICENSE-THIRD-PARTY.md", build_installer.ROOT_FILES)
        self.assertTrue((Path(__file__).resolve().parent.parent / "LICENSE-THIRD-PARTY.md").is_file())

    def test_pe_imports_and_vc_runtime_copies(self):
        from scripts import package_windows as pw
        imps = pw.pe_imports(Path(__file__).resolve().parent.parent / "tools" / "streamer.exe")
        self.assertIn("kernel32.dll", imps)
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / "tools").mkdir()
            (base / "runtime").mkdir()
            src = Path(__file__).resolve().parent.parent / "tools" / "streamer.exe"
            (base / "tools" / "streamer.exe").write_bytes(src.read_bytes())
            if "vcruntime140.dll" in imps:
                with self.assertRaises(FileNotFoundError):
                    pw.vc_runtime_copies(base)
                (base / "runtime" / "vcruntime140.dll").write_bytes(b"MZ")
                self.assertIn("tools/vcruntime140.dll", pw.vc_runtime_copies(base))
            (base / "tools" / "streamer.exe").write_text("not a PE")
            self.assertEqual(pw.vc_runtime_copies(base), {})

    def test_packaging_uses_only_tracked_sources(self):
        from scripts import package_windows as pw
        tracked = pw.git_tracked_files(rc.BASE_DIR)
        self.assertIsNotNone(tracked)
        self.assertIn("server.py", tracked)
        self.assertNotIn("config.json", tracked)
        self.assertNotIn("android_app/keystore.properties", tracked)
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(pw.git_tracked_files(Path(d)))


class RuntimeLockTests(unittest.TestCase):
    def test_missing_and_wrong_versions(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / "requirements-runtime.lock").write_text("# c\nFlask==3.1.3\ncheroot==11.1.2\njaraco.functools==4.6.0\n")
            self.assertIsNone(rc.runtime_lock_problems(base))
            site = base / "runtime" / "Lib" / "site-packages"
            for name, ver in (("flask", "3.1.3"), ("jaraco_functools", "4.5.0")):
                di = site / f"{name}-{ver}.dist-info"
                di.mkdir(parents=True)
                (di / "METADATA").write_text(f"Name: {name.replace('_', '.')}\nVersion: {ver}\n")
            problems = rc.runtime_lock_problems(base)
            self.assertIn("cheroot==11.1.2 missing", problems)
            self.assertIn("jaraco.functools 4.5.0 != 4.6.0", problems)
            self.assertEqual(len(problems), 2)

    def test_repo_lock_pins_cheroot(self):
        self.assertIn("cheroot", rc.lock_entries(rc.BASE_DIR))

    def test_test_selection_excludes_slow_and_real(self):
        files = rc.test_files(rc.BASE_DIR)
        self.assertTrue(files)
        self.assertFalse(any(rc.EXCLUDED_TESTS.search(f.split("/")[-1]) for f in files))
        self.assertIn("tests/test_release_check.py", files)


if __name__ == "__main__":
    unittest.main()
