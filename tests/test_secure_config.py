"""Credential migration, authenticated storage, and failure behavior."""
import os
import unittest
from unittest.mock import patch
from core.secure_config import CredentialStorageError, PREFIX, decode_config, encode_config


@unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
class SecureConfigTests(unittest.TestCase):
    def test_round_trip_leaves_input_and_nonsecrets_unchanged(self):
        plain = {'token': 'fixture-passphrase-only', 'relay_token': 'fixture-relay-only', 'port': 5000}
        encoded = encode_config(plain)
        self.assertTrue(encoded['token'].startswith(PREFIX))
        self.assertNotIn(plain['token'], str(encoded))
        self.assertEqual(decode_config(encoded), plain)
        self.assertEqual(encoded['port'], 5000)
        self.assertEqual(plain['token'], 'fixture-passphrase-only')

    def test_plaintext_config_is_readable_for_migration(self):
        value = {'token': 'legacy-fixture-only'}
        self.assertEqual(decode_config(value), value)
        self.assertNotEqual(encode_config(decode_config(value)), value)

    def test_damaged_or_foreign_credentials_fail_closed(self):
        with self.assertRaises(CredentialStorageError):
            decode_config({'token': PREFIX + 'not-base64!'})
        encoded = encode_config({'token': 'fixture-passphrase-only'})
        with patch('core.secure_config._dpapi', side_effect=CredentialStorageError('unavailable')):
            with self.assertRaises(CredentialStorageError):
                decode_config(encoded)
            with self.assertRaises(CredentialStorageError):
                encode_config({'token': 'fixture-passphrase-only'})

    def test_encrypted_write_can_be_preserved(self):
        encoded = encode_config({'token': 'fixture-passphrase-only'})
        self.assertEqual(encode_config(encoded), encoded)
