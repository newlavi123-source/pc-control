"""Pre-release check (plan 5.7): run before scripts/package_windows.py.

    python scripts/release_check.py               all checks (tests included)
    python scripts/release_check.py --skip-tests  without the pytest run
    python scripts/release_check.py --sync-runtime
        installs the packages of requirements-runtime.lock that are missing in runtime\\
        (pure-Python wheels, --no-deps, into the existing private runtime) and exits

Checks:
  1. git working tree is clean (the release is packed from it).
  2. Version numbers agree: version.json (version / version_tuple / release_tag), core/version.py
     fallback, AndroidManifest.xml + the manifest template in build_apk.py (versionName / versionCode),
     the built PC_Control.apk, AssemblyVersion of Launcher.cs / Uninstall.cs, build-info.json
     (git export-subst placeholder or a real commit), no stale hard-coded app version in
     web/js/i18n.js / PcStrings.java strings.
  3. PC_Control.apk is a --clean build: assets/pc_defaults.json is empty AND no entry of the APK
     contains this PC's password, LAN / VPN / relay IP, MAC, Windows user name or profile path.
  4. runtime\\ contains every package pinned in requirements-runtime.lock (the release ships it).
  5. Automated tests pass (system Python with pytest; installer / uninstall / real input /
     test_batch_* are excluded as in the usual pre-release run).

Exit code 0 = ready to package, 1 = at least one check failed. package_windows.py runs it first when
PCCONTROL_RELEASE_CHECK=1 (or with --check).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
from core.secure_config import decode_config, CredentialStorageError
# installer / uninstaller touch the real system; real_e2e and latency_under_stream move the real mouse
EXCLUDED_TESTS = re.compile(r"^test_batch_|installer|uninstall|real_e2e|latency_under_stream", re.IGNORECASE)


class Report:
    def __init__(self):
        self.failures: list[str] = []
        self.warnings: list[str] = []

    def ok(self, msg):
        print(f"[OK]   {msg}", flush=True)

    def fail(self, msg):
        self.failures.append(msg)
        print(f"[FAIL] {msg}", flush=True)

    def warn(self, msg):
        self.warnings.append(msg)
        print(f"[WARN] {msg}", flush=True)


# ---------------------------------------------------------------- 1. git
def check_git_clean(base: Path, rep: Report):
    try:
        out = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=normal"],
                                      cwd=base, text=True, stderr=subprocess.DEVNULL)
    except Exception as e:
        rep.fail(f"git status failed: {e}")
        return
    lines = [l for l in out.splitlines() if l.strip()]
    if lines:
        shown = "; ".join(lines[:8]) + (" ..." if len(lines) > 8 else "")
        rep.fail(f"git working tree is not clean ({len(lines)} entries): {shown}")
    else:
        rep.ok("git working tree is clean")


# ---------------------------------------------------------------- 2. versions
def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def manifest_versions(text: str) -> tuple[str, int]:
    name = re.search(r'android:versionName="([^"]+)"', text)
    code = re.search(r'android:versionCode="(\d+)"', text)
    return (name.group(1) if name else ""), (int(code.group(1)) if code else -1)


def check_versions(base: Path, rep: Report) -> str:
    try:
        vj = json.loads(_read(base / "version.json"))
    except Exception as e:
        rep.fail(f"version.json unreadable: {e}")
        return ""
    version = str(vj.get("version", ""))
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        rep.fail(f"version.json: bad version {version!r}")
        return version
    parts = [int(x) for x in version.split(".")]
    tup = list(vj.get("version_tuple") or [])
    if tup[:3] != parts:
        rep.fail(f"version.json: version_tuple {tup} does not match {version}")
    if vj.get("release_tag") not in (None, "v" + version):
        rep.fail(f"version.json: release_tag {vj.get('release_tag')!r} != v{version}")
    rep.ok(f"version.json: {version}")

    vp = base / "core" / "version.py"
    if vp.is_file():
        found = set(re.findall(r'"version":\s*"([^"]+)"|get\("version",\s*"([^"]+)"\)', _read(vp)))
        vals = {a or b for a, b in found}
        if vals - {version}:
            rep.fail(f"core/version.py fallback versions {sorted(vals)} != {version}")
        else:
            rep.ok("core/version.py fallback matches")

    man_name, man_code = manifest_versions(_read(base / "android_app" / "AndroidManifest.xml"))
    if man_name != version:
        rep.fail(f"AndroidManifest.xml versionName {man_name!r} != {version}")
    else:
        rep.ok(f"AndroidManifest.xml versionName {man_name}, versionCode {man_code}")
    tpl = base / "scripts" / "build_apk.py"
    if tpl.is_file():
        t_name, t_code = manifest_versions(_read(tpl))
        if (t_name, t_code) != (man_name, man_code):
            rep.fail(f"build_apk.py manifest template {t_name}/{t_code} != AndroidManifest.xml {man_name}/{man_code}")
        else:
            rep.ok("build_apk.py manifest template matches")

    apk = base / "PC_Control.apk"
    if apk.is_file():
        try:
            sys.path.insert(0, str(base))
            from core.apk_info import read_apk_manifest
            info = read_apk_manifest(apk)
            if (info.get("version_name"), int(info.get("version_code", -1))) != (man_name, man_code):
                rep.fail(f"PC_Control.apk is {info.get('version_name')}/{info.get('version_code')}, sources are "
                         f"{man_name}/{man_code}: rebuild it (python scripts/build_apk.py --clean)")
            else:
                rep.ok(f"PC_Control.apk version {man_name}/{man_code}")
        except Exception as e:
            rep.fail(f"PC_Control.apk manifest unreadable: {e}")
    else:
        rep.fail("PC_Control.apk is missing")

    for cs in ("Launcher.cs", "Uninstall.cs", "Installer.cs"):
        p = base / "scripts" / cs
        if not p.is_file():
            rep.warn(f"scripts/{cs} not present (not checked)")
            continue
        text = _read(p)
        vals = set(re.findall(r'Assembly(?:File)?Version\("([^"]+)"\)', text))
        if cs == "Installer.cs":  # install_manifest.json "version" + Apps & features DisplayVersion
            vals |= set(re.findall(r'\\"version\\": \\"([0-9.]+)\\"', text))
            vals |= set(re.findall(r'RegisterUninstall\(target, "([0-9.]+)"', text))
        bad = {v for v in vals if not v.startswith(version)}
        if not vals or bad:
            rep.fail(f"scripts/{cs} AssemblyVersion {sorted(vals)} != {version}")
        else:
            rep.ok(f"scripts/{cs} AssemblyVersion {version}")

    bi = base / "build-info.json"
    try:
        info = json.loads(_read(bi))
        commit = str(info.get("commit", ""))
        if commit == "$Format:%H$":
            rep.ok("build-info.json is the git export-subst placeholder (package_windows.py writes the real one)")
        elif re.fullmatch(r"[0-9a-f]{40}(-dirty)?", commit):
            if commit.endswith("-dirty"):
                rep.fail("build-info.json marks a -dirty build")
            else:
                rep.ok(f"build-info.json commit {commit[:12]}")
        else:
            rep.fail(f"build-info.json: unexpected commit {commit!r}")
    except Exception as e:
        rep.fail(f"build-info.json unreadable: {e}")

    # App version hard-coded in user-visible strings goes stale (QA L-18: banner "v2.1.0").
    for rel in ("web/js/i18n.js", "android_app/src/com/pccontrol/remote/PcStrings.java"):
        p = base / rel
        if not p.is_file():
            continue
        stale = set()
        for line in _read(p).splitlines():
            code = line.split("//", 1)[0] if not line.lstrip().startswith(("'", '"')) else line
            for lit in re.findall(r"'([^']*)'|\"([^\"]*)\"", code):
                s = lit[0] or lit[1]
                # x.y.z alone (not a part of an IPv4 address / range like 192.168.0.x)
                for v in re.findall(r"(?<![\w.])v?(\d+\.\d+\.\d+)(?![\w.])", s):
                    if v != version:
                        stale.add(v)
        if stale:
            rep.fail(f"{rel}: hard-coded versions {sorted(stale)} in strings (current {version})")
        else:
            rep.ok(f"{rel}: no stale version in strings")
    return version


# ---------------------------------------------------------------- 3. APK secrets
def _load_config(base: Path) -> dict:
    for d in (os.environ.get("PC_CONTROL_DATA_DIR"), str(base)):
        if not d:
            continue
        try:
            return decode_config(json.loads(Path(d, "config.json").read_text(encoding="utf-8-sig")))
        except CredentialStorageError:
            raise
        except Exception:
            continue
    return {}


def secret_needles(cfg: dict) -> dict:
    """Name -> list of byte patterns that must not appear in a published APK."""
    needles: dict[str, list[bytes]] = {}

    def add(name, value, min_len=4):
        value = str(value or "").strip()
        if len(value) < min_len:
            return
        forms = {value}
        if name == "mac_address":
            hexes = re.sub(r"[^0-9a-fA-F]", "", value)
            if len(hexes) == 12:
                pairs = [hexes[i:i + 2] for i in range(0, 12, 2)]
                for sep in ("-", ":", ""):
                    forms.add(sep.join(pairs).upper())
                    forms.add(sep.join(pairs).lower())
        pats = needles.setdefault(name, [])
        for f in forms:
            pats.append(f.encode("utf-8"))
            pats.append(f.encode("utf-16-le"))  # resources.arsc strings may be UTF-16

    add("password", cfg.get("token"), 6)
    for key in ("lan_ip", "vpn_ip", "wol_relay_ip"):
        if str(cfg.get(key) or "") not in ("", "127.0.0.1", "0.0.0.0"):
            add(key, cfg.get(key), 7)
    add("mac_address", cfg.get("mac_address"), 12)
    user = os.environ.get("USERNAME") or ""
    if user and user.lower() not in ("user", "admin", "administrator", "public"):
        add("windows_user", user, 4)
    prof = os.environ.get("USERPROFILE") or ""
    if prof:
        add("profile_path", prof, 6)
        add("profile_path", prof.replace("\\", "/"), 6)
        add("profile_path", prof.replace("\\", "\\\\"), 6)
    return needles


def scan_apk(apk: Path, needles: dict) -> list[str]:
    """['<entry>: <secret name>', ...] for every secret found in any APK entry."""
    hits = []
    with zipfile.ZipFile(apk) as zf:
        for item in zf.infolist():
            if item.is_dir():
                continue
            data = zf.read(item)
            low = data.lower()
            for name, pats in needles.items():
                if any((p in data) or (p.lower() in low and name in ("windows_user", "profile_path")) for p in pats):
                    hits.append(f"{item.filename}: {name}")
    return hits


def check_apk_clean(base: Path, rep: Report, cfg: dict | None = None):
    apk = base / "PC_Control.apk"
    if not apk.is_file():
        rep.fail("PC_Control.apk is missing")
        return
    try:
        with zipfile.ZipFile(apk) as zf:
            try:
                defaults = json.loads(zf.read("assets/pc_defaults.json").decode("utf-8"))
            except KeyError:
                defaults = {}
    except zipfile.BadZipFile:
        rep.fail("PC_Control.apk is not a valid APK/zip")
        return
    filled = sorted(k for k, v in (defaults or {}).items() if str(v or "").strip())
    if filled:
        rep.fail("PC_Control.apk is a personal build (assets/pc_defaults.json: " + ", ".join(filled)
                 + "). Rebuild: python scripts/build_apk.py --clean")
    else:
        rep.ok("PC_Control.apk: assets/pc_defaults.json is empty (--clean build)")
    needles = secret_needles(_load_config(base) if cfg is None else cfg)
    if not needles:
        rep.warn("no local config.json / user values to scan the APK for")
        return
    hits = scan_apk(apk, needles)
    if hits:
        rep.fail("PC_Control.apk contains this PC's data: " + "; ".join(hits[:10]))
    else:
        rep.ok("PC_Control.apk: no password / IP / MAC / user path inside (" + ", ".join(sorted(needles)) + ")")


# ---------------------------------------------------------------- 3b. package contents (R-5 / R-6)
PACKAGED_DIRS = ("core", "modules", "scripts", "web", "chrome_extension", "tools", "docs")
GENERATED_ZIP_FILES = {"release-manifest.json", "START_HERE.txt", "build-info.json", "launch_presets.json"}
VC_DLLS_ALLOWED = {"vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll"}


def git_lines(base: Path, *args) -> list[str] | None:
    try:
        out = subprocess.check_output(["git", *args], cwd=base, stderr=subprocess.DEVNULL)
    except Exception:
        return None
    return [l for l in out.decode("utf-8", "replace").replace("\0", "\n").splitlines() if l]


def check_ignored_files(base: Path, rep: Report):
    """QA R-5: git-ignored files inside the packaged folders (they must NOT reach the ZIP)."""
    ignored = git_lines(base, "ls-files", "--others", "--ignored", "--exclude-standard", "--", *PACKAGED_DIRS)
    if ignored is None:
        rep.warn("git ls-files failed: ignored files not checked")
        return
    ignored = [p for p in ignored if "__pycache__" not in p and not p.endswith((".pyc", ".pyo"))]
    if ignored:
        rep.warn(f"{len(ignored)} git-ignored file(s) in packaged folders (package_windows.py skips them): "
                 + ", ".join(ignored[:12]) + (" ..." if len(ignored) > 12 else ""))
    else:
        rep.ok("no git-ignored files in packaged folders")


def check_root_files_updatable(base: Path, rep: Report):
    """QA R-6: every root file of the ZIP must be accepted by full_update (older installs reject
    the whole update otherwise)."""
    try:
        sys.path.insert(0, str(base))
        from scripts import full_update, package_windows
    except Exception as e:
        rep.warn(f"package_windows / full_update not importable: {e}")
        return
    extra = set(package_windows.ROOT_FILES) - set(full_update.ROOT_FILES)
    try:  # the installer payload (build_installer.py) follows the same rule
        from scripts import build_installer
        extra |= set(build_installer.ROOT_FILES) - set(full_update.ROOT_FILES)
    except Exception:
        pass
    missing = [n for n in package_windows.ROOT_FILES if not (base / n).exists()]
    if missing:
        rep.fail("root files of the release are missing: " + ", ".join(sorted(missing)))
    if extra:
        rep.fail("root files the updater would reject: " + ", ".join(sorted(extra)))
    else:
        rep.ok("package ROOT_FILES are a subset of full_update.ROOT_FILES")


def _pe_imports_bytes(data: bytes) -> list:
    import tempfile
    from scripts.package_windows import pe_imports
    with tempfile.NamedTemporaryFile(delete=False, suffix=".exe") as f:
        f.write(data)
    try:
        return pe_imports(f.name)
    finally:
        os.unlink(f.name)


def check_native_tools(base: Path, rep: Report):
    """QA П-1: tools\\*.exe that import the VC++ runtime need the DLL next to them in the release."""
    try:
        sys.path.insert(0, str(base))
        from scripts.package_windows import VC_RUNTIME_DLLS, pe_imports
    except Exception as e:
        rep.warn(f"package_windows not importable: {e}")
        return
    bad = []
    for exe in sorted((base / "tools").glob("*.exe")):
        for dll in pe_imports(exe):
            if dll in VC_RUNTIME_DLLS and not (base / "tools" / dll).is_file() and not (base / "runtime" / dll).is_file():
                bad.append(f"{exe.name} -> {dll}")
    if bad:
        rep.fail("VC++ runtime DLL for tools\\ not available (neither tools\\ nor runtime\\): " + ", ".join(bad))
    else:
        rep.ok("tools\\*.exe: VC++ runtime DLLs are available for packaging")


def check_zip(base: Path, zip_path: Path, rep: Report, cfg: dict | None = None):
    """Release ZIP: only committed files + runtime\\ + generated files; no secrets / user data."""
    if not zip_path.is_file():
        rep.warn(f"{zip_path} not found (ZIP not checked)")
        return
    tracked = set(git_lines(base, "ls-files", "-z") or [])
    needles = secret_needles(_load_config(base) if cfg is None else cfg)
    stray, leaks, forbidden = [], [], []
    with zipfile.ZipFile(zip_path) as zf:
        original = {i.filename.split("/", 1)[-1].lower(): i.filename for i in zf.infolist()}
        names = set(original)
        try:
            from scripts.package_windows import VC_RUNTIME_DLLS
            missing_dll = []
            for n in sorted(names):
                if n.startswith("tools/") and n.endswith(".exe") and n.count("/") == 1:
                    for dll in _pe_imports_bytes(zf.read(original[n])):
                        if dll in VC_RUNTIME_DLLS and "tools/" + dll not in names:
                            missing_dll.append(f"{n} -> {dll}")
            if missing_dll:
                rep.fail("ZIP: tools exe without their VC++ runtime DLL: " + ", ".join(missing_dll))
            else:
                rep.ok("ZIP: tools\\*.exe have their VC++ runtime DLLs")
        except Exception as e:
            rep.warn(f"ZIP PE import check failed: {e}")
        pdbs = [n for n in names if n.endswith(".pdb")]
        if pdbs:
            rep.fail(f"ZIP contains {len(pdbs)} .pdb file(s)")
        for item in zf.infolist():
            if item.is_dir():
                continue
            name = item.filename.split("/", 1)[1] if "/" in item.filename else item.filename
            low = name.lower()
            if low.endswith((".jks", ".keystore")) or low in ("config.json", "android_app/keystore.properties") \
                    or low.startswith("logs/"):
                forbidden.append(name)
            if name.startswith("runtime/"):
                continue  # explicit binary list: the private Python runtime
            if tracked and name not in tracked and name not in GENERATED_ZIP_FILES and not (
                    name.startswith("tools/") and name[6:].lower() in VC_DLLS_ALLOWED):  # copied from runtime\ (P-1)
                stray.append(name)
            data = zf.read(item)
            if name == "PC_Control.apk":
                continue  # scanned entry by entry in check_apk_clean
            dlow = data.lower()
            for key, pats in needles.items():
                if any(p in data or (key in ("windows_user", "profile_path") and p.lower() in dlow) for p in pats):
                    leaks.append(f"{name}: {key}")
    if forbidden:
        rep.fail("ZIP contains user data / keys: " + ", ".join(forbidden[:10]))
    if stray:
        rep.fail(f"ZIP contains {len(stray)} file(s) that are not committed: " + ", ".join(stray[:12]))
    if leaks:
        rep.fail("ZIP contains this PC's data: " + "; ".join(leaks[:10]))
    if not (forbidden or stray or leaks):
        rep.ok(f"{zip_path.name}: only committed files + runtime, no secrets")


# ---------------------------------------------------------------- 4. runtime vs lock
def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_entries(base: Path) -> dict:
    out = {}
    for line in _read(base / "requirements-runtime.lock").splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.match(r"([A-Za-z0-9_.\-]+)==([^\s;\\]+)", line)  # "name==ver \" + --hash lines
        if m:
            out[_norm(m.group(1))] = (m.group(1), m.group(2))
    return out


def lock_blocks(base: Path) -> dict:
    """normalized name -> the full lock entry ("name==ver \\\n    --hash=sha256:...")."""
    out, cur = {}, []
    for line in _read(base / "requirements-runtime.lock").splitlines():
        if line.lstrip().startswith("#") or not line.strip():
            continue
        cur.append(line)
        if not line.rstrip().endswith("\\"):
            block = "\n".join(cur)
            m = re.match(r"([A-Za-z0-9_.\-]+)==", block)
            if m:
                out[_norm(m.group(1))] = block
            cur = []
    return out


def installed_dists(site: Path) -> dict:
    out = {}
    for d in site.glob("*.dist-info"):
        meta = d / "METADATA"
        name = ver = ""
        try:
            for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Name:"):
                    name = line[5:].strip()
                elif line.startswith("Version:"):
                    ver = line[8:].strip()
                if name and ver:
                    break
        except OSError:
            continue
        if name:
            out[_norm(name)] = ver
    return out


def runtime_lock_problems(base: Path) -> list[str] | None:
    """None if runtime\\Lib\\site-packages does not exist, else the list of missing / wrong packages."""
    site = base / "runtime" / "Lib" / "site-packages"
    if not site.is_dir():
        return None
    have = installed_dists(site)
    problems = []
    for key, (name, ver) in lock_entries(base).items():
        got = have.get(key)
        if got is None:
            problems.append(f"{name}=={ver} missing")
        elif got != ver:
            problems.append(f"{name} {got} != {ver}")
    return problems


def check_runtime(base: Path, rep: Report):
    problems = runtime_lock_problems(base)
    if problems is None:
        rep.fail("runtime\\Lib\\site-packages not found (the release ships the private runtime)")
    elif problems:
        rep.fail("runtime\\ differs from requirements-runtime.lock: " + "; ".join(problems)
                 + ". Fix: python scripts/release_check.py --sync-runtime")
    else:
        rep.ok("runtime\\ matches requirements-runtime.lock")


def sync_runtime(base: Path) -> int:
    problems = runtime_lock_problems(base)
    if problems is None:
        print("runtime\\ not found: build it with scripts/build_runtime.py")
        return 1
    lock = lock_entries(base)
    have = installed_dists(base / "runtime" / "Lib" / "site-packages")
    todo = [f"{n}=={v}" for k, (n, v) in lock.items() if have.get(k) != v]
    if not todo:
        print("runtime\\ already matches requirements-runtime.lock")
        return 0
    py = base / "runtime" / "python.exe"
    # the lock pins every wheel by SHA-256: install exactly those (hash-checked) blocks
    import tempfile
    blocks = lock_blocks(base)
    wanted = {k for k, (n, v) in lock.items() if have.get(k) != v}
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(blocks[k] for k in wanted if k in blocks) + "\n")
        req = f.name
    cmd = [str(py), "-I", "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location",
           "--no-cache-dir", "--only-binary=:all:", "--no-deps", "--require-hashes", "-r", req]
    print("Installing into runtime\\: " + " ".join(todo), flush=True)
    try:
        rc = subprocess.call(cmd, cwd=base)
    finally:
        os.unlink(req)
    if rc == 0:
        rc = subprocess.call([str(py), "-I", "-m", "pip", "check"], cwd=base)
    return rc


# ---------------------------------------------------------------- 5. tests
def test_files(base: Path) -> list[str]:
    tests = base / "tests"
    return sorted("tests/" + p.name for p in tests.glob("test_*.py") if not EXCLUDED_TESTS.search(p.name))


def check_tests(base: Path, rep: Report, python: str):
    files = test_files(base)
    if not files:
        rep.fail("no tests found in tests/")
        return
    print(f"Running {len(files)} test files with {python} ...", flush=True)
    proc = subprocess.run([python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *files],
                          cwd=base, text=True, capture_output=True, encoding="utf-8", errors="replace")
    tail = [l for l in proc.stdout.splitlines() if l.strip()][-1:] or ["(no output)"]
    if proc.returncode == 0:
        rep.ok("tests: " + tail[0])
    else:
        failed = [l for l in proc.stdout.splitlines() if l.startswith(("FAILED", "ERROR"))]
        rep.fail("tests: " + tail[0] + ("; " + "; ".join(failed[:10]) if failed else ""))


def run(base: Path = BASE_DIR, skip_tests: bool = False, skip_git: bool = False, python: str | None = None,
        zip_path: Path | None = None) -> Report:
    rep = Report()
    if not skip_git:
        check_git_clean(base, rep)
        check_ignored_files(base, rep)
    check_versions(base, rep)
    check_apk_clean(base, rep)
    check_root_files_updatable(base, rep)
    check_runtime(base, rep)
    check_native_tools(base, rep)
    if zip_path is not None:
        check_zip(base, zip_path, rep)
    if not skip_tests:
        check_tests(base, rep, python or sys.executable)
    print()
    if rep.failures:
        print(f"RELEASE CHECK FAILED: {len(rep.failures)} problem(s).")
    else:
        print("RELEASE CHECK PASSED" + (f" ({len(rep.warnings)} warning(s))" if rep.warnings else "") + ".")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PC Control pre-release check")
    ap.add_argument("--skip-tests", action="store_true", help="do not run pytest")
    ap.add_argument("--skip-git", action="store_true", help="do not require a clean git tree")
    ap.add_argument("--python", default=None, help="Python with pytest for the test run (default: this one)")
    ap.add_argument("--sync-runtime", action="store_true", help="install missing lock packages into runtime\\ and exit")
    ap.add_argument("--zip", default=None, help="also check this release ZIP (default: dist/PC_Control_Windows.zip if present)")
    args = ap.parse_args(argv)
    if args.sync_runtime:
        return sync_runtime(BASE_DIR)
    zp = Path(args.zip) if args.zip else BASE_DIR / "dist" / "PC_Control_Windows.zip"
    rep = run(BASE_DIR, skip_tests=args.skip_tests, skip_git=args.skip_git, python=args.python,
              zip_path=zp if (args.zip or zp.is_file()) else None)
    return 1 if rep.failures else 0


if __name__ == "__main__":
    sys.exit(main())
