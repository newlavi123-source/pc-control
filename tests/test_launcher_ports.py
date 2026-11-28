"""
Port settings of the control panel (QA L-14 / L-21).

L-14: 5050 (Wake-on-LAN relay default) was accepted as the server port in "Network settings",
      although _find_free_port treats it as reserved.
L-21: changing the port did not remind that the Windows Firewall rule is bound to the old port.
"""

import re
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent


def _settings(**kw):
    s = {"port": 5000, "relay_port": 5050, "lan_ip": "", "vpn_ip": "", "wol_relay_ip": "", "mac_address": ""}
    s.update(kw)
    return s


class PortValidationTests(unittest.TestCase):
    def setUp(self):
        import scripts.control_panel as cp
        self.cp = cp

    def test_reserved_ports_rejected(self):
        for port in (5050, 5051, 5055, self.cp.CONTROL_PORT, 5017, 5037, 5058, 80, 1023, 1):
            with self.subTest(port=port):
                with self.assertRaises(ValueError) as ctx:
                    self.cp.validate_network_settings(_settings(port=port, relay_port=6000))
                self.assertIn(str(port), str(ctx.exception))

    def test_relay_port_validated(self):
        for relay in (5051, 5055, 5017, 5037, 5058, 443):
            with self.subTest(relay=relay):
                with self.assertRaises(ValueError):
                    self.cp.validate_network_settings(_settings(port=5000, relay_port=relay))
        # 5050 is the relay's own default
        self.assertEqual(self.cp.validate_network_settings(_settings(port=5000, relay_port=5050))["relay_port"], 5050)

    def test_port_equal_to_relay_rejected(self):
        with self.assertRaises(ValueError):
            self.cp.validate_network_settings(_settings(port=6000, relay_port=6000))

    def test_normal_ports_accepted(self):
        for port in (5000, 5052, 8080, 65535):
            with self.subTest(port=port):
                self.assertEqual(self.cp.validate_network_settings(_settings(port=port))["port"], port)

    def test_find_free_port_skips_reserved(self):
        with mock.patch.object(self.cp, "_port_bindable", return_value=True), \
                mock.patch.object(self.cp, "load_config_data", return_value={"relay_port": 5052}):
            self.assertEqual(self.cp._find_free_port(5050), 5053)  # 5050, 5051 reserved, 5052 = relay
            self.assertEqual(self.cp._find_free_port(5055), 5056)


class FirewallReminderTests(unittest.TestCase):
    def test_save_settings_reports_port_change(self):
        src = (BASE / "scripts" / "control_panel.py").read_text(encoding="utf-8")
        self.assertIn('"firewall_update_needed": ports_changed', src)
        self.assertIn('"port_changed": port_changed', src)
        html = (BASE / "web" / "control_panel.html").read_text(encoding="utf-8")
        self.assertEqual(html.count("toast_port_qr:"), 3)

    def test_auto_port_switch_message_mentions_firewall(self):
        src = (BASE / "scripts" / "control_panel.py").read_text(encoding="utf-8")
        i = src.index("port_note = (")
        self.assertIn("брандмауэр", src[i:i + 600].lower())

    def test_panel_shows_firewall_toast_in_all_languages(self):
        html = (BASE / "web" / "control_panel.html").read_text(encoding="utf-8")
        self.assertIn("data.firewall_update_needed", html)
        for lang in ("en", "ru", "uk"):
            m = re.search(r"Object\.assign\(I18N\.%s, \{(?:(?!\}\);).)*?toast_port_fw:" % lang, html, re.S)
            self.assertIsNotNone(m, lang)


class UpdateCheckSwitchTests(unittest.TestCase):
    """QA П-9: no api.github.com call at start in test mode or when switched off."""

    def test_switch(self):
        import scripts.control_panel as cp
        with mock.patch.dict("os.environ", {"PC_CONTROL_TEST_MODE": "1", "PC_CONTROL_NO_UPDATE_CHECK": ""}):
            self.assertFalse(cp.auto_update_check_enabled())
        with mock.patch.dict("os.environ", {"PC_CONTROL_TEST_MODE": "", "PC_CONTROL_NO_UPDATE_CHECK": "1"}):
            self.assertFalse(cp.auto_update_check_enabled())
        with mock.patch.dict("os.environ", {"PC_CONTROL_TEST_MODE": "", "PC_CONTROL_NO_UPDATE_CHECK": ""}):
            with mock.patch.object(cp, "load_config_data", return_value={"auto_update_check": False}):
                self.assertFalse(cp.auto_update_check_enabled())
            with mock.patch.object(cp, "load_config_data", return_value={}):
                self.assertTrue(cp.auto_update_check_enabled())


if __name__ == "__main__":
    unittest.main()
