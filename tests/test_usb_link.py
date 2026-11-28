"""USB cable connection: adb reverse manager (against a fake adb server speaking the real host
protocol — never the real adb / phone), discovery beacon, route proof and the /status nonce API."""

import hashlib
import hmac
import json
import socket
import threading
import unittest
from pathlib import Path
import tempfile

from core import route_auth, usb_link


class FakeAdbServer:
    """Speaks the adb host protocol: host:devices-l, host:transport:<serial>, reverse:*."""

    def __init__(self, devices):
        self.devices = devices                  # serial -> state
        self.reverse = {}                       # serial -> {remote: local}
        self.models = {}
        self.log = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def close(self):
        self.running = False
        self.sock.close()

    def _loop(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    @staticmethod
    def _read(conn):
        n = int(usb_link._recv_exact(conn, 4), 16)
        return usb_link._recv_exact(conn, n).decode()

    @staticmethod
    def _ok(conn, payload=None):
        conn.sendall(b"OKAY")
        if payload is not None:
            data = payload.encode()
            conn.sendall(b"%04x" % len(data) + data)

    @staticmethod
    def _fail(conn, msg):
        data = msg.encode()
        conn.sendall(b"FAIL" + b"%04x" % len(data) + data)

    def _serve(self, conn):
        try:
            with conn:
                req = self._read(conn)
                self.log.append(req)
                if req == "host:devices-l":
                    lines = [f"{s}  {st} product:p model:{self.models.get(s, 'Phone_X')} device:d transport_id:1"
                             for s, st in self.devices.items()]
                    self._ok(conn, "\n".join(lines) + ("\n" if lines else ""))
                    return
                if not req.startswith("host:transport:"):
                    self._fail(conn, "unknown")
                    return
                serial = req.split(":", 2)[2]
                if self.devices.get(serial) != "device":
                    self._fail(conn, "device not found")
                    return
                self._ok(conn)
                cmd = self._read(conn)
                self.log.append(cmd)
                rules = self.reverse.setdefault(serial, {})
                if cmd == "reverse:list-forward":
                    self._ok(conn, "".join(f"UsbFfs {r} {l}\n" for r, l in rules.items()))
                elif cmd.startswith("reverse:forward:"):
                    spec = cmd[len("reverse:forward:"):]
                    norebind = spec.startswith("norebind:")
                    if norebind:
                        spec = spec[len("norebind:"):]
                    remote, local = spec.split(";")
                    if norebind and remote in rules:
                        self._fail(conn, "cannot rebind existing socket")
                        return
                    rules[remote] = local
                    self._ok(conn)
                    conn.sendall(b"OKAY")
                elif cmd.startswith("reverse:killforward:"):
                    rules.pop(cmd[len("reverse:killforward:"):], None)
                    self._ok(conn)
                    conn.sendall(b"OKAY")
                else:
                    self._fail(conn, "unsupported")
        except (OSError, usb_link.AdbError):
            pass  # server_running() only connects and closes


class AdbReverseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcc_usb_"))
        self.fake = FakeAdbServer({"PHONE1": "device"})
        self.client = usb_link.AdbClient(port=self.fake.port, timeout=2)
        self.t = [1000.0]

    def tearDown(self):
        self.fake.close()

    def mgr(self, ports=(5270,), start_server=False):
        return usb_link.AdbReverseManager(ports, client=self.client, adb_exe="", state_file=self.tmp / "state.json",
                                          start_server=start_server, clock=lambda: self.t[0])

    def test_reverse_applied_for_authorized_devices_only(self):
        self.fake.devices["PHONE2"] = "unauthorized"
        m = self.mgr()
        m.tick()
        self.assertEqual(self.fake.reverse.get("PHONE1"), {"tcp:5270": "tcp:5270"})
        self.assertNotIn("PHONE2", self.fake.reverse)
        snap = m.snapshot()
        states = {d["serial"]: d for d in snap["devices"]}
        self.assertEqual(states["PHONE1"]["reverse"], [5270])
        self.assertEqual(states["PHONE2"]["state"], "unauthorized")
        self.assertEqual(states["PHONE1"]["model"], "Phone X")
        self.assertEqual(json.loads((self.tmp / "state.json").read_text())["ports"], [5270])

    def test_reapplied_after_reconnect_and_periodic_verify(self):
        m = self.mgr()
        m.tick()
        # phone unplugged: adbd drops its reverse rules
        del self.fake.devices["PHONE1"]
        self.fake.reverse.pop("PHONE1")
        m.tick()
        self.assertEqual(m.applied, {})
        self.fake.devices["PHONE1"] = "device"
        m.tick()
        self.assertEqual(self.fake.reverse["PHONE1"], {"tcp:5270": "tcp:5270"})
        # rule lost on the phone side (USB debugging toggled) → restored by the periodic check
        self.fake.reverse["PHONE1"].clear()
        m.tick()
        self.assertEqual(self.fake.reverse["PHONE1"], {}, "not re-checked before VERIFY_INTERVAL")
        self.t[0] += usb_link.VERIFY_INTERVAL + 1
        m.tick()
        self.assertEqual(self.fake.reverse["PHONE1"], {"tcp:5270": "tcp:5270"})

    def test_foreign_rule_is_not_overwritten(self):
        self.fake.reverse["PHONE1"] = {"tcp:5270": "tcp:9999"}  # someone else's (scrcpy, another tool)
        m = self.mgr()
        m.tick()
        self.assertEqual(self.fake.reverse["PHONE1"], {"tcp:5270": "tcp:9999"})
        self.assertEqual(m.snapshot()["devices"][0]["conflicts"], [5270])
        m.remove_all()
        self.assertEqual(self.fake.reverse["PHONE1"], {"tcp:5270": "tcp:9999"})

    def test_remove_all_only_removes_ours(self):
        self.fake.reverse["PHONE1"] = {"tcp:8081": "tcp:8081"}
        m = self.mgr()
        m.tick()
        m.remove_all()
        self.assertEqual(self.fake.reverse["PHONE1"], {"tcp:8081": "tcp:8081"})
        self.assertEqual(json.loads((self.tmp / "state.json").read_text())["ports"], [])

    def test_port_change_removes_old_rule(self):
        m = self.mgr(ports=(5270,))
        m.tick()
        # server restarted on another port
        m2 = self.mgr(ports=(5280,))
        m2.tick()
        self.assertEqual(self.fake.reverse["PHONE1"], {"tcp:5280": "tcp:5280"})

    def test_no_adb_server_and_no_adb_is_silent(self):
        self.fake.close()
        m = self.mgr(start_server=True)
        m.tick()  # must not raise
        self.assertEqual(m.snapshot()["devices"], [])
        self.assertIn(m.adb_state, ("no_adb", "absent"))

    def test_does_not_start_server_when_one_is_running(self):
        calls = []
        m = self.mgr(start_server=True)
        m.adb_exe = "adb.exe"
        orig = usb_link.subprocess.run
        usb_link.subprocess.run = lambda *a, **k: calls.append(a)
        try:
            m.tick()
        finally:
            usb_link.subprocess.run = orig
        self.assertEqual(calls, [], "a running adb server (any version) is only talked to, never restarted")


class BeaconTests(unittest.TestCase):
    def test_payload_has_no_secrets(self):
        data = json.loads(usb_link.beacon_payload(5270, "a" * 64))
        self.assertEqual(data, {"pcc": 1, "port": 5270, "inst": "a" * 16})

    def test_beacon_is_received(self):
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(2)
        try:
            n = usb_link.send_beacons(5270, "b" * 64, targets=[("127.0.0.1", "127.0.0.1")],
                                      beacon_port=rx.getsockname()[1])
            self.assertEqual(n, 1)
            data, _ = rx.recvfrom(512)
            self.assertEqual(json.loads(data)["port"], 5270)
        finally:
            rx.close()

    def test_targets_are_private_only(self):
        for local, bcast in usb_link.beacon_targets():
            self.assertTrue(usb_link._private_v4(local), local)
            self.assertFalse(local.startswith("100.") and 64 <= int(local.split(".")[1]) <= 127)

    def test_private_filter(self):
        self.assertTrue(usb_link._private_v4("192.168.42.10"))
        self.assertFalse(usb_link._private_v4("100.100.1.1"))
        self.assertFalse(usb_link._private_v4("8.8.8.8"))
        self.assertFalse(usb_link._private_v4("127.0.0.1"))


class RouteProofTests(unittest.TestCase):
    def test_proof_matches_reference_and_app(self):
        # the same vector is checked in PcAppJvmTests (PcRoute.expectedProof)
        self.assertEqual(route_auth.proof("00112233445566778899aabbccddeeff", "abc", key="k1"),
                         "49848767295879226f8e3bd1caae0ad99ed7201ad575b248b8e9a92187227cf3")

    def test_route_key_is_not_the_password_and_follows_it(self):
        k1 = route_auth.route_key("pass1")
        self.assertNotIn("pass1", k1)
        self.assertEqual(len(k1), 64)
        self.assertEqual(k1, route_auth.route_key("pass1"))
        self.assertNotEqual(k1, route_auth.route_key("pass2"))
        self.assertEqual(route_auth.route_key(""), "")

    def test_bad_nonce(self):
        self.assertEqual(route_auth.proof("xyz", "abc", key="k"), "")
        self.assertEqual(route_auth.proof("", "abc", key="k"), "")
        self.assertEqual(route_auth.proof("a" * 200, "abc", key="k"), "")


class StatusApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server
        cls.client = server.app.test_client()

    def test_status_proof_without_password(self):
        nonce = "0123456789abcdef0123456789abcdef"
        r = self.client.get("/status?nonce=" + nonce, environ_base={"REMOTE_ADDR": "192.168.42.7"})
        js = r.get_json()
        self.assertEqual(js["status"], "online")
        key = route_auth.route_key()
        want = hmac.new(key.encode(), f"pcc-route|{nonce}|{js['instance']}".encode(), hashlib.sha256).hexdigest()
        self.assertEqual(js["proof"], want)
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_status_without_nonce_has_no_proof(self):
        js = self.client.get("/status").get_json()
        self.assertNotIn("proof", js)

    def test_route_key_requires_password(self):
        r = self.client.get("/api/route/key", environ_base={"REMOTE_ADDR": "192.168.42.7"})
        self.assertEqual(r.status_code, 401)
        from core.config import get_auth_token
        r = self.client.get("/api/route/key", headers={"X-Auth-Token": get_auth_token()},
                            environ_base={"REMOTE_ADDR": "192.168.42.7"})
        js = r.get_json()
        self.assertEqual(js["route_key"], route_auth.route_key())
        self.assertEqual(js["instance"], route_auth.instance_id())


if __name__ == "__main__":
    unittest.main()
