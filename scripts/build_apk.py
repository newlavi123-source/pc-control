"""
PC Control - Standalone Android App Builder (PC_Control.apk).
Uses portable Android SDK (aapt2, d8, zipalign, apksigner) and OpenJDK 17
from .android_sdk directory to build the signed, fully native PC Control app
(framework views only, no WebView; build-time connection defaults go to assets/pc_defaults.json).
"""

import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from PIL import Image, ImageDraw

# Вывод сборщика всегда UTF-8. Раньше на ПК с кодовой страницей cp1252 (английская система с
# русским интерфейсом) print() пути с кириллицей («...\OneDrive\Рабочий стол\...») падал с
# UnicodeEncodeError уже ПОСЛЕ сборки — панель показывала «Ошибка сборки APK».
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
from core.secure_config import decode_config


def _path_is_plain_ascii(p: Path) -> bool:
    s = str(p)
    try:
        s.encode("ascii")
    except UnicodeEncodeError:
        return False
    return " " not in s and "onedrive" not in s.lower()


def _default_sdk_dir() -> Path:
    """Где хранить портативный Android SDK + JDK (~600 МБ после распаковки).
    Раньше — в папке программы (.android_sdk). Если программа лежит на рабочем столе в OneDrive
    с кириллицей в пути, JDK/aapt2 запускались из такого пути (Java не работает с символами вне
    системной кодовой страницы), а OneDrive синхронизировал и блокировал тысячи файлов SDK.
    Теперь общий кэш вне папки программы с простым ASCII-путём; уже скачанный .android_sdk
    в папке программы продолжает использоваться."""
    env_sdk = os.environ.get("PC_CONTROL_SDK_DIR", "").strip()
    if env_sdk:
        return Path(env_sdk).resolve()
    legacy = BASE_DIR / ".android_sdk"
    if legacy.is_dir() and any(legacy.glob("jdk/**/bin/javac.exe")):
        return legacy
    candidates = []
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "PCControl" / "android_sdk")
    candidates.append(Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "PCControl" / "android_sdk")
    for cand in candidates:
        if _path_is_plain_ascii(cand):
            return cand
    return candidates[0] if candidates else legacy


DEFAULT_SDK_DIR = _default_sdk_dir()
SDK_DIR = DEFAULT_SDK_DIR
APP_DIR = BASE_DIR / "android_app"
OUT_APK = BASE_DIR / "PC_Control.apk"

PORTABLE_SDK_URLS = {
    "build-tools": "https://dl.google.com/android/repository/build-tools_r34-windows.zip",
    "platform": "https://dl.google.com/android/repository/platform-34-ext7_r03.zip",
    "jdk": "https://aka.ms/download-jdk/microsoft-jdk-17-windows-x64.zip",
}

REQUIRED_TOOL_PATTERNS = {
    "aapt2": "build-tools/**/aapt2.exe",
    "zipalign": "build-tools/**/zipalign.exe",
    "d8_jar": "build-tools/**/lib/d8.jar",
    "apksigner_jar": "build-tools/**/lib/apksigner.jar",
    "android_jar": "platform/**/android.jar",
    "javac": "jdk/**/bin/javac.exe",
    "java": "jdk/**/bin/java.exe",
    "keytool": "jdk/**/bin/keytool.exe",
}


KEYSTORE_PROPERTIES = APP_DIR / "keystore.properties"


def keystore_password(keystore_exists: bool) -> str:
    """PC_CONTROL_KEYSTORE_PASS, else storePassword= from android_app/keystore.properties (git-ignored).
    A NEW keystore gets a random password saved there. Keystores made before 2.4.4 used the old built-in
    password: it is used only for such an existing keystore without a properties file."""
    env = os.environ.get("PC_CONTROL_KEYSTORE_PASS", "").strip()
    if env:
        return env
    try:
        for line in KEYSTORE_PROPERTIES.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "storePassword" and value.strip():
                return value.strip()
    except OSError:
        pass
    if keystore_exists:
        return "pccontrol" + "123"  # legacy keystore (local only, never published)
    import secrets as _secrets
    pwd = _secrets.token_urlsafe(24)
    try:
        KEYSTORE_PROPERTIES.write_text("# PC Control APK signing key password (keep private, git-ignored)\nstorePassword=" + pwd + "\n", encoding="utf-8")
    except OSError:
        pass
    return pwd

def _get_shared_sdk_candidates() -> list[Path]:
    """Возвращает дополнительные локальные пути поиска портативного SDK (кэш в AppData или соседние директории)."""
    candidates: list[Path] = []
    env_sdk = os.environ.get("PC_CONTROL_SDK_DIR", "").strip()
    if env_sdk and Path(env_sdk).is_dir():
        candidates.append(Path(env_sdk).resolve())
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "PCControl" / "android_sdk")
    try:
        cur = BASE_DIR
        for _ in range(4):
            cur = cur.parent
            cand = cur / ".android_sdk"
            if cand != SDK_DIR and cand.is_dir():
                candidates.append(cand.resolve())
    except Exception:
        pass
    return candidates


def _find_first(pattern: str) -> Path:
    if SDK_DIR.exists():
        matches = list(SDK_DIR.glob(pattern))
        if matches:
            return matches[0].resolve()
    # Look in shared portable SDK locations only when SDK_DIR is not overridden by an isolated unit test
    if SDK_DIR == DEFAULT_SDK_DIR:
        for cand_dir in _get_shared_sdk_candidates():
            if cand_dir.exists():
                matches = list(cand_dir.glob(pattern))
                if matches:
                    return matches[0].resolve()
    for env_var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        val = os.environ.get(env_var)
        if val and Path(val).exists():
            # Bundled SDK uses platform/, the standard Android SDK uses platforms/.
            sdk_pattern = pattern.replace("platform/", "platforms/", 1) if pattern.startswith("platform/") else pattern
            matches = list(Path(val).glob(sdk_pattern))
            if matches:
                return matches[0].resolve()
    java_home = os.environ.get("JAVA_HOME")
    if pattern.startswith("jdk/") and java_home:
        candidate = Path(java_home) / "bin" / Path(pattern).name
        if candidate.is_file():
            return candidate.resolve()
    tool_name = Path(pattern).name
    which_path = shutil.which(tool_name) or shutil.which(Path(pattern).stem)
    if which_path:
        return Path(which_path).resolve()
    raise FileNotFoundError(f"Tool not found matching pattern: {pattern}")


def is_sdk_ready() -> tuple[bool, list[str]]:
    """Проверяет доступность всех компонентов Android SDK и JDK 17."""
    missing = []
    for name, pattern in REQUIRED_TOOL_PATTERNS.items():
        try:
            _find_first(pattern)
        except FileNotFoundError:
            missing.append(name)
    return (len(missing) == 0, missing)


def _download_archive(url: str, dest: Path, label: str, attempts: int = 3):
    last_error = None
    for attempt in range(1, attempts + 1):
        print(f"[SDK] Downloading {label} from {url} ..." + (f" (attempt {attempt}/{attempts})" if attempt > 1 else ""), flush=True)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "PCControl-SDK-Bootstrap/1.0"})
            with urllib.request.urlopen(req, timeout=180) as resp, open(dest, "wb") as out_f:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                last_pct = -10
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    if total > 0:
                        pct = int(downloaded * 100 / total)
                        if pct >= last_pct + 20:
                            last_pct = pct
                            print(f"[SDK]   {label}: {pct}% ({downloaded // (1024 * 1024)} MB / {total // (1024 * 1024)} MB)", flush=True)
            if total > 0 and downloaded != total:
                raise IOError(f"incomplete download ({downloaded} of {total} bytes)")
            if not zipfile.is_zipfile(dest):
                raise IOError("downloaded file is not a ZIP archive")
            return
        except Exception as e:
            last_error = e
            print(f"[SDK] Download of {label} failed: {e}", flush=True)
    raise RuntimeError(f"Could not download {label}: {last_error}. Check the internet connection and try again.")


def _extract_atomically(zip_path: Path, target_dir: Path, member_filter=None):
    """Распаковка во временную папку рядом и переименование: прерванная распаковка больше не
    оставляет «половину JDK», которую следующая сборка принимала за готовую."""
    partial = target_dir.with_name(target_dir.name + ".partial")
    if partial.exists():
        shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        if member_filter is None:
            zf.extractall(partial)
        else:
            member_filter(zf, partial)
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    os.replace(partial, target_dir)


def ensure_portable_sdk(target_sdk_dir: Path | None = None) -> Path:
    """Автоматически разворачивает портативный Android SDK (build-tools, platform-34) и OpenJDK 17,
    если они отсутствуют на компьютере пользователя."""
    sdk_root = target_sdk_dir or SDK_DIR
    ready, missing = is_sdk_ready()
    if ready:
        return sdk_root

    sdk_root.mkdir(parents=True, exist_ok=True)
    need_build_tools = any(m in missing for m in ("aapt2", "zipalign", "d8_jar", "apksigner_jar"))
    need_platform = "android_jar" in missing
    need_jdk = any(m in missing for m in ("javac", "java", "keytool"))
    print(f"[SDK] Portable Android SDK folder: {sdk_root}", flush=True)

    def _only_android_jar(zf, dest):
        jar_members = [m for m in zf.namelist() if m.endswith("/android.jar") or m == "android.jar"]
        if not jar_members:
            zf.extractall(dest)
            return
        target_jar = dest / "android-34" / "android.jar"
        target_jar.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(jar_members[0]) as src_f, open(target_jar, "wb") as dst_f:
            shutil.copyfileobj(src_f, dst_f)

    with tempfile.TemporaryDirectory(prefix="pccontrol_sdk_dl_", dir=str(_get_ascii_temp_root())) as tmp_dl:
        tmp_path = Path(tmp_dl)
        if need_build_tools:
            bt_zip = tmp_path / "build-tools.zip"
            _download_archive(PORTABLE_SDK_URLS["build-tools"], bt_zip, "Android Build-Tools 34")
            _extract_atomically(bt_zip, sdk_root / "build-tools")
            print("[SDK] Android Build-Tools 34 unpacked.", flush=True)

        if need_platform:
            plat_zip = tmp_path / "platform.zip"
            _download_archive(PORTABLE_SDK_URLS["platform"], plat_zip, "Android Platform 34 (android.jar)")
            _extract_atomically(plat_zip, sdk_root / "platform", _only_android_jar)
            print("[SDK] Android Platform 34 unpacked.", flush=True)

        if need_jdk:
            jdk_zip = tmp_path / "jdk17.zip"
            _download_archive(PORTABLE_SDK_URLS["jdk"], jdk_zip, "Microsoft OpenJDK 17")
            _extract_atomically(jdk_zip, sdk_root / "jdk")
            print("[SDK] OpenJDK 17 unpacked.", flush=True)

    return sdk_root


def _is_ascii_Safe(p: Path) -> bool:
    try:
        str(p).encode("ascii")
        return " " not in str(p)
    except UnicodeEncodeError:
        return False


def _get_ascii_temp_root() -> Path:
    """Возвращает гарантированно ASCII-путь без пробелов для временной сборки aapt2/javac/d8,
    чтобы кириллица или пробелы в пути к проекту/профилю пользователя не ломали утилиты Android SDK."""
    candidates = [
        Path(tempfile.gettempdir()),
        Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "AppData" / "Local" / "Temp",
        Path(os.environ.get("SystemDrive", "C:") + "\\Temp"),
    ]
    for c in candidates:
        try:
            str(c).encode("ascii")
            c.mkdir(parents=True, exist_ok=True)
            return c
        except Exception:
            continue
    return Path(tempfile.gettempdir())


def generate_app_icons(res_dir: Path):
    """Generates official PC Control app icons with stylish PC logo."""
    sizes = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    master_logo = BASE_DIR / "web" / "logo.png"
    if not master_logo.exists():
        master_logo = BASE_DIR / "android_app" / "res" / "logo_master.png"

    src_img = None
    if master_logo.exists():
        try:
            src_img = Image.open(master_logo).convert("RGBA")
        except Exception:
            src_img = None

    for folder, sz in sizes.items():
        d = res_dir / folder
        d.mkdir(parents=True, exist_ok=True)
        if src_img:
            # Scale master logo using Lanczos resampling
            out_img = src_img.resize((sz, sz), Image.Resampling.LANCZOS)
            out_img.save(d / "ic_launcher.png", format="PNG")

            # Round launcher icon with smoothed edges for Android launchers
            scale = 4
            mask = Image.new("L", (sz * scale, sz * scale), 0)
            mask_draw = ImageDraw.Draw(mask)
            mask_draw.ellipse([0, 0, sz * scale - 1, sz * scale - 1], fill=255)
            mask = mask.resize((sz, sz), Image.Resampling.LANCZOS)

            round_img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
            round_img.paste(out_img, (0, 0), mask)
            round_img.save(d / "ic_launcher_round.png", format="PNG")
        else:
            # Fallback PC logo drawing if file not found
            scale = 4
            big = sz * scale
            img = Image.new("RGBA", (big, big), (0, 0, 0, 255))
            out_img = img.resize((sz, sz), Image.Resampling.LANCZOS)
            out_img.save(d / "ic_launcher.png", format="PNG")
            out_img.save(d / "ic_launcher_round.png", format="PNG")


JAVA_BACKGROUND_SERVICE = r"""package com.pccontrol.remote;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

public class BackgroundAudioService extends Service {
    public static final String CHANNEL_ID = "pc_control_bg_channel";
    public static final int NOTIFICATION_ID = 2026;
    public static final String ACTION_START = "com.pccontrol.remote.START_BACKGROUND";
    public static final String ACTION_STOP = "com.pccontrol.remote.STOP_BACKGROUND";

    public static volatile boolean isRunning = false;

    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            stopBackground();
            return START_NOT_STICKY;
        }

        startBackground();
        return START_STICKY;
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                "PC Remote Background Audio",
                NotificationManager.IMPORTANCE_LOW
            );
            channel.setDescription("Keeps PC audio streaming active while screen is off");
            channel.setShowBadge(false);
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.createNotificationChannel(channel);
            }
        }
    }

    private void startBackground() {
        if (isRunning) return;
        isRunning = true;

        Intent tapIntent = new Intent(this, MainActivity.class);
        tapIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int pFlags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
            ? (PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE)
            : PendingIntent.FLAG_UPDATE_CURRENT;
        PendingIntent pTapIntent = PendingIntent.getActivity(this, 0, tapIntent, pFlags);

        Intent stopIntent = new Intent(this, BackgroundAudioService.class);
        stopIntent.setAction(ACTION_STOP);
        PendingIntent pStopIntent = PendingIntent.getService(this, 1, stopIntent, pFlags);

        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }

        builder.setContentTitle("PC Remote Control · Background mode")
               .setContentText("PC audio streaming continues with screen off")
               .setSmallIcon(R.mipmap.ic_launcher)
               .setContentIntent(pTapIntent)
               .setOngoing(true)
               .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Disconnect", pStopIntent);

        Notification notif = builder.build();

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
        } else {
            startForeground(NOTIFICATION_ID, notif);
        }

        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null && wakeLock == null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PCRemoteControl::BgWakeLock");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire();
            }
        } catch (Exception ignored) {}

        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null && wifiLock == null) {
                int mode = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                    ? WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                    : WifiManager.WIFI_MODE_FULL_HIGH_PERF;
                wifiLock = wm.createWifiLock(mode, "PCRemoteControl::BgWifiLock");
                wifiLock.setReferenceCounted(false);
                wifiLock.acquire();
            }
        } catch (Exception ignored) {}

        MainActivity.notifyBackgroundStateChanged(true);
    }

    private void stopBackground() {
        isRunning = false;

        if (wakeLock != null && wakeLock.isHeld()) {
            try { wakeLock.release(); } catch (Exception ignored) {}
            wakeLock = null;
        }

        if (wifiLock != null && wifiLock.isHeld()) {
            try { wifiLock.release(); } catch (Exception ignored) {}
            wifiLock = null;
        }

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE);
            } else {
                stopForeground(true);
            }
        } catch (Exception ignored) {}

        stopSelf();
        MainActivity.notifyBackgroundStateChanged(false);
    }

    @Override
    public void onDestroy() {
        stopBackground();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
"""

ANDROID_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="com.pccontrol.remote"
    android:versionCode="22"
    android:versionName="2.5.2">

    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="34" />

    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
    <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />
    <uses-permission android:name="android.permission.CHANGE_WIFI_MULTICAST_STATE" />
    <uses-permission android:name="android.permission.VIBRATE" />
    <uses-permission android:name="android.permission.MODIFY_AUDIO_SETTINGS" />
    <uses-permission android:name="android.permission.RECORD_AUDIO" />
    <uses-permission android:name="android.permission.WAKE_LOCK" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE_MEDIA_PLAYBACK" />
    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />
    <uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES" />
    <uses-permission android:name="android.permission.WRITE_EXTERNAL_STORAGE" android:maxSdkVersion="29" />

    <application
        android:label="PC Control"
        android:icon="@mipmap/ic_launcher"
        android:roundIcon="@mipmap/ic_launcher_round"
        android:usesCleartextTraffic="true"
        android:hardwareAccelerated="true"
        android:allowBackup="false"
        android:theme="@android:style/Theme.DeviceDefault.NoActionBar">

        <activity
            android:name=".MainActivity"
            android:label="PC Control"
            android:exported="true"
            android:launchMode="singleTop"
            android:configChanges="orientation|screenSize|keyboardHidden|smallestScreenSize|screenLayout">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
            <intent-filter>
                <action android:name="android.intent.action.VIEW" />
                <category android:name="android.intent.category.DEFAULT" />
                <category android:name="android.intent.category.BROWSABLE" />
                <data android:scheme="pccontrol" android:host="connect" />
            </intent-filter>
        </activity>

        <service
            android:name=".BackgroundAudioService"
            android:enabled="true"
            android:exported="false"
            android:foregroundServiceType="mediaPlayback" />

        <receiver
            android:name=".PcApkInstaller$Receiver"
            android:exported="false" />
    </application>
</manifest>
"""


def build(
    bootstrap_sdk: bool = False,
    embed_token: bool = False,
    lan_override: str | None = None,
    mac_override: str | None = None,
    token_override: str | None = None,
):
    try:
        aapt2 = _find_first("build-tools/**/aapt2.exe")
        zipalign = _find_first("build-tools/**/zipalign.exe")
        d8_jar = _find_first("build-tools/**/lib/d8.jar")
        apksigner_jar = _find_first("build-tools/**/lib/apksigner.jar")
        android_jar = _find_first("platform/**/android.jar")
        javac = _find_first("jdk/**/bin/javac.exe")
        java = _find_first("jdk/**/bin/java.exe")
        keytool = _find_first("jdk/**/bin/keytool.exe")
    except FileNotFoundError as e:
        if bootstrap_sdk:
            print("[SDK] Portable Android SDK/JDK not found locally. Starting automatic download...", flush=True)
            ensure_portable_sdk(SDK_DIR)
            aapt2 = _find_first("build-tools/**/aapt2.exe")
            zipalign = _find_first("build-tools/**/zipalign.exe")
            d8_jar = _find_first("build-tools/**/lib/d8.jar")
            apksigner_jar = _find_first("build-tools/**/lib/apksigner.jar")
            android_jar = _find_first("platform/**/android.jar")
            javac = _find_first("jdk/**/bin/javac.exe")
            java = _find_first("jdk/**/bin/java.exe")
            keytool = _find_first("jdk/**/bin/keytool.exe")
        else:
            raise FileNotFoundError(
                f"Cannot rebuild APK: {e}. Install Android build-tools/platforms and JDK 17 "
                "or configure ANDROID_HOME and JAVA_HOME. The existing APK was not rebuilt."
            ) from e

    # android_app contains tracked Java sources. Clean generated output only;
    # never erase user changes to the application when rebuilding from the UI.
    for name in ("classes", "compiled_res", "assets"):
        generated = APP_DIR / name
        if generated.is_dir():
            if generated.resolve().parent != APP_DIR.resolve():
                raise ValueError(f"Build output escapes application directory: {generated}")
            shutil.rmtree(generated)
    APP_DIR.mkdir(parents=True, exist_ok=True)

    res_dir = APP_DIR / "res"
    assets_dir = APP_DIR / "assets"
    src_dir = APP_DIR / "src" / "com" / "pccontrol" / "remote"
    classes_dir = APP_DIR / "classes"
    compiled_res_dir = APP_DIR / "compiled_res"

    for d in (res_dir, assets_dir, src_dir, classes_dir, compiled_res_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. Icons and manifest
    generate_app_icons(res_dir)
    manifest_path = APP_DIR / "AndroidManifest.xml"
    if not manifest_path.exists():
        manifest_path.write_text(ANDROID_MANIFEST, encoding="utf-8")

    # 2. Connection defaults of this PC (LAN / Tailscale / WOL relay / MAC and, on request, the
    #    password) for the native app: assets/pc_defaults.json. The UI itself is native Java code —
    #    no web interface is bundled any more.
    import json as _json
    defaults = {"token": "", "lan": "", "vpn": "", "relay": "", "mac": ""}
    is_clean_build = ("--clean" in sys.argv) and not (embed_token or lan_override or mac_override or token_override)
    should_embed_token = embed_token or bool(token_override) or ("--embed-token" in sys.argv)
    if not is_clean_build:
        try:
            # Config of the installation being built (BASE_DIR) — the panel's "Build APK" runs inside
            # it. Not core.config.load_app_config(): that follows PC_CONTROL_DATA_DIR (test-only
            # isolated data dir), which leaked another server's port into a copied install's APK.
            cfg_file = BASE_DIR / "config.json"
            cfg = {}
            if cfg_file.exists():
                try:
                    cfg = decode_config(_json.loads(cfg_file.read_text(encoding="utf-8-sig"))) or {}
                except ValueError:
                    cfg = {}

            lan_ip = lan_override or str(cfg.get("lan_ip") or "").strip()
            mac_addr = mac_override or str(cfg.get("mac_address") or "").strip()
            if not lan_ip or lan_ip == "127.0.0.1" or not mac_addr:
                try:
                    if str(BASE_DIR) not in sys.path:
                        sys.path.insert(0, str(BASE_DIR))
                    from scripts.network_setup import detect_network
                    net_info = detect_network()
                    if not lan_ip or lan_ip == "127.0.0.1":
                        lan_ip = net_info.get("lan_ip", "")
                    if not mac_addr:
                        mac_addr = net_info.get("mac_address", "")
                except Exception:
                    pass

            port = cfg.get("port", 5000)
            relay_port = cfg.get("relay_port", 5050)
            defaults["token"] = token_override or (str(cfg.get("token") or "").strip() if should_embed_token else "")
            if lan_ip and lan_ip != "127.0.0.1":
                defaults["lan"] = "http://{}:{}".format(lan_ip, port)
            if cfg.get("vpn_ip"):
                defaults["vpn"] = "http://{}:{}".format(cfg["vpn_ip"], port)
            if cfg.get("wol_relay_ip"):
                defaults["relay"] = "http://{}:{}".format(cfg["wol_relay_ip"], relay_port)
            if mac_addr:
                defaults["mac"] = mac_addr
        except Exception:
            pass
    (assets_dir / "pc_defaults.json").write_text(_json.dumps(defaults, ensure_ascii=False), encoding="utf-8")

    # 3. Write Java source files
    if not (src_dir / "MainActivity.java").exists():
        raise FileNotFoundError(f"Native app sources not found: {src_dir / 'MainActivity.java'}")
    for filename, template in (("BackgroundAudioService.java", JAVA_BACKGROUND_SERVICE),):
        source = src_dir / filename
        if not source.exists():
            source.write_text(template, encoding="utf-8")

    # Stage build inside an ASCII-safe temporary directory so aapt2/javac/d8/apksigner
    # work reliably even when the project resides in a folder with Cyrillic characters or spaces.
    ascii_temp_root = _get_ascii_temp_root()
    with tempfile.TemporaryDirectory(prefix="pccontrol_apk_", dir=str(ascii_temp_root)) as stage_str:
        stage_dir = Path(stage_str)
        st_res = stage_dir / "res"
        st_assets = stage_dir / "assets"
        st_src = stage_dir / "src"
        st_classes = stage_dir / "classes"
        st_manifest = stage_dir / "AndroidManifest.xml"

        shutil.copytree(res_dir, st_res)
        shutil.copytree(assets_dir, st_assets)
        shutil.copytree(APP_DIR / "src", st_src)
        shutil.copy2(manifest_path, st_manifest)
        st_classes.mkdir(parents=True, exist_ok=True)

        # If SDK jars are on a non-ASCII path, stage them in the ASCII work dir as well
        st_android_jar = android_jar
        st_d8_jar = d8_jar
        st_apksigner_jar = apksigner_jar
        if not _is_ascii_Safe(android_jar):
            st_android_jar = stage_dir / "android.jar"
            shutil.copy2(android_jar, st_android_jar)
        if not _is_ascii_Safe(d8_jar):
            st_d8_jar = stage_dir / "d8.jar"
            shutil.copy2(d8_jar, st_d8_jar)
        if not _is_ascii_Safe(apksigner_jar):
            st_apksigner_jar = stage_dir / "apksigner.jar"
            shutil.copy2(apksigner_jar, st_apksigner_jar)

        # 4. Compile resources via aapt2
        compiled_flata = stage_dir / "compiled_res.zip"
        subprocess.run(
            [str(aapt2), "compile", "--dir", str(st_res), "-o", str(compiled_flata)],
            check=True,
        )

        # 5. Link resources, manifest and assets into unsigned.apk + generate R.java
        unsigned_apk = stage_dir / "unsigned.apk"
        subprocess.run(
            [
                str(aapt2), "link",
                "-I", str(st_android_jar),
                "--manifest", str(st_manifest),
                "-A", str(st_assets),
                "--java", str(st_src),
                "-o", str(unsigned_apk),
                str(compiled_flata),
            ],
            check=True,
        )

        # 6. Compile Java code into .class files (Java 8 compatibility for d8)
        java_sources = [str(p) for p in st_src.rglob("*.java")]
        subprocess.run(
            [
                str(javac),
                "-source", "1.8",
                "-target", "1.8",
                "-encoding", "UTF-8",
                "-cp", str(st_android_jar),
                "-d", str(st_classes),
                *java_sources,
            ],
            check=True,
        )

        # 7. Build classes.dex via d8.jar
        class_files = [str(p) for p in st_classes.rglob("*.class")]
        subprocess.run(
            [
                str(java), "-cp", str(st_d8_jar),
                "com.android.tools.r8.D8",
                "--lib", str(st_android_jar),
                "--min-api", "24",
                "--output", str(stage_dir),
                *class_files,
            ],
            check=True,
        )

        # 8. Pack classes.dex into unsigned.apk
        dex_path = stage_dir / "classes.dex"
        with zipfile.ZipFile(unsigned_apk, "a", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(dex_path, arcname="classes.dex")

        # 9. Align APK via zipalign (required for Android 11-15)
        aligned_apk = stage_dir / "aligned.apk"
        subprocess.run(
            [str(zipalign), "-f", "-p", "4", str(unsigned_apk), str(aligned_apk)],
            check=True,
        )

        # 10. Generate signing key (if missing) and sign APK (v1 + v2 + v3)
        repo_keystore = SDK_DIR / "pccontrol_release.jks"
        st_keystore = stage_dir / "pccontrol_release.jks"
        # Release hygiene: the keystore password is not in the source / command lines any more —
        # PC_CONTROL_KEYSTORE_PASS or the git-ignored android_app/keystore.properties; passed to keytool /
        # apksigner through the environment (PCC_KS_PASS), not argv.
        os.environ["PCC_KS_PASS"] = keystore_password(repo_keystore.exists())
        if repo_keystore.exists():
            shutil.copy2(repo_keystore, st_keystore)
        else:
            subprocess.run(
                [
                    str(keytool), "-genkeypair",
                    "-v",
                    "-keystore", str(st_keystore),
                    "-alias", "pccontrol",
                    "-keyalg", "RSA",
                    "-keysize", "2048",
                    "-validity", "10000",
                    "-storepass:env", "PCC_KS_PASS",
                    "-keypass:env", "PCC_KS_PASS",
                    "-dname", "CN=PC Control, OU=Remote, O=PCControl, L=City, S=State, C=US",
                ],
                check=True,
            )
            try:
                repo_keystore.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(st_keystore, repo_keystore)
            except Exception:
                pass

        signed_apk = stage_dir / "PC_Control_signed.apk"
        subprocess.run(
            [
                str(java), "-jar", str(st_apksigner_jar),
                "sign",
                "--ks", str(st_keystore),
                "--ks-key-alias", "pccontrol",
                "--ks-pass", "env:PCC_KS_PASS",
                "--key-pass", "env:PCC_KS_PASS",
                "--v1-signing-enabled", "true",
                "--v2-signing-enabled", "true",
                "--v3-signing-enabled", "true",
                "--out", str(signed_apk),
                str(aligned_apk),
            ],
            check=True,
        )

        # 11. Verify signature of the resulting APK
        verify_res = subprocess.run(
            [str(java), "-jar", str(st_apksigner_jar), "verify", "--verbose", str(signed_apk)],
            capture_output=True,
            text=True,
            check=True,
        )
        OUT_APK.parent.mkdir(parents=True, exist_ok=True)
        tmp_apk = OUT_APK.with_name(f".{OUT_APK.name}.{os.getpid()}.tmp")
        try:
            shutil.copy2(signed_apk, tmp_apk)
            import time as _time
            for attempt in range(5):
                try:
                    os.replace(tmp_apk, OUT_APK)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    _time.sleep(0.1)
        finally:
            try:
                tmp_apk.unlink(missing_ok=True)
            except OSError:
                pass

    print("APK successfully built and signed:", OUT_APK, f"({OUT_APK.stat().st_size // 1024} KB)")
    for line in verify_res.stdout.splitlines()[:6]:
        print(" ", line)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="PC Control APK Builder")
    parser.add_argument("--clean", action="store_true", help="Build clean release APK")
    parser.add_argument("--bootstrap-sdk", action="store_true", default=True, help="Download portable SDK if missing")
    parser.add_argument("--no-bootstrap-sdk", dest="bootstrap_sdk", action="store_false")
    parser.add_argument("--embed-token", action="store_true", help="Embed security token")
    parser.add_argument("--token", type=str, default=None, help="Explicit token to embed")
    parser.add_argument("--lan", type=str, default=None, help="Explicit LAN IP to embed")
    parser.add_argument("--mac", type=str, default=None, help="Explicit MAC address to embed")
    args, unknown = parser.parse_known_args()

    try:
        build(
            bootstrap_sdk=args.bootstrap_sdk,
            embed_token=args.embed_token or bool(args.token),
            lan_override=args.lan,
            mac_override=args.mac,
            token_override=args.token,
        )
    except subprocess.CalledProcessError as e:
        tool = Path(str(e.cmd[0])).name if isinstance(e.cmd, (list, tuple)) and e.cmd else "tool"
        print(f"[ERROR] APK build step failed: {tool} exited with code {e.returncode}. See the lines above.", flush=True)
        sys.exit(1)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[ERROR] APK build failed: {type(e).__name__}: {e}", flush=True)
        sys.exit(1)
