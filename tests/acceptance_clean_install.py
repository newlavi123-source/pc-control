"""Real Launcher, QR pairing and browser-cookie acceptance in a disposable ZIP install.

Requires Playwright, Pillow and zxing-cpp in a separate test environment.
No system Python, developer PATH, or real user configuration is used by the app.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.parse
import zipfile

from PIL import Image
from playwright.sync_api import sync_playwright
import zxingcpp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import full_update
from core.secure_config import decode_config


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    (ROOT / 'scratch').mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='Чистая установка ', dir=ROOT / 'scratch'))
    with zipfile.ZipFile(ROOT / 'dist/PC_Control_Windows.zip') as archive:
        archive.extractall(directory)
    app = directory / 'PC_Control'
    assert not (app / 'config.json').exists()
    panel_port, server_port = free_port(), free_port()
    env = dict(os.environ, PATH=os.environ['SystemRoot'] + r'\System32;' + os.environ['SystemRoot'],
               PYTHONHOME=str(directory / 'absent-python'), PYTHONPATH=str(directory / 'absent-packages'),
               PC_CONTROL_PANEL_PORT=str(panel_port), PC_CONTROL_TEST_MODE='1', PC_CONTROL_NO_UPDATE_CHECK='1')
    for key in ('VIRTUAL_ENV', 'PC_REMOTE_TOKEN', 'PC_CONTROL_DATA_DIR'):
        env.pop(key, None)
    url = f'http://127.0.0.1:{panel_port}'

    def launch():
        subprocess.Popen([str(app / 'Launcher.exe'), '--no-browser'], cwd=app, env=env)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url + '/api/identity', timeout=1):
                    return
            except OSError:
                time.sleep(.2)
        raise AssertionError('Fresh launcher did not start')

    try:
        launch()
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.goto(url)
            page.wait_for_function('currentStatus && currentStatus.port')
            assert page.evaluate('currentStatus.python_deps.installed')
            assert page.evaluate('currentStatus.python_deps.interpreter').lower() == str(app / 'runtime/python.exe').lower()
            page.locator('#setupWizard.open').wait_for()
            page.locator('#wizBtnClose').click()
            page.locator('[data-tab=network]').click()
            page.locator('[onclick="openNetworkSettings()"]').first.click()
            page.locator('[name=port]').fill(str(server_port))
            page.locator('#networkModal button[type=submit]').click()
            page.locator('#networkModal').wait_for(state='hidden')
            page.locator('#btnChangePwd').click()
            page.locator('#pwdInput').fill('clean-install-fixture-password')
            page.locator('#btnModalSave').click()
            page.locator('#pwdModal').wait_for(state='hidden')
            raw_config = json.loads((app / 'config.json').read_text('utf-8'))
            assert raw_config['token'].startswith('dpapi:v1:')
            assert raw_config['legacy_password_auth'] is False
            assert decode_config(raw_config)['token'] == 'clean-install-fixture-password'
            page.locator('[data-tab=overview]').click()
            page.locator('#btnToggleServer').click()
            page.wait_for_function('currentStatus.server_running && !lifecyclePending', timeout=60000)
            page.locator('#btnConnectPhoneHero').click()
            page.locator('#phoneModal').wait_for(state='visible')
            page.wait_for_function("document.querySelector('#phoneQr').getAttribute('src')?.includes('/qr')")
            qr = page.request.get(page.locator('#phoneQr').get_attribute('src')).body()
            decoded = zxingcpp.read_barcode(Image.open(io.BytesIO(qr)))
            assert decoded and 'ticket=' in decoded.text and 'token=' not in decoded.text
            phone = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
            remote = phone.new_page()
            remote.goto(decoded.text)
            remote.wait_for_function("getToken().startsWith('pcs1_')")
            assert remote.evaluate("localStorage.getItem('pc_token')") is None
            assert remote.evaluate("sessionStorage.getItem('pc_token')") is None
            cookies = phone.cookies()
            assert any(c['httpOnly'] and c['sameSite'] == 'Strict' for c in cookies)
            remote.reload()
            verified = remote.request.get(urllib.parse.urljoin(remote.url, '/api/auth/verify'))
            assert verified.ok, 'HttpOnly cookie must authenticate after reload'
            with remote.expect_download() as download:
                remote.locator('#apkBanner a[download]').click()
            assert hashlib.sha256(Path(download.value.path()).read_bytes()).digest() == hashlib.sha256((app / 'PC_Control.apk').read_bytes()).digest()
            phone.close()
            full_update.stop_owned(app, os.getpid())
            launch()
            page.reload()
            page.wait_for_function('currentStatus && currentStatus.port')
            assert page.evaluate('currentStatus.port') == server_port
            assert page.evaluate('currentStatus.token') == 'clean-install-fixture-password'
            browser.close()
        checked_env = dict(env)
        checked_env.pop('PYTHONHOME', None)
        checked_env.pop('PYTHONPATH', None)
        subprocess.run([str(app / 'runtime/python.exe'), '-I', '-m', 'pip', 'check'], env=checked_env, check=True)
        print('PASS: fresh bundled launcher, setup, DPAPI, server start, QR ticket, cookie reload, APK download, persisted settings')
    finally:
        full_update.stop_owned(app, os.getpid())


if __name__ == '__main__':
    main()
