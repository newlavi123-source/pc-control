<p align="center"><img src="web/logo.png" width="96" alt="PC Control logo"></p>

<h1 align="center">PC Control</h1>

<p align="center">
  <strong>Your Windows desktop, controlled from Android.</strong><br>
  Screen and audio streaming, mouse and keyboard, media controls, and Wake-on-LAN.<br>
  Connect over your local network, USB, or Tailscale.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D6" alt="Windows 10 / 11 x64">
  <img src="https://img.shields.io/badge/Android-7.0%2B-3DDC84" alt="Android 7.0 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.ru.md">Русский</a><br>
  <a href="#quick-start">Quick start</a> · <a href="#features">Features</a> · <a href="#connections">Connections</a> · <a href="#privacy-and-security">Security</a> · <a href="#troubleshooting">Troubleshooting</a>
</p>

PC Control turns an Android phone into a remote for a Windows PC. Manage music from the sofa, use your desktop from another room, or connect through your own Tailscale network when away from home. A web remote is included for browsers.

The server runs on your PC. A PC Control account is not required. Tailscale is optional and uses its own account and service.

![PC Control local Windows panel](https://raw.githubusercontent.com/newlavi123-source/pc-control/main/assets/control-panel.png)

[Watch a short panel walkthrough](https://github.com/newlavi123-source/pc-control/blob/main/assets/control-panel-demo.webm). Screenshot and video use synthetic demo settings.

## Features

| | What you can do |
| :--- | :--- |
| **Screen** | View the desktop with H.264 streaming. Select a monitor, resolution, and frame rate. Hardware encoding is used when available, with a software fallback. |
| **Input** | Control the mouse with a touchpad and use an on-screen keyboard with shortcuts. |
| **Audio** | Listen to PC sound or its microphone on your phone, including in the background. Send the phone microphone to the PC; using it as an input in other apps requires a virtual audio cable. |
| **Media** | Control playback, view track information and artwork, select a media source, and adjust per-app volume. An optional Chromium extension connects browser players. |
| **Power** | Shut down, restart, sleep, set a shutdown timer, or wake a supported PC with Wake-on-LAN. |
| **System** | View processes, capture screenshots, switch keyboard layouts, and launch saved apps or links. |

The interfaces support **English, Ukrainian, and Russian**. Streaming quality depends on the PC, phone, network, and graphics drivers.

## Quick start

**Requirements:** Windows 10/11 x64 and Android 7.0 or newer. The installer and portable release include Python and dependencies for offline installation. A source checkout downloads its private runtime on first launch. You do not need to install Python system-wide.

1. **Install on Windows.** Download and run [PC-Control-Setup.exe](https://github.com/newlavi123-source/pc-control/releases/latest/download/PC-Control-Setup.exe). For a portable installation, extract [PC_Control_Windows.zip](https://github.com/newlavi123-source/pc-control/releases/latest/download/PC_Control_Windows.zip) and run `Launcher.exe`. Keep the extracted files together.
2. **Complete setup.** The launcher opens the local control panel at `http://127.0.0.1:5055`. Run its setup wizard and start the server. Firewall changes may require administrator approval.
3. **Install the Android app.** Download [`PC_Control.apk`](https://github.com/newlavi123-source/pc-control/releases/latest/download/PC_Control.apk) on your phone. Android may ask you to allow installation from the browser or file manager you used.
4. **Pair the phone.** In the panel, open **Phone & Relay → Connect phone · QR**. Scan the QR code with your phone and open the link in PC Control. Keep both devices on the same network for the first connection.

To clone instead of downloading a ZIP:

```powershell
git clone https://github.com/newlavi123-source/pc-control.git
cd pc-control
.\Launcher.exe
```

The panel manages the server, connection settings, paired devices, passwords, automatic startup, and updates. The web remote uses the server address shown in the panel, normally on port `5000`.

> Windows may identify the launcher as an unknown publisher because it is not code-signed. Download from this repository and check the source before deciding whether to run it.

## Connections

| Connection | Setup |
| :--- | :--- |
| **Wi-Fi / LAN** | Connect both devices to the same local network. Guest Wi-Fi and client isolation can prevent them from reaching each other. |
| **USB debugging** | Enable Android developer options and USB debugging, connect a data cable, and authorize the PC on the phone. The bundled ADB tools set up the connection. |
| **USB tethering** | Connect a data cable and enable USB tethering in Android settings. |
| **Tailscale** | Install [Tailscale](https://tailscale.com/download) on both devices, join the same network, and configure the PC's Tailscale address in the panel. Router port forwarding is not needed. |

The Android app can choose an available route automatically. USB debugging requires authorization on the phone; a charge-only cable will not work.

## Browser media controls

The optional extension adds browser playback information and controls. Support for artwork, queues, seeking, shuffle, and repeat depends on the site and player.

1. Open `chrome://extensions` or `edge://extensions` on the PC.
2. Enable **Developer mode** and choose **Load unpacked**.
3. Select the [`chrome_extension`](chrome_extension/) folder and reload your media tabs.

The extension connects through a local WebSocket bridge, normally `127.0.0.1:5017`. See its [setup guide](chrome_extension/README.md) for details.

## Wake-on-LAN

Enable Wake-on-LAN in your PC's firmware and network adapter settings, then configure its MAC address in the panel. Whether wake works from sleep or shutdown depends on the hardware and Windows power settings.

For waking the PC from another network, an **always-on device on the home network** can forward the wake packet:

1. In **Phone & Relay**, build the **PcControl Relay** Android app and install it on a spare Android device at home.
2. Complete its background-operation setup, connect it to home Wi-Fi and Tailscale, and start the relay.
3. Enter the relay's address in the PC Control network settings before leaving home.

Building the relay downloads Android build tools and a JDK if needed. Background operation depends on the phone's battery and autostart policies. [`scripts/wol_relay.py`](scripts/wol_relay.py) is also available for an always-on Python host.

## Privacy and security

PC Control gives paired devices access to your desktop, input, audio, and power controls. Use a strong, unique password and pair only devices you trust.

- **Use a trusted LAN, USB, or Tailscale.** The default server uses HTTP; password authentication does not encrypt that connection. Do not expose the server or control panel directly to the public internet. Tailscale provides an encrypted network connection between participating devices.
- **Manage device access.** QR pairing uses short-lived, single-use tickets. Paired clients receive individual session tokens that can be revoked from the panel. Failed password attempts are rate-limited.
- **Protected credential storage.** Windows saves passwords using the current user’s DPAPI key; the Android app uses Android Keystore. The web remote uses HttpOnly cookies for persistence and keeps active tokens in memory. New installations disable direct API access with the master password. Existing installations retain their compatibility setting.
- **Signed updates.** The updater verifies an Ed25519 signature over the release checksums before trusting the package and manifest. This is separate from Windows Authenticode; Windows executables still have no publisher certificate.
- **Keep local files private.** `config.json`, saved presets, logs, listening history, screenshots, and Android signing keys belong to your installation and are excluded from Git. Inspect diagnostic reports before sharing them.
- **Treat personalized APKs as credentials.** APKs built from the panel can include your addresses, MAC address, and password. Do not upload them to a repository or send them to other people. Public APKs must be built with `--clean` and checked before publication.
- **Review optional features.** Automatic Windows sign-in changes the protection of the local Windows session. Enable it only if appropriate for your PC.

Updates, dependency downloads, and optional third-party services make their own network requests. See [third-party notices](LICENSE-THIRD-PARTY.md) for bundled components.

## Troubleshooting

| Problem | What to check |
| :--- | :--- |
| **The phone cannot connect** | Confirm the server is running, rerun the panel's setup checks, check Wi-Fi isolation and firewall permissions, then scan a fresh pairing QR code. |
| **USB is not detected** | Use a data cable, unlock the phone, enable USB debugging, and accept its authorization prompt. |
| **Streaming is slow or unstable** | Lower resolution or frame rate, try USB or a stronger Wi-Fi connection, and update graphics drivers. |
| **Phone microphone is unavailable in PC apps** | Install and configure a virtual audio cable, then select its recording device in the receiving Windows application. |
| **Wake-on-LAN fails** | Check firmware and adapter settings, the configured MAC address, and whether the relay is still running at home. |
| **Android refuses an APK update** | A personalized build can have a different signing key. Back up connection settings before uninstalling the previous app and installing the new one. |

Open an [issue](https://github.com/newlavi123-source/pc-control/issues) with the app version, Windows/Android versions, connection type, and steps to reproduce. Remove passwords, tokens, QR codes, addresses, and personal paths from attachments.

## Project layout

| Path | Purpose |
| :--- | :--- |
| `Launcher.exe`, `launcher.bat` | Open the Windows panel and bootstrap the private runtime. |
| `server.py`, `core/`, `modules/` | HTTP server, authentication, streaming, input, media, and system controls. |
| `web/` | Browser remote and local control panel interface. |
| `android_app/`, `relay_app/` | Native Android sources for the remote and Wake-on-LAN relay. |
| `chrome_extension/` | Browser media integration. |
| `scripts/` | Setup, server lifecycle, updates, and local APK builders. |
| `tools/` | Runtime helpers and bundled ADB tools. |
| `requirements-runtime.lock`, `runtime-source.json` | Pinned runtime dependencies and Python download metadata. |

Source for all first-party executables is included: C# launchers in `scripts/`, Rust helpers in `media_helper_rs/` and `streamer_rs/`, and Java Android apps. Automated tests are in `tests/`. Local backups, reports, build caches, SDK downloads, and user data are excluded.

See [BUILDING.md](https://github.com/newlavi123-source/pc-control/blob/main/BUILDING.md) for builds and tests, [SECURITY.md](https://github.com/newlavi123-source/pc-control/blob/main/SECURITY.md) for the security model and release verification, and [CHANGELOG.md](https://github.com/newlavi123-source/pc-control/blob/main/CHANGELOG.md) for changes.

## License

PC Control is released under the [MIT License](LICENSE). Bundled components retain their own licenses; see [LICENSE-THIRD-PARTY.md](LICENSE-THIRD-PARTY.md).
