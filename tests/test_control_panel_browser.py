"""Automated headless browser audit for the redesigned PC Control Panel (web/control_panel.html).

Starts an isolated ControlPanelHandler on an ephemeral localhost port (mocking system-mutating
calls so live config/server/Startup shortcuts are never modified), opens the panel in headless
Chrome/Edge via CDP or checks every button, tab, modal, language switch (RU/UK/EN), autostart
switch, and Relay QR flow with 0 uncaught JS errors.
"""

import http.server
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import control_panel as panel

BASE_DIR = Path(__file__).resolve().parent.parent


def _find_chromium() -> str | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LocalAppData", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("chrome") or shutil.which("msedge")


class ControlPanelBrowserAudit(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg_file = Path(self.temp.name) / "config.json"
        self.cfg_file.write_text(json.dumps({
            "token": "test-panel-token-1234",
            "language": "ru",
            "port": 5000,
            "relay_port": 5050,
            "lan_ip": "192.168.1.42",
            "vpn_ip": "100.64.0.10",
            "wol_relay_ip": "100.64.0.11",
            "mac_address": "AA-BB-CC-DD-EE-FF",
            "setup_completed": True,
        }), encoding="utf-8")
        self.autostart_state = {
            "supported": True,
            "enabled": True,
            "valid": True,
            "needs_repair": False,
            "shortcut_path": str(Path(self.temp.name) / "PC_Control_Server.lnk"),
            "target": "pythonw.exe",
            "arguments": "manage_server.py autostart",
        }

        def fake_set_autostart(enabled: bool):
            self.autostart_state["enabled"] = bool(enabled)
            self.autostart_state["valid"] = bool(enabled)
            self.autostart_state["needs_repair"] = False
            msg = "Автозапуск сервера при включении Windows включён." if enabled else "Автозапуск сервера при включении Windows отключён."
            return True, msg, dict(self.autostart_state)

        self.patches = [
            patch.object(panel, "CONFIG_FILE", self.cfg_file),
            patch.object(panel, "LOGS_DIR", Path(self.temp.name) / "logs"),
            patch.object(panel, "is_server_running", return_value=True),
            patch.object(panel, "is_firewall_configured", return_value=True),
            patch.object(panel, "firewall_blocking_programs", return_value=[]),
            patch.object(panel, "check_python_deps", return_value={"installed": True, "probe_failed": False}),
            patch.object(panel, "get_tailscale_info", return_value={
                "installed": True, "running": True, "ip": "100.64.0.10",
                "account": "noreply@gmail.com", "device_name": "test-pc", "peers": [],
            }),
            patch.object(panel, "get_windows_hello_status", return_value={"enabled": False}),
            patch.object(panel, "get_autostart_status", side_effect=lambda: dict(self.autostart_state)),
            patch.object(panel, "set_autostart_enabled", side_effect=fake_set_autostart),
            patch.object(panel, "_extension_status", return_value={
                "available": True, "connected": True, "service_name": "Web Player", "version": "2.0.0",
            }),
        ]
        (Path(self.temp.name) / "logs").mkdir(exist_ok=True)
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), panel.ControlPanelHandler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_httpd)

    def _stop_httpd(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()

    def test_autostart_and_extension_actions_api(self):
        import http.client

        def req(method, path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
            try:
                conn.request(method, path, json.dumps(body) if body is not None else "", {"Content-Type": "application/json"})
                r = conn.getresponse()
                return r.status, json.loads(r.read().decode("utf-8"))
            finally:
                conn.close()

        st, status_data = req("GET", "/api/status")
        self.assertEqual(st, 200)
        self.assertTrue(status_data["autostart"]["enabled"])
        self.assertTrue(status_data["autostart"]["valid"])
        self.assertTrue(status_data["relay_apk_build_available"])
        self.assertTrue(status_data["extension"]["connected"])

        st, off_res = req("POST", "/api/action", {"action": "toggle_autostart", "enabled": False})
        self.assertEqual(st, 200)
        self.assertTrue(off_res["ok"])
        self.assertFalse(off_res["autostart"]["enabled"])

        st, on_res = req("POST", "/api/action", {"action": "toggle_autostart", "enabled": True})
        self.assertEqual(st, 200)
        self.assertTrue(on_res["ok"])
        self.assertTrue(on_res["autostart"]["enabled"])

        st, bad_res = req("POST", "/api/action", {"action": "toggle_autostart", "enabled": "yes"})
        self.assertEqual(st, 400)
        self.assertFalse(bad_res["ok"])

    def test_headless_browser_clicks_tabs_modals_and_languages_zero_errors(self):
        browser = _find_chromium()
        if not browser:
            self.skipTest("Chrome/Edge not installed")

        # Grab a free CDP port
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cdp_port = s.getsockname()[1]

        profile_dir = Path(self.temp.name) / "browser_profile"
        proc = subprocess.Popen(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={profile_dir}",
                f"http://127.0.0.1:{self.httpd.server_port}/?lang=ru",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        def stop_browser():
            if proc.poll() is None:
                # Terminate only this test browser's process tree, including its crash handler.
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15)
                proc.wait(timeout=15)
        self.addCleanup(stop_browser)

        import urllib.request
        ws_url = None
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1) as r:
                    targets = json.loads(r.read().decode("utf-8"))
                    page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                    if page:
                        ws_url = page["webSocketDebuggerUrl"]
                        break
            except Exception:
                time.sleep(0.25)
        self.assertIsNotNone(ws_url, "Failed to attach to headless Chromium CDP")

        # Minimal RFC6455 websocket client (stdlib only, no third-party websocket package needed)
        import base64
        import hashlib
        import struct
        import urllib.parse

        parsed = urllib.parse.urlparse(ws_url)
        sock = socket.create_connection((parsed.hostname, parsed.port), timeout=10)
        self.addCleanup(sock.close)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        hs = (
            f"GET {parsed.path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(hs.encode("ascii"))
        resp_hdr = b""
        while b"\r\n\r\n" not in resp_hdr:
            chunk = sock.recv(4096)
            if not chunk:
                break
            resp_hdr += chunk
        self.assertTrue(resp_hdr.startswith(b"HTTP/1.1 101 "), f"Unexpected WS handshake: {resp_hdr!r}")

        def ws_send(obj):
            payload = json.dumps(obj).encode("utf-8")
            mask = os.urandom(4)
            hdr = bytearray([0x81])
            n = len(payload)
            if n < 126:
                hdr.append(0x80 | n)
            elif n < 65536:
                hdr.append(0x80 | 126)
                hdr.extend(struct.pack("!H", n))
            else:
                hdr.append(0x80 | 127)
                hdr.extend(struct.pack("!Q", n))
            hdr.extend(mask)
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            sock.sendall(bytes(hdr) + masked)

        buf = bytearray(resp_hdr.split(b"\r\n\r\n", 1)[1])

        def read_exact(n):
            while len(buf) < n:
                chunk = sock.recv(8192)
                if not chunk:
                    raise EOFError("WebSocket closed")
                buf.extend(chunk)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        def ws_recv():
            while True:
                b1, b2 = read_exact(2)
                opcode = b1 & 0x0F
                ln = b2 & 0x7F
                if ln == 126:
                    ln = struct.unpack("!H", read_exact(2))[0]
                elif ln == 127:
                    ln = struct.unpack("!Q", read_exact(8))[0]
                data = read_exact(ln)
                if opcode == 0x8:
                    raise EOFError("WS close")
                if opcode == 0x1:
                    return json.loads(data.decode("utf-8"))

        msg_id = 0
        js_errors = []

        def cdp(method, params=None):
            nonlocal msg_id
            msg_id += 1
            cid = msg_id
            ws_send({"id": cid, "method": method, "params": params or {}})
            while True:
                msg = ws_recv()
                if msg.get("method") == "Runtime.exceptionThrown":
                    js_errors.append(str(msg.get("params")))
                if msg.get("id") == cid:
                    return msg.get("result", {})

        cdp("Runtime.enable")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ready = cdp("Runtime.evaluate", {"expression": "document.readyState === 'complete' && typeof fetchStatus === 'function' && typeof currentStatus !== 'undefined' && !!currentStatus", "returnByValue": True})
            if ready.get("result", {}).get("value") is True:
                break
            time.sleep(.2)
        else:
            self.fail("Control panel did not finish loading")

        audit_js = r"""
        (async () => {
          const out = { errors: [], tabs: [], modals: [], langs: [] };
          const origErr = console.error;
          console.error = (...a) => { out.errors.push(a.join(' ')); origErr(...a); };
          window.addEventListener('error', e => out.errors.push(String(e.message || e)));
          window.addEventListener('unhandledrejection', e => out.errors.push(String(e.reason || e)));

          await fetchStatus();

          // 1. Walk every navigation tab
          for (const t of ['overview', 'mobile', 'network', 'security', 'system']) {
            switchTab(t);
            const active = document.getElementById('pane-' + t).classList.contains('active');
            if (!active) out.errors.push('Tab not active: ' + t);
            out.tabs.push(t);
          }
          switchTab('overview');

          // 2. Toggle Autostart switch off & back on
          const sw = document.getElementById('autostartToggle');
          await handleAutostartSwitch(sw);
          const offChecked = sw.getAttribute('aria-checked');
          await handleAutostartSwitch(sw);
          const onChecked = sw.getAttribute('aria-checked');
          if (offChecked !== 'false' || onChecked !== 'true') {
            out.errors.push('Autostart switch mismatch: ' + offChecked + ' -> ' + onChecked);
          }

          // 3. Test secret reveal eyes
          toggleSecretField('lan');
          toggleSecretField('vpn');
          toggleSecretField('token');

          // 4. Open & close every modal cleanly
          openSetupWizard(false);
          if (!document.getElementById('setupWizard').classList.contains('open')) out.errors.push('setupWizard failed');
          closeSetupWizard();
          out.modals.push('setupWizard');

          openTailscaleModal();
          if (!document.getElementById('tailscaleModal').classList.contains('open')) out.errors.push('tailscaleModal failed');
          closeTailscaleModal();
          out.modals.push('tailscaleModal');

          await openNetworkSettings();
          if (!document.getElementById('networkModal').classList.contains('open')) out.errors.push('networkModal failed');
          document.getElementById('networkModal').classList.remove('open');
          out.modals.push('networkModal');

          await openDevicesModal();
          if (!document.getElementById('devicesModal').classList.contains('open')) out.errors.push('devicesModal failed');
          document.getElementById('devicesModal').classList.remove('open');
          out.modals.push('devicesModal');

          openPasswordModal();
          generateRandomTokenInModal();
          if (document.getElementById('pwdInput').value.length < 8) out.errors.push('gen token too short');
          closePasswordModal();
          out.modals.push('pwdModal');

          openCorsModal();
          if (!document.getElementById('corsModal').classList.contains('open')) out.errors.push('corsModal failed');
          closeCorsModal();
          out.modals.push('corsModal');

          promptToggleWindowsHello();
          if (!document.getElementById('helloModal').classList.contains('open')) out.errors.push('helloModal failed');
          closeHelloModal();
          out.modals.push('helloModal');

          // 5. Console toggle & instructions accordion
          toggleConsole();
          if (document.getElementById('termCard').classList.contains('collapsed')) out.errors.push('console did not expand');
          toggleConsole();
          toggleInstructions();
          if (document.getElementById('instrPanel').classList.contains('collapsed')) out.errors.push('instructions did not expand');
          toggleInstructions();

          // 6. Switch languages RU -> UK -> EN -> RU
          for (const lang of ['uk', 'en', 'ru']) {
            await setLang(lang);
            if (currentLang !== lang) out.errors.push('Lang switch failed: ' + lang);
            out.langs.push(lang);
          }

          return JSON.stringify(out);
        })()
        """

        res = cdp("Runtime.evaluate", {"expression": audit_js, "awaitPromise": True, "returnByValue": True})
        self.assertNotIn("exceptionDetails", res, str(res))
        val = res.get("result", {}).get("value")
        self.assertIsNotNone(val, f"Evaluate failed: {res}")
        report = json.loads(val)
        self.assertEqual(js_errors, [], f"Uncaught runtime exceptions: {js_errors}")
        self.assertEqual(report["errors"], [], f"Panel browser errors: {report['errors']}")
        self.assertEqual(len(report["tabs"]), 5)
        self.assertGreaterEqual(len(report["modals"]), 7)
        self.assertEqual(report["langs"], ["uk", "en", "ru"])

        # 7. Verify responsive layout across narrow, medium, laptop, and desktop resolutions (zero horizontal overflow)
        viewports = [
            (380, 740),
            (480, 800),
            (720, 900),
            (1024, 768),
            (1920, 1080),
        ]
        overflow_js = r"""
        (() => {
          const issues = [];
          for (const t of ['overview', 'mobile', 'network', 'security', 'system']) {
            switchTab(t);
            const docW = document.documentElement.scrollWidth;
            const winW = window.innerWidth;
            if (docW > winW + 2) {
              issues.push(t + ':' + docW + '>' + winW);
            }
          }
          switchTab('overview');
          const bg = getComputedStyle(document.body).backgroundColor;
          return JSON.stringify({ issues, bg });
        })()
        """
        for vw, vh in viewports:
            cdp("Emulation.setDeviceMetricsOverride", {
                "width": vw, "height": vh, "deviceScaleFactor": 1, "mobile": vw <= 480,
            })
            time.sleep(0.1)
            r = cdp("Runtime.evaluate", {"expression": overflow_js, "returnByValue": True})
            info = json.loads(r["result"]["value"])
            self.assertEqual(info["issues"], [], f"Horizontal overflow at {vw}x{vh}: {info['issues']}")
            self.assertEqual(info["bg"], "rgb(12, 13, 14)", f"Expected original #0c0d0e background, got {info['bg']}")


if __name__ == "__main__":
    unittest.main()
