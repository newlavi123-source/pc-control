# Building PC Control

Use Windows 10/11 x64. End users should download the [complete release](https://github.com/newlavi123-source/pc-control/releases/latest); a source checkout is intended for development.

## Development and tests

Install Python 3.12, Git, and a JDK 17 (set `JAVA_HOME` for JVM tests):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes --only-binary=:all: -r requirements-runtime.lock
.\.venv\Scripts\python.exe -m pip install pytest==9.2.0
.\.venv\Scripts\python.exe scripts/run_tests.py
```

Tests create a temporary data directory, a separate server password, and a free local port. Input and power operations use test mode. The default run excludes physical input, stress, and installer tests. JVM tests need Java; browser tests need Chrome or Edge. GitHub Actions runs the same regression entry point on Windows and excludes physical desktop capture tests on hosted runners.

Do not point tests at a normal installation. Hardware behavior still needs checks on real PCs and Android devices; a green CI run is not a claim that every driver or phone works.

## Windows binaries

`scripts/Launcher.cs`, `scripts/Uninstall.cs`, and `scripts/Installer.cs` are the sources for the Windows launcher, uninstaller, and setup program. They compile with the .NET Framework C# compiler included with supported Windows versions.

Install Rust 1.100.0 using rustup. The MSVC target also needs Visual Studio C++ Build Tools. The GNU target uses MinGW; the build script supplies the DirectX import libraries from the locked windows-rs dependency when needed.

```powershell
python scripts/build_native.py
```

This builds both C# executables and the Rust projects in `media_helper_rs/` and `streamer_rs/`. Cargo uses the checked-in lockfiles. Rust paths are remapped to `/build/` to avoid embedding the builder's Windows profile. `--csharp-only`, `--rust-only`, and `--offline` are available.

## Android

```powershell
python scripts/build_apk.py --clean --bootstrap-sdk
```

The builder can download its portable SDK/JDK. Existing SDKs can be selected with `PC_CONTROL_SDK_DIR`, `ANDROID_HOME`, and `JAVA_HOME`. A public build must use `--clean`: it leaves connection defaults empty. Inspect `assets/pc_defaults.json` inside the APK before publication.

Signing keys and `android_app/keystore.properties` stay local. Preserve the original Android signing key to allow upgrades without uninstalling. `PC_CONTROL_KEYSTORE_PASS` supplies the keystore password without putting it on the command line. CI generates a disposable key; its APK artifact is for compilation checks and is **not** the public release APK.

The optional relay is built by `scripts/build_relay_apk.py`. Personalized builds can embed credentials and must never be published.

## Complete release

1. Build the native executables and a clean APK. Run the tests. Review and commit the resulting source and binaries.
2. Run `python scripts/build_runtime.py` to fetch the pinned Python archive, verify its hash, and install hashed dependencies. This creates the ignored `runtime/` folder.
3. Run `python scripts/build_installer.py --out dist/PC-Control-Setup.exe`. This creates the portable ZIP, manifest, and installer from the same payload. A dirty Git tree is rejected.
4. Copy `PC_Control.apk` into `dist/`, then run `python scripts/release_check.py --skip-tests --zip dist/PC_Control_Windows.zip` after the tests have passed.
5. Run the acceptance scripts in `tests/` with an interpreter containing Playwright, Pillow, and zxing-cpp. They use disposable installations. Installer tests require `PC-Control-Setup.exe` in the checkout root.
6. Sign with the existing private release key using `scripts/sign_release.py --directory dist --key <private-key-file>`. Publish the four payload files, `SHA256SUMS.txt`, and `SHA256SUMS.txt.sig` together.

The Ed25519 private release key is stored outside the repository and protected by Windows DPAPI. It is not available to CI. `--init-key` is only for deliberately establishing a new release trust root; changing that key also requires updating the pinned public key and a migration plan. Do not rotate it during a routine build.

The **Build from source** Actions workflow creates CI artifacts without publishing a release. Public release signing remains a separate maintainer operation. There is no claim of byte-for-byte reproducible builds or Windows Authenticode signing.
