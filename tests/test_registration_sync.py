import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from auth.auth_manager import AuthManager
from core import registration_sync as sync
from database.db_manager import CBVMSDatabase


class RegistrationSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = CBVMSDatabase(Path(self.temp.name) / 'test.db')
        self.db.initialize(process_deadlines=False)
        self.pk = self.db.insert_student('S1','Synthetic','BSIT','3A',b'private-face',b'private-photo',
            account_username='synthetic',account_password='synthetic-password')
        self.config = {'enabled':True, 'origin':'https://portal.example', 'key':'x'*64,
                       'source_id':'00000000-0000-4000-8000-000000000001'}

    def test_registered_account_sent_once_without_biometrics_or_plaintext(self):
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send', return_value='registered') as send:
            self.assertEqual(sync.run_once(self.db), {self.pk:'registered'})
            sync.run_once(self.db)
            send.assert_called_once()
            payload = send.call_args.args[1]
            self.assertEqual(payload['username'],'synthetic')
            self.assertNotIn('encoding', json.dumps(payload))
            self.assertNotIn('photo', json.dumps(payload))
            self.assertNotIn('synthetic-password', json.dumps(payload))
            self.assertTrue(payload['must_change_password'])

    def test_existing_website_password_is_never_overwritten(self):
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send', return_value='existing_account') as send:
            sync.run_once(self.db)
            self.assertIn('existing website password', sync.email_note(self.db, 'S1'))
            send.assert_called_once()

    def test_network_failure_retries_and_recycle_state_is_forwarded(self):
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send', side_effect=TimeoutError):
            self.assertEqual(sync.run_once(self.db), {self.pk:'pending'})
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send', return_value='registered') as send:
            sync.run_once(self.db)
            with self.db.connect() as conn:
                conn.execute('UPDATE students SET is_archived=1,archive_version=1 WHERE id=?',(self.pk,))
            self.assertEqual(sync.run_once(self.db), {})
            send.assert_called_once()

    def test_record_sync_false_skips_only_optional_record_publisher(self):
        with patch('core.registration_records.run_once') as publish:
            sync._publish_records_if_enabled(self.db, {**self.config, 'record_sync':False})
            publish.assert_not_called()
            sync._publish_records_if_enabled(self.db, self.config)
            publish.assert_called_once_with(self.db, self.config)

    def test_archived_disabled_seed_identity_is_sent_inactive_with_hash_unchanged(self):
        legacy_hash = hashlib.sha256(b'legacy fixture').hexdigest()
        with self.db.connect() as conn:
            conn.execute('UPDATE student_accounts SET password_hash=?,is_disabled=1 WHERE student_id=?',
                         (legacy_hash,'S1'))
            conn.execute('UPDATE students SET is_archived=1 WHERE student_id=?', ('S1',))
        with patch.object(sync, 'load_config', return_value=self.config), \
             patch.object(sync, 'send', return_value='registered') as send:
            self.assertEqual(sync.run_once(self.db), {self.pk:'registered'})
        payload = send.call_args.args[1]
        self.assertFalse(payload['active'])
        self.assertEqual(payload['password_hash'], legacy_hash)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT password_hash FROM student_accounts WHERE student_id=?',
                                          ('S1',)).fetchone()[0], legacy_hash)

    def test_disabled_and_student_session_do_not_send(self):
        with patch.object(sync, 'load_config', return_value=None), patch.object(sync, 'send') as send:
            sync.run_once(self.db)
            send.assert_not_called()

    def test_recycle_during_first_request_needs_provider_authenticated_operation(self):
        def publish_then_recycle(config, payload):
            with self.db.connect() as conn:
                conn.execute('UPDATE students SET is_archived=1,archive_version=1 WHERE id=?',(self.pk,))
            return 'registered'
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send', side_effect=publish_then_recycle):
            sync.run_once(self.db)
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send', return_value='registered') as send:
            self.assertEqual(sync.run_once(self.db), {})
            send.assert_not_called()
        self.db.student_session_ref = {'token':'synthetic'}
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send') as send:
            sync.run_once(self.db)
            send.assert_not_called()

    def _registered_with_lifecycle_actor(self):
        auth = AuthManager(self.db)
        token = auth.authenticate('superadmin', 'superadmin123')['staff_session_token']
        with patch.object(sync, 'load_config', return_value=self.config), \
             patch.object(sync, 'send', return_value='registered'):
            sync.run_once(self.db)
        return token

    def test_offline_recycle_restore_drains_in_order_with_real_provider_authority(self):
        token = self._registered_with_lifecycle_actor()
        recycle = self.db.recycle_student(self.pk, 'S1', token, 0, 'Offline recycle',
                                          '00000000-0000-4000-8000-000000000031')
        restore = self.db.restore_student(self.pk, 'S1', token, 1, 'Offline restore',
                                          '00000000-0000-4000-8000-000000000032')
        self.assertEqual([op['lifecycle_version'] for op in self.db.list_pending_lifecycle_operations()], [1, 2])
        payloads = []
        with patch.object(sync, 'load_config', return_value=self.config), \
             patch.object(sync, 'send', side_effect=lambda config, payload: payloads.append(payload.copy()) or 'registered'):
            self.assertEqual(sync.run_once(self.db), {self.pk:'registered'})
        self.assertEqual([(p['lifecycle_version'],p['active']) for p in payloads], [(1,False),(2,True)])
        self.assertEqual(self.db.list_pending_lifecycle_operations(), [])
        self.assertEqual(self.db.get_archive_operation(token, recycle['operation_id'])['state'], 'verified')
        self.assertEqual(self.db.get_archive_operation(token, restore['operation_id'])['state'], 'verified')
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT lifecycle_version FROM website_registrations WHERE student_pk=?',
                                          (self.pk,)).fetchone()[0], 2)

    def test_lost_endpoint_response_replays_same_version_then_acknowledges(self):
        token = self._registered_with_lifecycle_actor()
        operation = self.db.recycle_student(self.pk, 'S1', token, 0, 'Response lost',
                                            '00000000-0000-4000-8000-000000000033')
        sent = []
        def lose_first_response(config, payload):
            sent.append((payload['lifecycle_version'], payload['active']))
            if len(sent) == 1:
                raise TimeoutError()
            return 'registered'
        with patch.object(sync, 'load_config', return_value=self.config), \
             patch.object(sync, 'send', side_effect=lose_first_response):
            self.assertEqual(sync.run_once(self.db), {self.pk:'pending'})
            with self.db.connect() as conn:
                self.assertEqual(conn.execute('SELECT lifecycle_version FROM website_registrations WHERE student_pk=?',
                                              (self.pk,)).fetchone()[0], 0)
            self.assertEqual(sync.run_once(self.db), {self.pk:'registered'})
        self.assertEqual(sent, [(1,False),(1,False)])
        self.assertEqual(self.db.get_archive_operation(token, operation['operation_id'])['state'], 'verified')

    def test_cursor_advance_and_operation_ack_commit_atomically(self):
        token = self._registered_with_lifecycle_actor()
        operation = self.db.recycle_student(self.pk, 'S1', token, 0, 'Ack crash',
                                            '00000000-0000-4000-8000-000000000035')
        with patch.object(sync, 'load_config', return_value=self.config), \
             patch.object(sync, 'send', return_value='registered'), \
             patch.object(self.db, 'acknowledge_lifecycle', side_effect=RuntimeError('must not split transaction')) as acknowledge:
            self.assertEqual(sync.run_once(self.db), {self.pk:'registered'})
            acknowledge.assert_not_called()
        with self.db.connect() as conn:
            self.assertEqual(conn.execute('SELECT lifecycle_version FROM website_registrations WHERE student_pk=?',
                                          (self.pk,)).fetchone()[0], 1)
        self.assertEqual(self.db.get_archive_operation(token, operation['operation_id'])['state'], 'verified')

    def test_current_role_downgrade_blocks_real_pending_lifecycle_delivery(self):
        token = self._registered_with_lifecycle_actor()
        operation = self.db.recycle_student(self.pk, 'S1', token, 0, 'Role downgraded',
                                            '00000000-0000-4000-8000-000000000034')
        with self.db.connect() as conn:
            conn.execute("UPDATE users SET role='admin' WHERE username='superadmin'")
        with patch.object(sync, 'load_config', return_value=self.config), patch.object(sync, 'send') as send:
            self.assertEqual(sync.run_once(self.db), {})
            send.assert_not_called()
        self.assertEqual(self.db.list_pending_lifecycle_operations()[0]['operation_id'], operation['operation_id'])
