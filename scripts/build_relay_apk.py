#!/usr/bin/env python3
"""
Builds and signs PC_Control_Relay.apk ("PcControl Ретранслятор") using the portable Android SDK
in .android_sdk/ (reusing the exact same toolchain and keystore pipeline as scripts/build_apk.py).

Usage:
  python scripts/build_relay_apk.py --bootstrap-sdk --embed-token   # Personalized build with PC MAC/port/token
  python scripts/build_relay_apk.py --clean                         # Clean public build with zero personal data
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core.secure_config import decode_config
from PIL import Image, ImageDraw  # noqa: E402
from scripts import build_apk as main_builder  # noqa: E402

RELAY_DIR = BASE_DIR / "relay_app"
OUTPUT_APK = BASE_DIR / "PC_Control_Relay.apk"


def generate_relay_icons(res_dir: Path) -> None:
    """Generate distinctive PcControl Relay icons (OLED black + PC logo + emerald signal dot) and pc_logo drawable."""
    sizes = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    master_logo = BASE_DIR / "web" / "logo.png"
    src_img = None
    if master_logo.is_file():
        try:
            src_img = Image.open(master_logo).convert("RGBA")
        except Exception:
            src_img = None

    # Embed pc_logo.png in drawable-nodpi so the Relay header matches the main PC Control app logo 1:1
    nodpi_dir = res_dir / "drawable-nodpi"
    nodpi_dir.mkdir(parents=True, exist_ok=True)
    if src_img is not None:
        src_img.save(nodpi_dir / "pc_logo.png", format="PNG")
    else:
        fallback = Image.new("RGBA", (96, 96), (3, 3, 3, 255))
        ImageDraw.Draw(fallback).ellipse([24, 24, 72, 72], fill=(255, 0, 51, 255))
        fallback.save(nodpi_dir / "pc_logo.png", format="PNG")

    for folder, sz in sizes.items():
        d = res_dir / folder
        d.mkdir(parents=True, exist_ok=True)
        canvas = Image.new("RGBA", (sz, sz), (3, 3, 3, 255))
        if src_img is not None:
            resized = src_img.resize((sz, sz), Image.Resampling.LANCZOS)
            canvas.paste(resized, (0, 0), resized)

        # Crisp emerald relay dot in bottom-right corner so Relay is instantly distinguishable from main app
        draw = ImageDraw.Draw(canvas)
        r = max(6, sz // 5)
        cx, cy = sz - r - max(2, sz // 16), sz - r - max(2, sz // 16)
        draw.ellipse([cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2], fill=(3, 3, 3, 255))
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(34, 197, 94, 255))
        inner = max(2, r // 2)
        draw.ellipse([cx - inner, cy - inner, cx + inner, cy + inner], fill=(209, 250, 229, 255))

        canvas.save(d / "ic_launcher.png", format="PNG")

        scale = 4
        mask = Image.new("L", (sz * scale, sz * scale), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, sz * scale - 1, sz * scale - 1], fill=255)
        mask = mask.resize((sz, sz), Image.Resampling.LANCZOS)
        round_img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        round_img.paste(canvas, (0, 0), mask)
        round_img.save(d / "ic_launcher_round.png", format="PNG")


def build(bootstrap_sdk: bool = False, embed_token: bool = False, clean: bool = False) -> Path:
    try:
        aapt2 = main_builder._find_first("build-tools/**/aapt2.exe")
        zipalign = main_builder._find_first("build-tools/**/zipalign.exe")
        d8_jar = main_builder._find_first("build-tools/**/lib/d8.jar")
        apksigner_jar = main_builder._find_first("build-tools/**/lib/apksigner.jar")
        android_jar = main_builder._find_first("platform/**/android.jar")
        javac = main_builder._find_first("jdk/**/bin/javac.exe")
        java = main_builder._find_first("jdk/**/bin/java.exe")
        keytool = main_builder._find_first("jdk/**/bin/keytool.exe")
    except FileNotFoundError as e:
        if bootstrap_sdk:
            print("[RELAY-SDK] Portable Android SDK/JDK not found locally. Starting automatic download...", flush=True)
            main_builder.ensure_portable_sdk(main_builder.SDK_DIR)
            aapt2 = main_builder._find_first("build-tools/**/aapt2.exe")
            zipalign = main_builder._find_first("build-tools/**/zipalign.exe")
            d8_jar = main_builder._find_first("build-tools/**/lib/d8.jar")
            apksigner_jar = main_builder._find_first("build-tools/**/lib/apksigner.jar")
            android_jar = main_builder._find_first("platform/**/android.jar")
            javac = main_builder._find_first("jdk/**/bin/javac.exe")
            java = main_builder._find_first("jdk/**/bin/java.exe")
            keytool = main_builder._find_first("jdk/**/bin/keytool.exe")
        else:
            raise FileNotFoundError(
                f"Cannot build PC_Control_Relay.apk: {e}. Run with --bootstrap-sdk or install Android SDK & JDK 17."
            ) from e

    manifest_path = RELAY_DIR / "AndroidManifest.xml"
    src_root = RELAY_DIR / "src"
    if not manifest_path.is_file() or not (src_root / "com" / "pccontrol" / "relay" / "MainActivity.java").is_file():
        raise FileNotFoundError(f"Relay app sources missing in {RELAY_DIR}")

    defaults = {
        "mac": "",
        "port": 5050,
        "pc_lan_ip": "",
        "token": "",
        "require_token": False,
        "pc_name": "",
    }
    if not clean:
        cfg_file = BASE_DIR / "config.json"
        cfg = {}
        if cfg_file.is_file():
            try:
                cfg = decode_config(json.loads(cfg_file.read_text(encoding="utf-8-sig"))) or {}
            except ValueError:
                cfg = {}
        mac_addr = str(cfg.get("mac_address") or "").strip()
        lan_ip = str(cfg.get("lan_ip") or "").strip()
        if not mac_addr or not lan_ip or lan_ip == "127.0.0.1":
            try:
                from scripts.network_setup import detect_network
                net = detect_network()
                if not mac_addr:
                    mac_addr = str(net.get("mac_address") or "").strip()
                if not lan_ip or lan_ip == "127.0.0.1":
                    lan_ip = str(net.get("lan_ip") or "").strip()
            except Exception:
                pass
        defaults["mac"] = mac_addr
        defaults["port"] = int(cfg.get("relay_port", 5050) or 5050)
        defaults["pc_lan_ip"] = lan_ip if lan_ip != "127.0.0.1" else ""
        defaults["pc_name"] = platform.node() or ""
        if embed_token:
            tok = str(cfg.get("relay_token") or cfg.get("token") or "").strip()
            defaults["token"] = tok
            # Only require token by default if a dedicated relay_token is configured;
            # user can also flip "Требовать пароль" inside the Relay app at any time.
            defaults["require_token"] = bool(str(cfg.get("relay_token") or "").strip())

    ascii_temp_root = main_builder._get_ascii_temp_root()
    with tempfile.TemporaryDirectory(prefix="pccontrol_relay_apk_", dir=str(ascii_temp_root)) as stage_str:
        stage_dir = Path(stage_str)
        st_res = stage_dir / "res"
        st_assets = stage_dir / "assets"
        st_src = stage_dir / "src"
        st_classes = stage_dir / "classes"
        st_manifest = stage_dir / "AndroidManifest.xml"

        st_res.mkdir(parents=True, exist_ok=True)
        st_assets.mkdir(parents=True, exist_ok=True)
        st_classes.mkdir(parents=True, exist_ok=True)

        generate_relay_icons(st_res)
        (st_assets / "relay_defaults.json").write_text(json.dumps(defaults, ensure_ascii=False), encoding="utf-8")
        shutil.copytree(src_root, st_src)
        shutil.copy2(manifest_path, st_manifest)

        st_android_jar = android_jar
        st_d8_jar = d8_jar
        st_apksigner_jar = apksigner_jar
        if not main_builder._is_ascii_Safe(android_jar):
            st_android_jar = stage_dir / "android.jar"
            shutil.copy2(android_jar, st_android_jar)
        if not main_builder._is_ascii_Safe(d8_jar):
            st_d8_jar = stage_dir / "d8.jar"
            shutil.copy2(d8_jar, st_d8_jar)
        if not main_builder._is_ascii_Safe(apksigner_jar):
            st_apksigner_jar = stage_dir / "apksigner.jar"
            shutil.copy2(apksigner_jar, st_apksigner_jar)

        print("[RELAY 1/6] Compiling resources (aapt2)...", flush=True)
        compiled_flata = stage_dir / "compiled_res.zip"
        subprocess.run([str(aapt2), "compile", "--dir", str(st_res), "-o", str(compiled_flata)], check=True)

        print("[RELAY 2/6] Linking resources and manifest...", flush=True)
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

        print("[RELAY 3/6] Compiling Java sources (javac)...", flush=True)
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

        print("[RELAY 4/6] Dexing bytecode (d8)...", flush=True)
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

        with zipfile.ZipFile(unsigned_apk, "a", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(stage_dir / "classes.dex", arcname="classes.dex")

        print("[RELAY 5/6] Aligning APK (zipalign)...", flush=True)
        aligned_apk = stage_dir / "aligned.apk"
        subprocess.run([str(zipalign), "-f", "-p", "4", str(unsigned_apk), str(aligned_apk)], check=True)

        print("[RELAY 6/6] Signing PC_Control_Relay.apk (apksigner)...", flush=True)
        repo_keystore = main_builder.SDK_DIR / "pccontrol_release.jks"
        st_keystore = stage_dir / "pccontrol_release.jks"
        os.environ["PCC_KS_PASS"] = main_builder.keystore_password(repo_keystore.exists())
        if repo_keystore.exists():
            shutil.copy2(repo_keystore, st_keystore)
        else:
            subprocess.run(
                [
                    str(keytool), "-genkeypair", "-v",
                    "-keystore", str(st_keystore),
                    "-alias", "pccontrol",
                    "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                    "-storepass:env", "PCC_KS_PASS",
                    "-keypass:env", "PCC_KS_PASS",
                    "-dname", "CN=PC Control, OU=Remote, O=PCControl, L=City, S=State, C=US",
                ],
                check=True,
            )
            repo_keystore.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(st_keystore, repo_keystore)

        signed_apk = stage_dir / "PC_Control_Relay.apk"
        subprocess.run(
            [
                str(java), "-jar", str(st_apksigner_jar),
                "sign",
                "--ks", str(st_keystore),
                "--ks-key-alias", "pccontrol",
                "--ks-pass", "env:PCC_KS_PASS",
                "--key-pass", "env:PCC_KS_PASS",
                "--out", str(signed_apk),
                str(aligned_apk),
            ],
            check=True,
        )
        subprocess.run([str(java), "-jar", str(st_apksigner_jar), "verify", str(signed_apk)], check=True)

        tmp_out = OUTPUT_APK.with_suffix(".apk.tmp")
        shutil.copy2(signed_apk, tmp_out)
        os.replace(tmp_out, OUTPUT_APK)

    size_kb = OUTPUT_APK.stat().st_size // 1024
    mode_lbl = "clean (no personal data)" if clean else f"personalized (MAC={defaults['mac'] or '-'}, port={defaults['port']})"
    print(f"[OK] Built {OUTPUT_APK.name} ({size_kb} KB) [{mode_lbl}]", flush=True)
    return OUTPUT_APK


def main() -> int:
    clean = "--clean" in sys.argv
    bootstrap = "--bootstrap-sdk" in sys.argv
    embed = "--embed-token" in sys.argv and not clean
    try:
        build(bootstrap_sdk=bootstrap, embed_token=embed, clean=clean)
        return 0
    except Exception as e:
        print(f"[ERROR] {e}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
