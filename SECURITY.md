# Security

PC Control can capture a desktop, send input, access audio, and control power. Use it only with PCs and paired devices you trust.

## Network boundary

The default service uses HTTP. Authentication, DPAPI, and release signatures do not encrypt LAN traffic. Use a trusted local network, authorized USB, or Tailscale. Do not forward the server or local control-panel ports to the public internet. The local panel is intended for loopback access.

QR pairing tickets expire and are single-use. Each client receives a revocable device session. New installations set `legacy_password_auth` to `false`; the password is exchanged through the login endpoint rather than accepted directly by protected API endpoints. Existing configurations keep their compatibility setting so an update does not silently disconnect older clients.

## Credentials and local data

- Windows protects `token` and `relay_token` using DPAPI for the current Windows user when saving configuration. Existing plaintext values remain readable and are migrated on the next save; the password value itself is unchanged. A failed decryption does not silently create a replacement password. Moving encrypted configuration to a different Windows account may require reconfiguration.
- Android protects saved access and route credentials using AES-GCM with an Android Keystore key. Legacy preferences migrate on access. A restored backup without the key requires pairing again. If encrypted storage is unavailable, the main app keeps credentials in memory instead of persisting plaintext.
- The browser persists authentication through HttpOnly, SameSite cookies. Active tokens are held in memory, and legacy Web Storage credentials are removed on page load. Cookies on HTTP cannot provide transport encryption.
- Configuration, saved commands, logs, screenshots, listening history, diagnostics, and signing keys are private local data. `.gitignore` helps prevent accidental commits; it cannot remove secrets from existing history or make a personalized APK safe to share.

Anyone running code as the same Windows user or inside a compromised Android app can still access credentials. Local encryption is protection for stored files, not a defense against a compromised device. Inspect diagnostic exports before sharing.

## Release verification

Each complete release contains `PC-Control-Setup.exe`, `PC_Control_Windows.zip`, `PC_Control.apk`, `release-manifest.json`, `SHA256SUMS.txt`, and `SHA256SUMS.txt.sig`.

The updater verifies an Ed25519 signature over the exact checksum file before trusting its manifest or package hashes. The pinned public key is in [`core/release_signature.py`](core/release_signature.py). It then checks archive paths and file hashes and performs a startup check with rollback on failure. Unsigned or modified releases are refused.

For an independent check, use a trusted checkout and Python with `cryptography` installed:

```powershell
python -c "from pathlib import Path; from core.release_signature import verify_checksums; verify_checksums(Path('dist/SHA256SUMS.txt').read_bytes(), Path('dist/SHA256SUMS.txt.sig').read_bytes()); print('Signature verified')"
Get-FileHash dist/PC-Control-Setup.exe -Algorithm SHA256
```

Compare the file hash with the verified checksum list. Obtaining the verification code and key from the same untrusted download does not establish independent trust. Windows executables are not Authenticode-signed, so Windows may still show an unknown-publisher warning.

## Reporting

Use the repository's [private security advisory form](https://github.com/newlavi123-source/pc-control/security/advisories/new) for a vulnerability. Do not put passwords, pairing QR codes, personalized APKs, or private network details in a public issue. If private reporting is unavailable, open an issue asking for a private contact without including exploit details or secrets.
