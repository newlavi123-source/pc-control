"""Sign a release locally; the private key never needs to enter GitHub Actions.

python scripts/sign_release.py --init-key --key <private-key.dpapi>
python scripts/sign_release.py --key <private-key.dpapi> --directory dist
"""
import argparse
import base64
import hashlib
import os
import sys
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.secure_config import _dpapi
from core.release_signature import PUBLIC_KEY_B64, verify_checksums

ASSETS = ('PC-Control-Setup.exe', 'PC_Control_Windows.zip', 'PC_Control.apk', 'release-manifest.json')


def sign_release(directory: Path, key_path: Path):
    key = Ed25519PrivateKey.from_private_bytes(_dpapi(key_path.read_bytes(), decrypt=True))
    if base64.b64encode(key.public_key().public_bytes_raw()).decode() != PUBLIC_KEY_B64:
        raise ValueError('Signing key does not match the public key pinned in the application')
    for name in ASSETS:
        if not (directory / name).is_file():
            raise FileNotFoundError(name)
    lines = []
    for name in ASSETS:
        with (directory / name).open('rb') as asset:
            lines.append(hashlib.file_digest(asset, 'sha256').hexdigest() + '  ' + name)
    raw = ('\n'.join(lines) + '\n').encode('utf-8')
    signature = base64.b64encode(key.sign(raw)) + b'\n'
    verify_checksums(raw, signature)
    (directory / 'SHA256SUMS.txt').write_bytes(raw)
    (directory / 'SHA256SUMS.txt.sig').write_bytes(signature)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', type=Path, required=True)
    parser.add_argument('--init-key', action='store_true')
    parser.add_argument('--directory', type=Path, default=ROOT / 'dist')
    args = parser.parse_args()
    if args.init_key:
        if args.key.resolve().is_relative_to(ROOT):
            parser.error('Keep the publisher private key outside the repository')
        args.key.parent.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        with args.key.open('xb') as output:
            output.write(_dpapi(key.private_bytes_raw()))
        print('Public key (pin in core/release_signature.py): ' + base64.b64encode(key.public_key().public_bytes_raw()).decode())
    else:
        sign_release(args.directory, args.key)
        print('Release checksums signed and verified.')
