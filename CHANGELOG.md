# Changelog

## 2.5.2 — 2026-11-28

First complete release from `newlavi123-source/pc-control`.

- Offline Windows setup and portable ZIP share the same payload, including Python and the Android sources needed by the local APK builders.
- Signed update metadata: Ed25519 verification before checksum, manifest, and package validation.
- Windows DPAPI credential storage and Android Keystore storage, with migration from previous plaintext configuration.
- Browser credentials no longer persist in Web Storage. New installations disable legacy master-password API authentication.
- Published C# and Rust sources, locked build dependencies, isolated regression tests, and Windows CI/build workflows.
- Reworked English and Russian setup guides, build instructions, security documentation, and download links.
- Release hygiene excludes local configuration, signing keys, diagnostics, and personal build paths. Public APK connection defaults are empty.

Passwords are not changed by this release. Existing compatibility settings and paired-device sessions are preserved. Physical-device streaming quality remains dependent on hardware, drivers, and network conditions.
