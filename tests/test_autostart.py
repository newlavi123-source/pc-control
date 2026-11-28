"""
Регрессия: автозапуск сервера после перезагрузки Windows и честный статус панели.

После перезагрузки задание «PC Remote Server» запускало `manage_server.py start` один раз; проверка
библиотек (отдельный процесс Python, таймаут 30 с) на «холодном» старте не успевала, это выдавалось за
«библиотеки не установлены», и сервер оставался выключенным. Тесты не трогают настоящий config.json
и не запускают сервер: всё внешнее подменяется.
"""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.launcher import deps as deps_mod
from core.launcher import firewall as fw
from scripts import control_panel as panel
from scripts import manage_server as ms


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def clock(self):
        return self.t

    def sleep(self, sec):
        self.slept.append(sec)
        self.t += max(float(sec), 0.01)


class ProbeTests(unittest.TestCase):
    def test_probe_timeout_is_not_reported_as_missing_libraries(self):
        with mock.patch.object(deps_mod.subprocess, "run", side_effect=subprocess.TimeoutExpired("python", 30)):
            result = deps_mod.probe("python.exe", True)
        self.assertTrue(result["probe_failed"])
        self.assertEqual(result["missing"], [])
        self.assertFalse(result["installed"])
        self.assertFalse(deps_mod.definitely_missing(result))
        self.assertIn("did not finish", result["details"])

    def test_probe_crash_is_not_reported_as_missing_libraries(self):
        crashed = subprocess.CompletedProcess([], 3, stdout="", stderr="Fatal Python error")
        with mock.patch.object(deps_mod.subprocess, "run", return_value=crashed):
            result = deps_mod.probe("python.exe", True)
        self.assertTrue(result["probe_failed"])
        self.assertFalse(deps_mod.definitely_missing(result))

    def test_really_missing_module_is_reported(self):
        import sys
        packages = [("Flask", "json"), ("NoSuchLib", "pcc_no_such_module_xyz")]
        with mock.patch.object(deps_mod, "REQUIRED_PACKAGES", packages):
            result = deps_mod.probe(sys.executable, True)
        self.assertFalse(result["probe_failed"])
        self.assertEqual(result["missing"], ["NoSuchLib"])
        self.assertTrue(deps_mod.definitely_missing(result))

    def test_dll_load_failure_is_broken_not_missing(self):
        # ImportError «DLL load failed» (файл держит антивирус после входа в Windows) — не «нет библиотеки»
        import sys
        with tempfile.TemporaryDirectory() as d:
            Path(d, "pcc_dll_fail_mod.py").write_text("raise ImportError('DLL load failed while importing _x')\n",
                                                      encoding="utf-8")
            probe_src = f"import sys; sys.path.insert(0, {d!r})\n" + deps_mod._PROBE
            with mock.patch.object(deps_mod, "_PROBE", probe_src), \
                    mock.patch.object(deps_mod, "REQUIRED_PACKAGES", [("Numpy", "pcc_dll_fail_mod")]):
                result = deps_mod.probe(sys.executable, True)
        self.assertFalse(result["probe_failed"])
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["broken"], ["Numpy"])
        self.assertFalse(deps_mod.definitely_missing(result))

    def test_custom_timeout_is_passed(self):
        with mock.patch.object(deps_mod.subprocess, "run", side_effect=subprocess.TimeoutExpired("python", 99)) as run:
            deps_mod.probe("python.exe", True, timeout=99)
        self.assertEqual(run.call_args.kwargs["timeout"], 99)


class StartServerGateTests(unittest.TestCase):
    def test_failed_probe_does_not_block_start(self):
        failed = {"installed": False, "probe_failed": True, "missing": [], "details": "Could not check"}
        with mock.patch.object(panel, "check_python_deps", return_value=failed), \
                mock.patch.object(panel, "load_config_data", return_value={"port": 5999}), \
                mock.patch.object(panel, "is_server_running", return_value=True):
            ok, code, _title, _details = panel.start_server_process()
        self.assertTrue(ok)
        self.assertEqual(code, "")

    def test_definitely_missing_libraries_block_start(self):
        missing = {"installed": False, "probe_failed": False, "missing": ["Flask"], "details": "Missing packages (1): Flask"}
        with mock.patch.object(panel, "check_python_deps", return_value=missing):
            ok, code, _title, _details = panel.start_server_process()
        self.assertFalse(ok)
        self.assertEqual(code, "ERR_PYTHON_DEPS_MISSING")

    def test_booting_server_is_awaited_not_killed(self):
        good = {"installed": True, "probe_failed": False, "missing": []}
        answers = iter([False, False, True])  # первая проверка (3 с) — нет ответа, затем сервер поднялся
        with mock.patch.object(panel, "check_python_deps", return_value=good), \
                mock.patch.object(panel, "load_config_data", return_value={"port": 5999}), \
                mock.patch.object(panel, "is_server_running", side_effect=lambda *a, **k: next(answers, True)), \
                mock.patch.object(panel, "_youngest_owned_server_age", return_value=5.0), \
                mock.patch.object(panel, "kill_processes_by_name") as killer, \
                mock.patch.object(panel.subprocess, "Popen") as popen:
            ok, _code, _title, _details = panel.start_server_process()
        self.assertTrue(ok)
        killer.assert_not_called()
        popen.assert_not_called()

    def test_slow_answering_server_is_not_killed(self):
        good = {"installed": True, "probe_failed": False, "missing": []}
        with mock.patch.object(panel, "check_python_deps", return_value=good), \
                mock.patch.object(panel, "load_config_data", return_value={"port": 5999}), \
                mock.patch.object(panel, "is_server_running", return_value=True) as running, \
                mock.patch.object(panel, "kill_processes_by_name") as killer:
            self.assertTrue(panel.start_server_process()[0])
        self.assertGreaterEqual(running.call_args.kwargs.get("timeout", 0), 3.0)
        killer.assert_not_called()

    def test_failed_probe_result_is_cached_briefly(self):
        failed = {"installed": False, "probe_failed": True, "missing": []}
        good = {"installed": True, "probe_failed": False, "missing": []}
        old = (panel._cached_deps, panel._cached_deps_time)
        try:
            with mock.patch.object(panel._deps, "probe", side_effect=[failed, good]) as probe:
                self.assertTrue(panel.check_python_deps(force=True)["probe_failed"])
                panel._cached_deps_time -= 6  # прошло больше 5 с
                self.assertTrue(panel.check_python_deps()["installed"])
                self.assertEqual(probe.call_count, 2)
        finally:
            panel._cached_deps, panel._cached_deps_time = old


class AutostartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.log = Path(self.temp.name) / "autostart.log"
        self.fake = FakeClock()
        patches = [
            mock.patch.object(ms, "AUTOSTART_LOG", self.log),
            mock.patch.object(ms, "_acquire_autostart_mutex", return_value=True),
            mock.patch.object(ms, "_runtime_ready", return_value=(True, "")),
            mock.patch.object(ms, "_network_address", return_value="192.168.0.10"),
            mock.patch.object(ms._panel, "ensure_watchdog_running", return_value=True),
            mock.patch.object(ms._panel, "owned_script_pids", return_value=[]),
            mock.patch.object(ms._panel, "LOGS_DIR", Path(self.temp.name)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_autostart(self, total=600):
        return ms.autostart(total_sec=total, sleep=self.fake.sleep, clock=self.fake.clock)

    def test_retries_after_cold_start_failure_and_logs_every_attempt(self):
        results = [(False, "ERR_SPAWN_FAILED", "Ошибка создания процесса", "cold start"),
                   (True, "", "", "Сервер успешно запущен на порту 5000.")]
        with mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process", side_effect=results) as start:
            self.assertEqual(self.run_autostart(), 0)
        self.assertEqual(start.call_count, 2)
        # На «холодном» старте ждём дольше обычного
        self.assertEqual(start.call_args.kwargs["startup_timeout"], ms.AUTOSTART_STARTUP_TIMEOUT)
        self.assertEqual(start.call_args.kwargs["deps_timeout"], ms.AUTOSTART_DEPS_TIMEOUT)
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("attempt 1 failed: ERR_SPAWN_FAILED", text)
        self.assertIn("attempt 2: OK", text)
        self.assertIn(10, self.fake.slept)  # пауза перед второй попыткой

    def test_startup_timeout_waits_for_the_booting_server_instead_of_starting_another(self):
        answers = iter([False, False, False, False, True])
        with mock.patch.object(ms._panel, "is_server_running", side_effect=lambda *a: next(answers, True)), \
                mock.patch.object(ms, "start_server_process",
                                  return_value=(False, "ERR_STARTUP_TIMEOUT", "Сервер ещё запускается", "slow")) as start:
            self.assertEqual(self.run_autostart(), 0)
        self.assertEqual(start.call_count, 1)
        self.assertIn("finished starting", self.log.read_text(encoding="utf-8"))

    def test_definitely_missing_libraries_stop_retrying(self):
        with mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process",
                                  return_value=(False, "ERR_PYTHON_DEPS_MISSING", "libs", "Flask")) as start:
            self.assertEqual(self.run_autostart(), 1)
        self.assertEqual(start.call_count, ms.MAX_DEFINITE_DEPS_FAILURES)
        self.assertIn("press Install", self.log.read_text(encoding="utf-8"))

    def test_gives_up_after_deadline_and_leaves_watchdog_running(self):
        with mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process",
                                  return_value=(False, "ERR_SERVER_CRASHED", "crash", "boom")) as start:
            self.assertEqual(self.run_autostart(total=120), 1)
        self.assertGreaterEqual(start.call_count, 3)
        ms._panel.ensure_watchdog_running.assert_called()
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("FAILED after", text)
        self.assertIn("watchdog keeps trying", text)

    def test_exception_in_attempt_does_not_abort_autostart(self):
        results = [RuntimeError("psutil not ready"), (True, "", "", "ok")]
        with mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process", side_effect=results):
            self.assertEqual(self.run_autostart(), 0)
        self.assertIn("RuntimeError", self.log.read_text(encoding="utf-8"))

    def test_already_running_server_is_left_alone(self):
        with mock.patch.object(ms._panel, "is_server_running", return_value=True), \
                mock.patch.object(ms, "start_server_process") as start:
            self.assertEqual(self.run_autostart(), 0)
        start.assert_not_called()

    def test_waits_for_runtime_before_starting(self):
        ready = iter([(False, "interpreter did not start within 60 s"), (True, "")])
        with mock.patch.object(ms, "_runtime_ready", side_effect=lambda: next(ready)), \
                mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process", return_value=(True, "", "", "ok")):
            self.assertEqual(self.run_autostart(), 0)
        self.assertIn("runtime is not ready", self.log.read_text(encoding="utf-8"))

    def test_manual_stop_during_retries_is_respected(self):
        # «Остановить» в панели во время пауз автозапуска: следующая попытка не должна запускать сервер
        flag = Path(self.temp.name) / "manual_stop.flag"

        def first_attempt(**_kw):
            flag.write_text("manual_stop", encoding="utf-8")
            return (False, "ERR_SERVER_CRASHED", "crash", "boom")

        with mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process", side_effect=first_attempt) as start:
            self.assertEqual(self.run_autostart(), 0)
        self.assertEqual(start.call_count, 1)
        self.assertIn("stopped manually", self.log.read_text(encoding="utf-8"))

    def test_old_manual_stop_flag_does_not_block_login_autostart(self):
        flag = Path(self.temp.name) / "manual_stop.flag"
        flag.write_text("manual_stop", encoding="utf-8")
        old = time.time() - 3600
        os.utime(flag, (old, old))
        with mock.patch.object(ms._panel, "is_server_running", return_value=False), \
                mock.patch.object(ms, "start_server_process", return_value=(True, "", "", "ok")) as start:
            self.assertEqual(self.run_autostart(), 0)
        start.assert_called_once()

    def test_start_server_bat_uses_autostart(self):
        bat = (Path(ms.BASE_DIR) / "start_server.bat").read_text(encoding="utf-8")
        # Цикл повторов — в фоновом pythonw.exe: окно консоли задания не висит минутами при входе
        self.assertIn('start "" "runtime\\pythonw.exe" -E -s "scripts\\manage_server.py" autostart', bat)
        self.assertIn("exit /b 0", bat)


class OwnershipTests(unittest.TestCase):
    """kill_processes_by_name("server.py") трогает только сервер ЭТОЙ установки."""

    def fake(self, cwd, *args, name="pythonw.exe", env=None, pid=4242):
        proc = mock.Mock()
        proc.pid = pid
        proc.name.return_value = name
        proc.cmdline.return_value = [name, *args]
        proc.cwd.return_value = str(cwd)
        proc.environ.return_value = env or {}
        proc.info = {"pid": pid, "name": name, "cmdline": [name, *args]}
        return proc

    def test_other_copy_and_test_servers_are_not_ours(self):
        own = panel.BASE_DIR / "server.py"
        with tempfile.TemporaryDirectory() as other, mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("PC_CONTROL_DATA_DIR", None)
            other_copy = Path(other) / "PC Control"
            other_copy.mkdir()
            (other_copy / "server.py").write_text("")
            foreign = [
                self.fake(other_copy, "-E", "-s", "server.py"),                       # другая копия, относительный путь
                self.fake(panel.BASE_DIR, "-E", "-s", str(other_copy / "server.py")),  # другая копия, абсолютный путь
                self.fake(other_copy, "tool.py", str(own)),                           # наш путь лишь как аргумент
                self.fake(panel.BASE_DIR, str(own), env={"PC_CONTROL_DATA_DIR": other}),  # изолированный тестовый сервер
                self.fake(panel.BASE_DIR, "server.py", name="node.exe"),              # не Python
            ]
            for proc in foreign:
                self.assertFalse(panel.process_runs_own_script(proc, (own,)), proc.cmdline.return_value)
            ours = [self.fake(panel.BASE_DIR, "-E", "-s", str(own)),
                    self.fake(panel.BASE_DIR, "-E", "-s", "server.py"),
                    self.fake(panel.BASE_DIR / "scripts", "-E", "-s", str(own).upper())]
            for proc in ours:
                self.assertTrue(panel.process_runs_own_script(proc, (own,)), proc.cmdline.return_value)

            procs = foreign + [self.fake(panel.BASE_DIR, "-E", "-s", str(own), pid=777)]
            for i, p in enumerate(foreign):
                p.pid = p.info["pid"] = 100 + i
            with mock.patch("psutil.process_iter", return_value=procs), \
                    mock.patch("psutil.Process", side_effect=lambda pid: next(p for p in procs if p.pid == pid)), \
                    mock.patch.object(panel.subprocess, "run") as run, \
                    mock.patch.object(panel.platform, "system", return_value="Windows"):
                panel.kill_processes_by_name("server.py")
            killed = [c.args[0][2] for c in run.call_args_list]
            self.assertEqual(killed, ["777"])


class FirewallVerdictTests(unittest.TestCase):
    BASE = Path(r"C:\PCC")
    QUERY_USER_TCP = (r"v2.10|Action=Allow|Active=TRUE|Dir=In|Protocol=6|Profile=Private|Profile=Public|"
                      r"App=C:\pcc\runtime\pythonw.exe|Name=pythonw.exe|Desc=pythonw.exe|Defer=User|")

    def test_windows_created_allow_rule_counts_on_public_network(self):
        # Сеть «Общедоступная», правила порта нет, но Windows сама создала разрешение для pythonw.exe.
        self.assertTrue(fw.firewall_rule_allows_server_program(self.QUERY_USER_TCP, self.BASE, 5000, frozenset({"Public"})))

    def test_private_only_allow_rule_does_not_count_on_public_network(self):
        rule = self.QUERY_USER_TCP.replace("Profile=Public|", "")
        self.assertFalse(fw.firewall_rule_allows_server_program(rule, self.BASE, 5000, frozenset({"Public"})))
        self.assertTrue(fw.firewall_rule_allows_server_program(rule, self.BASE, 5000, frozenset({"Private"})))

    def test_udp_or_inactive_or_other_program_rules_do_not_count(self):
        self.assertFalse(fw.firewall_rule_allows_server_program(self.QUERY_USER_TCP.replace("Protocol=6", "Protocol=17"),
                                                               self.BASE, 5000, frozenset({"Public"})))
        self.assertFalse(fw.firewall_rule_allows_server_program(self.QUERY_USER_TCP.replace("Active=TRUE", "Active=FALSE"),
                                                               self.BASE, 5000, frozenset({"Public"})))
        self.assertFalse(fw.firewall_rule_allows_server_program(self.QUERY_USER_TCP.replace(r"C:\pcc", r"C:\other"),
                                                               self.BASE, 5000, frozenset({"Public"})))

    def test_port_limited_program_rule(self):
        rule = self.QUERY_USER_TCP.replace("Protocol=6|", "Protocol=6|LPort=5000-5010|")
        self.assertTrue(fw.firewall_rule_allows_server_program(rule, self.BASE, 5005, frozenset({"Public"})))
        self.assertFalse(fw.firewall_rule_allows_server_program(rule, self.BASE, 6000, frozenset({"Public"})))

    def test_unknown_network_profile_requires_both_private_and_public(self):
        self.assertTrue(fw.firewall_rule_allows_server_program(self.QUERY_USER_TCP, self.BASE, 5000, None))
        rule = self.QUERY_USER_TCP.replace("Profile=Public|", "")
        self.assertFalse(fw.firewall_rule_allows_server_program(rule, self.BASE, 5000, None))

    def test_block_rule_only_matters_for_the_current_profile(self):
        block = self.QUERY_USER_TCP.replace("Action=Allow", "Action=Block").replace("Profile=Private|", "")
        self.assertTrue(fw._block_applies(block, frozenset({"Public"})))
        self.assertFalse(fw._block_applies(block, frozenset({"Private"})))
        self.assertTrue(fw._block_applies(block, None))
        self.assertFalse(fw._block_applies(block.replace("Protocol=6", "Protocol=17"), frozenset({"Public"})))


class TailscaleStatusTests(unittest.TestCase):
    def test_slow_answer_keeps_last_good_status(self):
        from core.launcher import tailscale as ts
        good = subprocess.CompletedProcess([], 0, stdout='{"BackendState":"Running","TailscaleIPs":["100.1.2.3"],"Self":{}}', stderr="")
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as f:
            cli = f.name
        try:
            with mock.patch.object(ts, "_last_good", None), \
                    mock.patch.object(ts.subprocess, "run", side_effect=[good, subprocess.TimeoutExpired("tailscale", 3)]):
                self.assertEqual(ts.read_status(cli)["ip"], "100.1.2.3")
                # таймаут — не «остановлен»: прежний ответ ещё свеж
                self.assertEqual(ts.read_status(cli)["ip"], "100.1.2.3")
            stopped = subprocess.CompletedProcess([], 1, stdout="", stderr="not running")
            with mock.patch.object(ts, "_last_good", None), \
                    mock.patch.object(ts.subprocess, "run", side_effect=[good, stopped]):
                ts.read_status(cli)
                self.assertEqual(ts.read_status(cli)["ip"], "")  # настоящий ответ «не работает»
        finally:
            Path(cli).unlink(missing_ok=True)


class WatchdogTests(unittest.TestCase):
    def load(self):
        import importlib.machinery
        import importlib.util
        path = Path(ms.BASE_DIR) / "scripts" / "watchdog.pyw"
        loader = importlib.machinery.SourceFileLoader("pcc_watchdog_under_test", str(path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_watchdog_gives_slow_server_time_and_never_gives_up_for_good(self):
        wd = self.load()
        self.assertGreaterEqual(wd.STARTUP_GRACE_SEC, 90)
        self.assertGreater(wd.CRASH_LOOP_COOLDOWN_SEC, 0)
        with mock.patch("psutil.process_iter", return_value=[]):
            self.assertIsNone(wd.starting_server_age())


    def test_watchdog_and_panel_share_the_start_lock(self):
        # Панель/autostart запускает сервер — сторож в это время не запускает второй
        wd = self.load()
        self.assertEqual(wd.start_lock_name(), panel.start_lock_name())
        import threading
        held, release = threading.Event(), threading.Event()

        def holder():
            with panel._CrossProcessStartLock(5):
                held.set()
                release.wait(5)

        th = threading.Thread(target=holder)
        th.start()
        try:
            self.assertTrue(held.wait(5))
            self.assertIsNone(wd.try_acquire_start_lock())
            with panel._CrossProcessStartLock(0.2) as other:
                self.assertTrue(other.waited)
                self.assertFalse(other.owned)
        finally:
            release.set()
            th.join(5)
        h = wd.try_acquire_start_lock()
        self.assertTrue(h)
        wd.release_start_lock(h)

    def test_watchdog_does_not_spawn_after_manual_stop_during_cleanup(self):
        wd = self.load()
        with tempfile.TemporaryDirectory() as d:
            flag = Path(d) / "manual_stop.flag"
            flag.write_text("manual_stop", encoding="utf-8")
            with mock.patch.object(wd, "FLAG_MANUAL_STOP", flag), \
                    mock.patch.object(wd, "find_server_pid_on_port", return_value=None), \
                    mock.patch.object(wd, "wait_for_port_free", return_value=True), \
                    mock.patch.object(wd, "log"), \
                    mock.patch.object(wd, "spawn_server") as spawn:
                wd.restart_server()
            spawn.assert_not_called()


class UpdateStatusTests(unittest.TestCase):
    def test_old_completed_update_is_not_shown_forever(self):
        import json
        with tempfile.TemporaryDirectory() as d, mock.patch.object(panel, "LOGS_DIR", Path(d)):
            f = Path(d) / "update_status.json"
            f.write_text(json.dumps({"phase": "complete", "message": "done", "time": time.time() - 3600}), encoding="utf-8")
            self.assertIsNone(panel.get_update_status())
            f.write_text(json.dumps({"phase": "complete", "message": "done", "time": time.time() - 10}), encoding="utf-8")
            self.assertEqual(panel.get_update_status()["phase"], "complete")
            f.write_text(json.dumps({"phase": "failed", "message": "x", "time": time.time() - 86400}), encoding="utf-8")
            self.assertEqual(panel.get_update_status()["phase"], "failed")


if __name__ == "__main__":
    unittest.main()
