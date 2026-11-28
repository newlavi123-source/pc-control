"""QA R-12: the shutdown timer survives a server restart (modules/power.py)."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import modules.power as power


class ShutdownTimerPersistTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pcc_timer_"))
        self.file = self.tmp / "shutdown_timer.json"
        self.p_file = mock.patch.object(power, "SHUTDOWN_TIMER_FILE", self.file)
        self.p_file.start()
        # never a real shutdown, whatever happens
        self.p_now = mock.patch.object(power, "do_shutdown_now", side_effect=AssertionError("real shutdown"))
        self.p_now.start()
        import server
        self.client = server.app.test_client()
        from core.config import get_auth_token
        self.h = {"X-Auth-Token": get_auth_token()}

    def tearDown(self):
        self.client.post("/shutdown_timer/cancel", headers=self.h)
        self.p_now.stop()
        self.p_file.stop()

    def _status(self):
        return self.client.get("/shutdown_timer/status", headers=self.h).get_json()

    def test_set_saves_and_cancel_removes_file(self):
        r = self.client.post("/shutdown_timer", json={"minutes": 30}, headers=self.h)
        self.assertEqual(r.status_code, 200)
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertAlmostEqual(data["deadline"], time.time() + 1800, delta=5)
        self.assertTrue(data["safe"])  # pytest runs in test mode
        self.client.post("/shutdown_timer/cancel", headers=self.h)
        self.assertFalse(self.file.exists())
        self.assertFalse(self._status()["active"])

    def test_restart_restores_remaining_time(self):
        self.client.post("/shutdown_timer", json={"minutes": 20}, headers=self.h)
        # "restart": the in-memory timer is gone, the file stays
        with power._shutdown_lock:
            power._shutdown_gen += 1
            power._shutdown_cancel.set()
            power._shutdown_deadline = None
        self.assertFalse(self._status()["active"])
        self.assertIsNotNone(power.restore_shutdown_timer())
        st = self._status()
        self.assertTrue(st["active"])
        self.assertAlmostEqual(st["remaining"], 1200, delta=5)

    def test_past_deadline_is_discarded(self):
        self.file.write_text(json.dumps({"deadline": time.time() - 3600, "safe": True,
                                         "boot_time": power._boot_time()}), encoding="utf-8")
        self.assertIsNone(power.restore_shutdown_timer())
        self.assertFalse(self.file.exists())
        self.assertFalse(self._status()["active"])

    def test_other_boot_is_discarded(self):
        bt = power._boot_time()
        if bt is None:
            self.skipTest("psutil missing")
        self.file.write_text(json.dumps({"deadline": time.time() + 600, "safe": True,
                                         "boot_time": bt - 86400}), encoding="utf-8")
        self.assertIsNone(power.restore_shutdown_timer())
        self.assertFalse(self.file.exists())

    def test_damaged_file_is_ignored(self):
        self.file.write_text("{not json", encoding="utf-8")
        self.assertIsNone(power.restore_shutdown_timer())
        self.assertFalse(self.file.exists())

    def test_overdue_within_grace_fires_safely_in_test_mode(self):
        self.file.write_text(json.dumps({"deadline": time.time() - 5, "safe": False,
                                         "boot_time": power._boot_time()}), encoding="utf-8")
        with mock.patch.object(power, "log_action") as la:
            self.assertIsNotNone(power.restore_shutdown_timer())
            for _ in range(40):
                if any(c.args and c.args[0] == "shutdown_after_timer" for c in la.call_args_list):
                    break
                time.sleep(0.1)
        self.assertTrue(any(c.args and c.args[0] == "shutdown_after_timer" for c in la.call_args_list))
        self.assertFalse(self.file.exists())


if __name__ == "__main__":
    unittest.main()
