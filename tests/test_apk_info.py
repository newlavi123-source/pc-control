"""
GET /api/apk/info и разбор двоичного AndroidManifest.xml (core/apk_info.py) — источник версии для
пункта «Обновление приложения» в настройках APK.
"""

import hashlib
import io
import os
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import apk_info
from core.config import BASE_DIR, get_auth_token


def _string_pool(strings, utf8):
    data = b""
    offsets = []
    for s in strings:
        offsets.append(len(data))
        if utf8:
            b = s.encode("utf-8")
            data += bytes([len(s), len(b)]) + b + b"\x00"
        else:
            data += struct.pack("<H", len(s)) + s.encode("utf-16-le") + b"\x00\x00"
    while len(data) % 4:
        data += b"\x00"
    hsize = 28
    strings_start = hsize + 4 * len(strings)
    body = struct.pack("<%dI" % len(strings), *offsets) + data
    return struct.pack("<HHIIIIII", 0x0001, hsize, hsize + len(body), len(strings), 0,
                       0x100 if utf8 else 0, strings_start, 0) + body


def make_axml(version_code=16, version_name="2.4.2", package="com.pccontrol.remote", utf8=False,
              code_as_string=False):
    """Минимальный двоичный манифест: пул строк, карта ресурсов, <manifest> с тремя атрибутами."""
    strings = ["versionCode", "versionName", "package", "manifest", version_name, package,
               "http://schemas.android.com/apk/res/android", str(version_code)]
    pool = _string_pool(strings, utf8)
    res_map = struct.pack("<HHI", 0x0180, 8, 8 + 8) + struct.pack("<II", 0x0101021B, 0x0101021C)
    ns = 6
    attrs = b""
    if code_as_string:
        attrs += struct.pack("<IIIHBBI", ns, 0, 7, 8, 0, 0x03, 7)
    else:
        attrs += struct.pack("<IIIHBBI", ns, 0, 0xFFFFFFFF, 8, 0, 0x10, version_code)
    attrs += struct.pack("<IIIHBBI", ns, 1, 4, 8, 0, 0x03, 4)
    attrs += struct.pack("<IIIHBBI", 0xFFFFFFFF, 2, 5, 8, 0, 0x03, 5)
    ext = struct.pack("<IIHHHHHH", 0xFFFFFFFF, 3, 20, 20, 3, 0, 0, 0)
    elem_body = struct.pack("<II", 1, 0xFFFFFFFF) + ext + attrs
    elem = struct.pack("<HHI", 0x0102, 16, 8 + len(elem_body)) + elem_body
    body = pool + res_map + elem
    return struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body


def make_apk(path, **kw):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("AndroidManifest.xml", make_axml(**kw))
        z.writestr("classes.dex", b"dex\n035\x00" + os.urandom(64))


class AxmlParseTests(unittest.TestCase):
    def test_utf16_pool(self):
        info = apk_info.parse_axml_manifest(make_axml(16, "2.4.2"))
        self.assertEqual(info, {"package": "com.pccontrol.remote", "version_code": 16, "version_name": "2.4.2"})

    def test_utf8_pool_and_string_version_code(self):
        info = apk_info.parse_axml_manifest(make_axml(1234, "9.0.1-beta", utf8=True, code_as_string=True))
        self.assertEqual(info["version_code"], 1234)
        self.assertEqual(info["version_name"], "9.0.1-beta")

    def test_garbage_rejected(self):
        with self.assertRaises(ValueError):
            apk_info.parse_axml_manifest(b"<?xml version='1.0'?><manifest/>")

    def test_real_apk_matches_source_manifest(self):
        apk = BASE_DIR / "PC_Control.apk"
        src = BASE_DIR / "android_app" / "AndroidManifest.xml"
        if not apk.is_file() or not src.is_file():
            self.skipTest("PC_Control.apk or sources not present")
        info = apk_info.read_apk_manifest(apk)
        import re
        text = src.read_text(encoding="utf-8")
        self.assertEqual(info["package"], "com.pccontrol.remote")
        self.assertEqual(str(info["version_code"]), re.search(r'versionCode="(\d+)"', text).group(1))
        self.assertEqual(info["version_name"], re.search(r'versionName="([^"]+)"', text).group(1))


class ApkInfoCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcc_apkinfo_"))
        self.apk = self.tmp / "PC_Control.apk"
        apk_info._cache.clear()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_info_and_cache_invalidation(self):
        make_apk(self.apk, version_code=16, version_name="2.4.2")
        info = apk_info.get_apk_info(self.apk)
        self.assertTrue(info["available"])
        self.assertEqual((info["version_code"], info["version_name"]), (16, "2.4.2"))
        self.assertEqual(info["size"], self.apk.stat().st_size)
        self.assertEqual(info["sha256"], hashlib.sha256(self.apk.read_bytes()).hexdigest())
        with mock.patch.object(apk_info, "_sha256", side_effect=AssertionError("cache miss")):
            self.assertEqual(apk_info.get_apk_info(self.apk)["version_code"], 16)
        make_apk(self.apk, version_code=17, version_name="2.5.0")
        st = self.apk.stat()
        os.utime(self.apk, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(apk_info.get_apk_info(self.apk)["version_code"], 17)

    def test_missing_and_broken(self):
        self.assertFalse(apk_info.get_apk_info(self.apk)["available"])
        self.apk.write_bytes(b"not a zip")
        info = apk_info.get_apk_info(self.apk)
        self.assertFalse(info["available"])
        self.assertEqual(info["sha256"], "")


class ApkInfoEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_env = {k: os.environ.pop(k) for k in ("PC_CONTROL_TEST_MODE", "SAFE_TEST_MODE") if k in os.environ}
        import server
        cls.server = server
        cls.client = server.app.test_client()
        cls.token = get_auth_token()

    @classmethod
    def tearDownClass(cls):
        os.environ.update(cls._saved_env)

    def test_requires_password_even_from_lan(self):
        r = self.client.get("/api/apk/info", environ_base={"REMOTE_ADDR": "192.168.0.50"})
        self.assertEqual(r.status_code, 401)

    def test_reports_fake_apk(self):
        tmp = Path(tempfile.mkdtemp(prefix="pcc_apkinfo_srv_"))
        try:
            make_apk(tmp / "PC_Control.apk", version_code=99, version_name="9.9.9")
            apk_info._cache.clear()
            with mock.patch.object(self.server, "BASE_DIR", tmp):
                r = self.client.get("/api/apk/info", headers={"X-Auth-Token": self.token},
                                    environ_base={"REMOTE_ADDR": "192.168.0.50"})
            self.assertEqual(r.status_code, 200)
            d = r.get_json()
            self.assertTrue(d["available"])
            self.assertEqual((d["version_code"], d["version_name"]), (99, "9.9.9"))
            self.assertEqual(len(d["sha256"]), 64)
            self.assertIn("built_at", d)
            self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        finally:
            import shutil
            apk_info._cache.clear()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_apk(self):
        tmp = Path(tempfile.mkdtemp(prefix="pcc_apkinfo_none_"))
        try:
            with mock.patch.object(self.server, "BASE_DIR", tmp):
                r = self.client.get("/api/apk/info", headers={"X-Auth-Token": self.token})
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.get_json()["available"])
        finally:
            tmp.rmdir()


if __name__ == "__main__":
    unittest.main()
