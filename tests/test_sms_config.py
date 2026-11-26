import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from core import sms_config


class SmsConfigTests(unittest.TestCase):
    def test_mac_keychain_save_read_and_environment_override(self):
        backend = MagicMock()
        backend.get_password.return_value = 'synthetic-token-for-tests'
        with patch.object(sms_config.sys, 'platform', 'darwin'), patch.object(
                sms_config, '_mac_keyring', return_value=backend), patch.dict(os.environ, {}, clear=True):
            sms_config.save_token(' synthetic-token-for-tests ')
            backend.set_password.assert_called_once_with(
                sms_config.KEYCHAIN_SERVICE, sms_config.KEYCHAIN_ACCOUNT, 'synthetic-token-for-tests')
            self.assertEqual(sms_config.get_token(), 'synthetic-token-for-tests')
            backend.get_password.assert_called_once_with(sms_config.KEYCHAIN_SERVICE, sms_config.KEYCHAIN_ACCOUNT)
            backend.get_password.reset_mock()
            with patch.dict(os.environ, IPROG_API_TOKEN='environment-test-token'):
                self.assertEqual(sms_config.get_token(), 'environment-test-token')
            backend.get_password.assert_not_called()

    def test_mac_keychain_unavailable_fails_closed(self):
        with patch.object(sms_config.sys, 'platform', 'darwin'), patch.object(
                sms_config, '_mac_keyring', side_effect=RuntimeError('private backend detail')), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(sms_config.get_token(), '')
            with self.assertRaisesRegex(RuntimeError, '^Could not save the SMS token in macOS Keychain.$'):
                sms_config.save_token('synthetic-token-for-tests')

    def test_invalid_token_never_saved(self):
        with patch.object(sms_config, '_mac_keyring') as backend:
            for token in ('', 'short', 'x' * 257, 'synthetic-token\nwith-newline'):
                with self.assertRaises(ValueError):
                    sms_config.save_token(token)
            backend.assert_not_called()

    @unittest.skipUnless(os.name=='nt','Windows DPAPI')
    def test_encrypted_token_round_trip_and_environment_override(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(sms_config,'TOKEN_PATH',Path(temporary)/'test.dpapi'), patch.dict(os.environ,{},clear=True):
            token = 'synthetic-token-for-disposable-test-only'
            sms_config.save_token(token)
            self.assertNotIn(token.encode(),sms_config.TOKEN_PATH.read_bytes())
            self.assertEqual(sms_config.get_token(),token)
            with patch.dict(os.environ,IPROG_API_TOKEN='environment-test-token'):
                self.assertEqual(sms_config.get_token(),'environment-test-token')
            sms_config.TOKEN_PATH.write_bytes(b'invalid-encrypted-file')
            self.assertEqual(sms_config.get_token(),'')
