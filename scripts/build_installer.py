"""Build the offline Windows installer from the same verified payload as the ZIP."""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
from scripts import package_windows

ROOT_FILES = package_windows.ROOT_FILES
OUT_SETUP_EXE = BASE_DIR / "PC-Control-Setup.exe"


def build_installer(output_path: Path = OUT_SETUP_EXE, bundle_runtime: bool | None = None) -> Path:
    if bundle_runtime is False:
        raise ValueError("Releases require the complete offline runtime; online-only installers are no longer built")
    # No implicit native rebuild here: a release must match the committed files.
    payload = package_windows.package(BASE_DIR)
    csc = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    if not csc.is_file():
        csc = Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe")
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        str(csc), "/nologo", "/optimize+", "/target:winexe",
        f"/win32icon:{BASE_DIR / 'pc_control.ico'}",
        "/r:System.IO.Compression.FileSystem.dll", "/r:System.IO.Compression.dll",
        f"/resource:{payload},PCControlPayload", f"/out:{output_path}",
        str(BASE_DIR / "scripts" / "Installer.cs"),
    ], check=True, cwd=BASE_DIR)
    with output_path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    print(f"Created {output_path.name} ({output_path.stat().st_size} bytes), SHA-256 {digest}")
    return output_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT_SETUP_EXE)
    args = parser.parse_args()
    build_installer(args.out)
