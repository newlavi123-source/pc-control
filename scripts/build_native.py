"""Rebuild first-party Windows executables without embedding local profile paths."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

BASE = Path(__file__).resolve().parents[1]


def build_csharp():
    csc = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not csc.is_file():
        csc = csc.parent.parent / "Framework/v4.0.30319/csc.exe"
    for name in ("Launcher", "Uninstall"):
        subprocess.run([str(csc), "/nologo", "/optimize+", "/target:winexe",
                        f"/out:{BASE / (name + '.exe')}", f"/win32icon:{BASE / 'pc_control.ico'}",
                        "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
                        str(BASE / "scripts" / (name + ".cs"))], check=True, cwd=BASE)


def build_rust(offline=False):
    env = dict(os.environ)
    remaps = [str(BASE), str(Path.home())]
    flags = [f'--remap-path-prefix={path}=/build/{name}' for path, name in zip(remaps, ("pc-control", "user"))]
    # CARGO_ENCODED_RUSTFLAGS preserves paths containing spaces.
    env.pop("RUSTFLAGS", None)
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)
    host = subprocess.check_output(["rustc", "-vV"], text=True)
    for project, binary in (("media_helper_rs", "media_helper.exe"), ("streamer_rs", "streamer.exe")):
        manifest = BASE / project / "Cargo.toml"
        extra = ["--offline"] if offline else []
        command = ["cargo", "build", "--release", "--locked", "--manifest-path", str(manifest)] + extra
        if project == "streamer_rs" and "windows-gnu" in host:
            metadata = json.loads(subprocess.check_output(
                ["cargo", "metadata", "--format-version=1", "--filter-platform=x86_64-pc-windows-gnu", "--locked", "--manifest-path", str(manifest)] + extra,
                text=True, env=env))
            pkg = next(p for p in metadata["packages"] if p["name"] == "windows_x86_64_gnu" and p["version"] == "0.52.6")
            library = Path(pkg["manifest_path"]).parent / "lib/libwindows.0.52.0.a"
            native = BASE / "scratch/native-imports"
            native.mkdir(parents=True, exist_ok=True)
            for name in ("libdxgi.a", "libd3d11.a"):
                shutil.copy2(library, native / name)
            command[1] = "rustc"
            command += ["--", "-L", "native=" + str(native)]
        subprocess.run(command, check=True, cwd=BASE, env=env)
        shutil.copy2(BASE / project / "target/release" / binary, BASE / "tools" / binary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csharp-only", action="store_true")
    parser.add_argument("--rust-only", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if not args.rust_only:
        build_csharp()
    if not args.csharp_only:
        build_rust(args.offline)
