"""Build the complete Windows distribution without local settings or signing keys."""
from pathlib import Path
import hashlib
import zipfile
import json
import os
import shutil
import subprocess

BASE_DIR = Path(__file__).resolve().parent.parent
ROOT_FILES = (
    # 2.5.2: unstaller.exe (legacy name of Uninstall.exe) is no longer shipped; full_update.ROOT_FILES keeps it
    "Launcher.exe", "Uninstall.exe", "PC_Control.apk", "version.json", "pc_control.ico", "server.py", "open_app.pyw",
    "requirements.txt", "requirements-runtime.lock", "runtime-source.json", "config.example.json", "README.md", "README.ru.md", "LICENSE",
    "LICENSE-THIRD-PARTY.md",  # QA R-6 step 2: full_update.ROOT_FILES accepts it since 2.5.0
    "launcher.bat", "start_server.bat", "stop_server.bat", "change_password.bat", "uninstall.bat",
)
ADB_FILES = ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties")
SOURCE_EXTENSIONS = {".py", ".pyw", ".cs", ".bat", ".cmd", ".ps1", ".vbs", ".html", ".css", ".js", ".png", ".ico", ".json"}


def check_clean_apk(apk: Path) -> None:
    """Release hygiene: the published APK must be a --clean build. A personal build embeds this PC's
    password / LAN + Tailscale addresses / MAC in assets/pc_defaults.json."""
    try:
        with zipfile.ZipFile(apk) as zf:
            try:
                defaults = json.loads(zf.read("assets/pc_defaults.json").decode("utf-8"))
            except KeyError as exc:
                raise RuntimeError("APK is missing its clean-build defaults") from exc
    except zipfile.BadZipFile as exc:
        raise RuntimeError("PC_Control.apk is not a valid APK") from exc
    if not isinstance(defaults, dict):
        raise RuntimeError("APK defaults must be an object")
    filled = sorted(k for k, v in (defaults or {}).items() if str(v or "").strip())
    if filled:
        raise RuntimeError("PC_Control.apk is a personal build (assets/pc_defaults.json contains "
                           + ", ".join(filled) + "). Rebuild it with: python scripts/build_apk.py --clean")


VC_RUNTIME_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll")


def pe_imports(path) -> list:
    """DLL names imported by a PE file (import + delay-import tables), lower case; [] if not PE."""
    import struct
    data = Path(path).read_bytes()
    if data[:2] != b"MZ":
        return []
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        return []
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    ddir = opt + (112 if magic == 0x20B else 96)
    imp_rva = struct.unpack_from("<I", data, ddir + 8)[0]
    dimp_rva = struct.unpack_from("<I", data, ddir + 13 * 8)[0]
    sections = []
    for i in range(nsec):
        s = opt + optsz + i * 40
        vsz, va, rsz, raw = struct.unpack_from("<IIII", data, s + 8)
        sections.append((va, vsz, raw, rsz))

    def off(rva):
        for va, vsz, raw, rsz in sections:
            if va <= rva < va + max(vsz, rsz):
                return rva - va + raw
        return None

    def name_at(rva):
        o = off(rva)
        return None if o is None else data[o:data.index(b"\0", o)].decode("ascii", "replace").lower()

    names = []
    for table, size, name_pos in ((imp_rva, 20, 12), (dimp_rva, 32, 4)):
        o = off(table) if table else None
        while o is not None and o + size <= len(data):
            name_rva = struct.unpack_from("<I", data, o + name_pos)[0]
            if not name_rva:
                break
            n = name_at(name_rva)
            if n:
                names.append(n)
            o += size
    return names


def vc_runtime_copies(base_dir) -> dict:
    """{'tools/vcruntime140.dll': runtime/vcruntime140.dll, ...} for every VC++ runtime DLL that an
    exe in tools/ imports and that is not already in tools/."""
    base_dir = Path(base_dir)
    needed = set()
    for exe in (base_dir / "tools").glob("*.exe"):
        try:
            needed |= {n for n in pe_imports(exe) if n in VC_RUNTIME_DLLS}
        except Exception:
            continue
    out = {}
    for dll in sorted(needed):
        if (base_dir / "tools" / dll).is_file():
            continue
        src = base_dir / "runtime" / dll
        if not src.is_file():
            raise FileNotFoundError(f"tools\\*.exe import {dll}, but runtime\\{dll} is missing")
        out["tools/" + dll] = src
    return out


def git_tracked_files(base_dir) -> set | None:
    """Paths (posix, relative) of `git ls-files`, or None when base_dir is not a git work tree
    (test fixtures, an extracted ZIP)."""
    base_dir = Path(base_dir)
    try:
        top = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], cwd=base_dir,
                                      stderr=subprocess.DEVNULL, env=dict(os.environ), text=True).strip()
    except Exception:
        return None
    if not top or Path(top).resolve() != base_dir.resolve():
        return None
    out = subprocess.check_output(['git', 'ls-files', '-z'], cwd=base_dir, stderr=subprocess.DEVNULL, env=dict(os.environ))
    return {name for name in out.decode('utf-8', 'replace').split('\0') if name}


def git_state(base_dir) -> tuple[str, str]:
    """(revision, commit date) of the working tree; "-dirty" only with PCCONTROL_ALLOW_DIRTY=1.
    QA A-1 / L-9: a release is packed from the working tree — with uncommitted changes its content is
    NOT HEAD (full_update would call it "the same commit"), so a dirty tree is refused by default."""
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=base_dir, stderr=subprocess.DEVNULL, env=dict(os.environ), text=True).strip()
    except Exception:
        return '', ''
    try:
        dirty = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'],
                                        cwd=base_dir, stderr=subprocess.DEVNULL, env=dict(os.environ), text=True).strip()
    except Exception:
        dirty = ''
    if dirty:
        if os.environ.get('PCCONTROL_ALLOW_DIRTY', '').strip() not in ('1', 'true', 'yes'):
            raise RuntimeError('The git working tree has uncommitted changes: commit them first '
                               '(or set PCCONTROL_ALLOW_DIRTY=1 for a test build marked "-dirty").')
        revision += '-dirty'
    try:
        date = subprocess.check_output(['git', 'log', '-1', '--format=%cI'], cwd=base_dir,
                                       stderr=subprocess.DEVNULL, env=dict(os.environ), text=True).strip()
    except Exception:
        date = ''
    return revision, date


def build_manifest(files: dict, revision: str, commit_date: str):
    """(release-manifest.json bytes, build-info.json text | None). files gets build-info.json added.
    QA L-8 / L2-6: build-info carries the revision (with "-dirty") and the commit date, so the updater
    can tell which build is installed; the build_id (hash over all files, as full_update verifies it)
    is in release-manifest.json, which is installed too."""
    build_info = None
    if revision and commit_date:
        build_info = json.dumps({'commit': revision, 'date': commit_date}, indent=2) + '\n'
        files['build-info.json'] = hashlib.sha256(build_info.encode('utf-8')).hexdigest()
    material = json.dumps({'files': files, 'revision': revision}, sort_keys=True, separators=(',', ':')).encode()
    manifest = {'schema': 1, 'files': files, 'revision': revision, 'build_id': hashlib.sha256(material).hexdigest()}
    return json.dumps(manifest, sort_keys=True, indent=2).encode('utf-8'), build_info

BUILD_ONLY_SCRIPTS = {
    "build_installer.py", "build_native.py", "build_launcher.bat", "package_windows.py",
    "sign_release.py", "release_check.py", "verify_release_consistency.py", "verify_zip.py",
    "run_tests.py", "capture_demo.py",
}


def runtime_file_allowed(path: Path, runtime: Path) -> bool:
    parts = path.relative_to(runtime).parts
    if not path.is_file() or '__pycache__' in parts or path.suffix.lower() in ('.pyc', '.pyo', '.pdb'):
        return False
    # pip-generated entry-point launchers embed their build-machine interpreter path.
    # The application invokes Python modules directly and does not need Scripts/.
    if parts and parts[0].lower() == 'scripts':
        return False
    # comtypes regenerates these per-machine wrappers on demand; never distribute a local cache.
    lower = [p.lower() for p in parts]
    if 'comtypes' in lower:
        i = lower.index('comtypes')
        if lower[i + 1:i + 2] == ['gen'] and path.name != '__init__.py':
            return False
    return True


def package(base_dir=BASE_DIR):
    base_dir = Path(base_dir)
    paths = [base_dir / name for name in ROOT_FILES]
    update_guide = base_dir / 'docs/FULL_PROJECT_UPDATES.ru.md'
    if update_guide.is_file():
        paths.append(update_guide)
    paths.append(base_dir / "tools" / "streamer.exe")
    paths.append(base_dir / "tools" / "media_helper.exe")  # медиаплеер (media_helper_rs)
    # adb для подключения телефона кабелем (core/usb_link.py), с лицензией Apache 2.0 / NOTICE
    paths.extend(base_dir / "tools" / "adb" / name for name in ADB_FILES)
    # Расширение Chrome «PC Control — YouTube Music» — устанавливается вручную из этой папки
    paths.extend(p for p in (base_dir / "chrome_extension").rglob("*")
                 if p.is_file() and p.suffix.lower() in SOURCE_EXTENSIONS | {".md"})
    paths.extend(base_dir / 'runtime' / name for name in ('python.exe', 'pythonw.exe', 'pccontrol-runtime.json'))
    # QA П-10: no debug symbols (*.pdb, ~83 MB) in the release
    paths.extend(p for p in (base_dir / 'runtime').rglob('*')
                 if runtime_file_allowed(p, base_dir / 'runtime'))
    for folder in ("core", "modules", "scripts", "web"):
        paths.extend(p for p in (base_dir / folder).rglob("*")
                     if p.is_file() and p.suffix.lower() in SOURCE_EXTENSIONS
                     and "__pycache__" not in p.parts
                     and p.suffix.lower() != ".cs" and p.name not in BUILD_ONLY_SCRIPTS)
    for folder in ("android_app", "relay_app"):
        app = base_dir / folder
        if (app / "AndroidManifest.xml").is_file():
            paths.append(app / "AndroidManifest.xml")
        for sub in ("src", "res"):
            paths.extend(p for p in (app / sub).rglob("*")
                         if p.is_file() and p.suffix.lower() in {".java", ".xml", ".png"} and p.name != "R.java")
    # QA R-5: in a git checkout everything except the explicit binary list (runtime\) must be a
    # COMMITTED file - git-ignored dev files (Launcher.cs, benchmarks, build scripts, docs/) used to
    # end up in a ZIP whose manifest claimed "revision <HEAD>".
    tracked = git_tracked_files(base_dir)
    if tracked is not None:
        source_dirs = {"core", "modules", "scripts", "web", "chrome_extension", "docs", "android_app", "relay_app"}
        paths = [p for p in paths if p.relative_to(base_dir).parts[0] not in source_dirs
                 or p.relative_to(base_dir).as_posix() in tracked]
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(f"Required release file is missing: {path}")
        if not path.resolve().is_relative_to(base_dir.resolve()):
            raise ValueError(f"Release file escapes project: {path}")
    check_clean_apk(base_dir / "PC_Control.apk")
    # The release ships runtime\ as is: it must contain every package of the lock file
    # (e.g. cheroot, the production HTTP server; without it the server falls back to Werkzeug).
    if (base_dir / 'runtime' / 'Lib' / 'site-packages').is_dir():
        import sys
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from scripts.release_check import runtime_lock_problems
        problems = runtime_lock_problems(base_dir)
        if problems:
            raise RuntimeError('runtime\\ differs from requirements-runtime.lock: ' + '; '.join(problems)
                               + '. Run: python scripts/release_check.py --sync-runtime')
    output_dir = base_dir / "dist"
    output_dir.mkdir(exist_ok=True)
    start_here = (
            "Extract the complete PC_Control folder, then run Launcher.exe.\n"
            "Keep the scripts, core, modules, tools and web folders next to Launcher.exe.\n"
            "Python and all application libraries are included. No system Python or pip installation is needed.\n"
            "Use Network settings and Change password in the launcher; no config.json editing is required.\n"
            "Install PC_Control.apk on Android, then set the PC address and password in the app.\n"
            "\nРаспакуйте папку PC_Control целиком и запустите Launcher.exe.\n"
            "Настройте сеть и пароль через панель. Не переносите Launcher.exe отдельно от остальных файлов.\n"
        )
    files = {path.relative_to(base_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(set(paths))}
    # QA П-1: streamer.exe / media_helper.exe import the VC++ runtime (VCRUNTIME140.dll), which a
    # clean Windows does not have; the copy next to python.exe is not on their DLL search path.
    copies = vc_runtime_copies(base_dir)
    for arcname, source in copies.items():
        files[arcname] = hashlib.sha256(source.read_bytes()).hexdigest()
    files['START_HERE.txt'] = hashlib.sha256(start_here.encode('utf-8')).hexdigest()
    revision, commit_date = git_state(base_dir)
    manifest_bytes, build_info = build_manifest(files, revision, commit_date)
    (output_dir / 'release-manifest.json').write_bytes(manifest_bytes)
    archive = output_dir / "PC_Control_Windows.zip"
    temp_archive = output_dir / "PC_Control_Windows.zip.tmp"
    with zipfile.ZipFile(temp_archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('PC_Control/release-manifest.json', manifest_bytes)
        for path in sorted(set(paths)):
            zf.write(path, "PC_Control/" + path.relative_to(base_dir).as_posix())
        for arcname, source in sorted(copies.items()):
            zf.write(source, "PC_Control/" + arcname)
        zf.writestr("PC_Control/launch_presets.json", "[]\n")
        zf.writestr("PC_Control/START_HERE.txt", start_here)
        if build_info:
            zf.writestr("PC_Control/build-info.json", build_info)
    with zipfile.ZipFile(temp_archive) as zf:
        if zf.testzip() is not None:
            raise ValueError("Release archive failed CRC verification")
        for name, expected in files.items():
            with zf.open('PC_Control/' + name) as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            if actual != expected:
                raise ValueError(f'Source changed during packaging: {name}. Rebuild the archive.')
    temp_archive.replace(archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    print(f"Created {archive} ({archive.stat().st_size} bytes)")

    portable_archive = output_dir / "PC-Control-Portable.zip"
    shutil.copy2(archive, portable_archive)
    p_digest = hashlib.sha256(portable_archive.read_bytes()).hexdigest()
    portable_archive.with_suffix(".zip.sha256").write_text(f"{p_digest}  {portable_archive.name}\n", encoding="utf-8")
    print(f"Created {portable_archive} ({portable_archive.stat().st_size} bytes)")
    return portable_archive


if __name__ == "__main__":
    import sys
    # Optional pre-release check (plan 5.7): --check or PCCONTROL_RELEASE_CHECK=1 runs
    # scripts/release_check.py first (git clean, versions, clean APK, runtime vs lock, tests).
    if "--check" in sys.argv or os.environ.get("PCCONTROL_RELEASE_CHECK", "").strip() in ("1", "true", "yes"):
        sys.path.insert(0, str(BASE_DIR))
        from scripts import release_check
        if release_check.run(BASE_DIR, skip_tests="--skip-tests" in sys.argv).failures:
            sys.exit("Release check failed - nothing was packaged.")
    package()
