"""Verify release checksums against a publisher key pinned in the application."""
import base64
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Replaced with the publisher's public key during initial release setup.
PUBLIC_KEY_B64 = "PI+C93JoNckqSWXhQcsSro6Ad3TEP6NlfxA7pkvB6Mo="


def verify_checksums(checksums: bytes, signature: bytes) -> None:
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY_B64, validate=True))
        raw_signature = base64.b64decode(signature.strip(), validate=True)
        key.verify(raw_signature, checksums)
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("Release publisher signature is missing or invalid") from exc
