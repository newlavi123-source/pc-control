"""2.5.1: Uninstall.exe is the primary uninstaller; the Apps & features entry of THIS install is
repointed from the legacy unstaller.exe (scripts/full_update.repoint_uninstall_entry). The registry
is a fake object: the real HKCU is never touched."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import full_update as fu

BASE = Path(__file__).resolve().parent.parent


class FakeKey:
    def __init__(self, data):
        self.data = None if data is None else dict(data)
        self.writes = []

    def read(self):
        return None if self.data is None else dict(self.data)

    def write(self, values):
        self.writes.append(dict(values))
        self.data.update(values)


class RepointTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pcc_uninst_"))
        for name in ("Uninstall.exe", "unstaller.exe", "pc_control.ico"):
            (self.dir / name).write_bytes(b"x")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def entry(self, exe="unstaller.exe", loc=None, icon=None):
        e = str(self.dir / exe)
        return {"InstallLocation": str(loc or self.dir), "UninstallString": f'"{e}"',
                "QuietUninstallString": f'"{e}" --silent', "DisplayIcon": icon or str(self.dir / "pc_control.ico")}

    def test_legacy_entry_of_this_install_is_repointed(self):
        reg = FakeKey(self.entry())
        self.assertTrue(fu.repoint_uninstall_entry(self.dir, registry=reg))
        prim = str(self.dir / "Uninstall.exe")
        self.assertEqual(reg.data["UninstallString"], f'"{prim}"')
        self.assertEqual(reg.data["QuietUninstallString"], f'"{prim}" --silent')
        self.assertEqual(reg.data["DisplayIcon"], str(self.dir / "pc_control.ico"))  # valid icon kept
        self.assertEqual(len(reg.writes), 1)

    def test_idempotent(self):
        reg = FakeKey(self.entry())
        fu.repoint_uninstall_entry(self.dir, registry=reg)
        fu.repoint_uninstall_entry(self.dir, registry=reg)
        self.assertEqual(len(reg.writes), 1)
        reg2 = FakeKey(self.entry("Uninstall.exe"))
        self.assertTrue(fu.repoint_uninstall_entry(self.dir, registry=reg2))
        self.assertEqual(reg2.writes, [])

    def test_other_install_is_never_touched(self):
        other = self.dir.parent / (self.dir.name + "_other")
        reg = FakeKey(self.entry(loc=other))
        reg.data["UninstallString"] = f'"{other / "unstaller.exe"}"'
        self.assertFalse(fu.repoint_uninstall_entry(self.dir, registry=reg))
        self.assertEqual(reg.writes, [])
        # an install dir that is a prefix of the entry's dir (C:\PC Control vs C:\PC Control 2)
        reg2 = FakeKey(self.entry(loc=str(self.dir) + " 2"))
        self.assertFalse(fu.repoint_uninstall_entry(self.dir, registry=reg2))
        self.assertEqual(reg2.writes, [])

    def test_no_entry_or_no_primary(self):
        self.assertFalse(fu.repoint_uninstall_entry(self.dir, registry=FakeKey(None)))
        (self.dir / "Uninstall.exe").unlink()
        reg = FakeKey(self.entry())
        self.assertFalse(fu.repoint_uninstall_entry(self.dir, registry=reg))
        self.assertEqual(reg.writes, [])

    def test_missing_target_and_icon_are_repaired(self):
        (self.dir / "unstaller.exe").unlink()  # e.g. a 2.5.2 update removed the legacy file
        reg = FakeKey(self.entry(icon=str(self.dir / "unstaller.exe")))
        self.assertTrue(fu.repoint_uninstall_entry(self.dir, registry=reg))
        self.assertIn("Uninstall.exe", reg.data["UninstallString"])
        self.assertEqual(reg.data["DisplayIcon"], str(self.dir / "pc_control.ico"))

    def test_location_case_and_trailing_slash(self):
        reg = FakeKey(self.entry(loc=str(self.dir).upper() + "\\"))
        self.assertTrue(fu.repoint_uninstall_entry(self.dir, registry=reg))
        self.assertEqual(len(reg.writes), 1)

    def test_registry_errors_are_silent(self):
        class Broken(FakeKey):
            def write(self, values):
                raise PermissionError("denied")
        logs = []
        self.assertFalse(fu.repoint_uninstall_entry(self.dir, registry=Broken(self.entry()), log=logs.append))
        self.assertTrue(logs)

    def test_command_exe_parsing(self):
        self.assertEqual(fu._command_exe('"C:\\A B\\unstaller.exe" --silent'), "C:\\A B\\unstaller.exe")
        self.assertEqual(fu._command_exe("C:\\A B\\pc_control.ico"), "C:\\A B\\pc_control.ico")
        self.assertEqual(fu._command_exe("C:\\x\\Uninstall.exe --silent"), "C:\\x\\Uninstall.exe")


class PanelTests(unittest.TestCase):
    def test_panel_prefers_uninstall_exe(self):
        from scripts import control_panel as cp
        d = Path(tempfile.mkdtemp(prefix="pcc_uninst_cp_"))
        try:
            self.assertIsNone(cp.uninstaller_exe(d))
            (d / "unstaller.exe").write_bytes(b"x")
            self.assertEqual(cp.uninstaller_exe(d).name, "unstaller.exe")
            (d / "Uninstall.exe").write_bytes(b"x")
            self.assertEqual(cp.uninstaller_exe(d).name, "Uninstall.exe")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_panel_repair_skipped_in_dev_folder_and_test_mode(self):
        from scripts import control_panel as cp
        with mock.patch.object(fu, "repoint_uninstall_entry") as rp:
            with mock.patch.object(cp, "is_dev_folder", return_value=True):
                cp.repair_uninstall_registration()
            with mock.patch.object(cp, "is_dev_folder", return_value=False), \
                    mock.patch.dict("os.environ", {"PC_CONTROL_TEST_MODE": "1"}):
                cp.repair_uninstall_registration()
            rp.assert_not_called()
            with mock.patch.object(cp, "is_dev_folder", return_value=False), \
                    mock.patch.dict("os.environ", {"PC_CONTROL_TEST_MODE": "0"}):
                cp.repair_uninstall_registration()
            rp.assert_called_once()

    def test_worker_repoints_after_a_verified_update(self):
        src = (BASE / "scripts" / "full_update.py").read_text(encoding="utf-8")
        i = src.index("launch_and_verify(base, plan)\n                repoint_uninstall_entry(base)")
        self.assertLess(i, src.index("status(base, 'complete'"))


class KeepLegacyFileTests(unittest.TestCase):
    """2.5.2: an update deletes unstaller.exe only after the entry no longer uses it."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pcc_uninst_keep_"))
        for name in ("Uninstall.exe", "unstaller.exe", "pc_control.ico"):
            (self.dir / name).write_bytes(b"x")
        e = str(self.dir / "unstaller.exe")
        self.data = {"InstallLocation": str(self.dir), "UninstallString": f'"{e}"',
                     "QuietUninstallString": f'"{e}" --silent', "DisplayIcon": str(self.dir / "pc_control.ico")}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_repointed_then_deleted(self):
        reg = FakeKey(self.data)
        out = fu.keep_registered_uninstaller(self.dir, ["unstaller.exe", "old.txt"], registry=reg)
        self.assertEqual(out, ["unstaller.exe", "old.txt"])
        self.assertIn("Uninstall.exe", reg.data["UninstallString"])

    def test_kept_when_the_entry_cannot_be_repointed(self):
        class ReadOnly(FakeKey):
            def write(self, values):
                raise PermissionError("denied")
        out = fu.keep_registered_uninstaller(self.dir, ["unstaller.exe", "old.txt"], registry=ReadOnly(self.data))
        self.assertEqual(out, ["old.txt"])

    def test_other_copy_entry_does_not_block(self):
        other = dict(self.data, InstallLocation=str(self.dir) + "_other")
        out = fu.keep_registered_uninstaller(self.dir, ["unstaller.exe"], registry=FakeKey(other))
        self.assertEqual(out, ["unstaller.exe"])  # nothing of THIS install uses it

    def test_unrelated_update(self):
        reg = FakeKey(self.data)
        self.assertEqual(fu.keep_registered_uninstaller(self.dir, ["a.py"], registry=reg), ["a.py"])
        self.assertEqual(reg.writes, [])

    def test_prepare_calls_it_before_the_plan(self):
        src = (BASE / "scripts" / "full_update.py").read_text(encoding="utf-8")
        self.assertLess(src.index("removed = keep_registered_uninstaller(base, removed, log)"),
                        src.index("plan = {'base'"))

    def test_updater_still_accepts_the_name(self):
        self.assertIn("unstaller.exe", fu.ROOT_FILES)


class InstallerSourceTests(unittest.TestCase):
    def test_installer_registers_uninstall_exe_only(self):
        cs = (BASE / "scripts" / "Installer.cs").read_text(encoding="utf-8")
        self.assertIn('return Path.Combine(installDir, "Uninstall.exe");', cs)
        self.assertIn("string uninst = PrimaryUninstaller(installDir);", cs)
        self.assertIn("ShellHelper.PrimaryUninstaller(target)", cs)
        reg = cs.index("ShellHelper.RegisterUninstall(target, ")
        self.assertLess(reg, cs.index("ShellHelper.RemoveLegacyUninstaller(target);"))

    def test_package_and_build_without_legacy_copy(self):
        from scripts import build_installer, package_windows
        self.assertNotIn("unstaller.exe", package_windows.ROOT_FILES)
        self.assertNotIn("unstaller.exe", build_installer.ROOT_FILES)
        bi = (BASE / "scripts" / "build_installer.py").read_text(encoding="utf-8")
        self.assertIn("package_windows.package(BASE_DIR)", bi)
        self.assertNotIn("unstaller_exe", bi)
        bat = (BASE / "scripts" / "build_launcher.bat").read_text(encoding="utf-8")
        self.assertNotIn("unstaller", bat)
        self.assertFalse((BASE / "unstaller.exe").exists())


if __name__ == "__main__":
    unittest.main()
