import base64
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from core.release_signature import verify_checksums


class ReleaseSignatureTests(unittest.TestCase):
    def test_publisher_signature_and_tamper_rejection(self):
        key = Ed25519PrivateKey.generate()
        public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
        checksums = b'fixture checksum document\n'
        signature = base64.b64encode(key.sign(checksums))
        with patch('core.release_signature.PUBLIC_KEY_B64', public):
            verify_checksums(checksums, signature)
            for data, sig in ((checksums+b'tamper',signature), (checksums,b''), (checksums,b'bad!')):
                with self.assertRaises(ValueError):
                    verify_checksums(data,sig)
            foreign = Ed25519PrivateKey.generate()
            with self.assertRaises(ValueError):
                verify_checksums(checksums,base64.b64encode(foreign.sign(checksums)))
