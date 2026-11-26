import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cloud_sync import student_snapshot as campus_student_snapshot
from core.portal_seed import prepare
from database.db_manager import CBVMSDatabase
from tests.evidence_fixture import picture_evidence


class PortalSeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'campus-backup.db'
        db = CBVMSDatabase(self.source)
        db.initialize()
        for sid in ('S/1', 'S2', 'S3', 'S4'):
            db.insert_student(sid, f'Student {sid}', 'BSIT', '3A', b'biometric-secret', b'photo-secret',
                              account_username=f'user-{sid}', account_password='campus password',
                              email=f'{sid.replace("/", "_")}@example.test')
        db.set_portal_preferences('S/1', {'dark_mode': True, 'compact_sidebar': False})
        with db.connect() as conn:
            self.expected_accounts = {row['student_id']: {
                'username': row['username'], 'password_hash': row['password_hash'],
                'must_change_password': int(bool(row['must_change_password'] or not row['first_login_completed_at'])),
                'credential_version': row['credential_version']}
                for row in conn.execute('SELECT * FROM student_accounts')}
        with db.connect() as conn:
            conn.execute("UPDATE students SET is_archived=1 WHERE student_id='S2'")
            conn.execute("UPDATE student_accounts SET is_disabled=1 WHERE student_id='S3'")
            conn.execute("UPDATE students SET registration_pending=1 WHERE student_id='S4'")
            case = conn.execute('''INSERT INTO violations(student_id,student_name,violation_type,timestamp,snapshot,status,violation_code)
                VALUES(?,?,?,?,?,'pending_review','uniform')''',
                ('S/1', 'Student S/1', 'Uniform', '2026-01-01 10:00:00', picture_evidence()[2])).lastrowid
            appeal = conn.execute('INSERT INTO appeals(violation_id,student_id,reason) VALUES(?,?,?)',
                                  (case, 'S/1', 'A sufficiently detailed explanation for this fixture appeal.')).lastrowid
            supporting = b'x' * (2 * 1024 * 1024 + 17)
            conn.execute('''INSERT INTO evidence_files(appeal_id,student_id,filename,file_type,file_data,uploaded_at)
                VALUES(?,?,?,'image',?,?)''', (appeal, 'S/1', 'supporting.jpg', supporting, '2026-01-01 11:00:00'))
            conn.commit()
        self.case_id = case
        self.supporting = supporting

    def bundle(self, output='seed'):
        target = self.root / output
        prepare(self.source, target)
        return target, json.loads((target / 'bundle.json').read_text())

    def test_seed_keeps_positive_case_ids_credentials_preferences_and_evidence(self):
        before = self.source.read_bytes()
        target, bundle = self.bundle()
        self.assertEqual(before, self.source.read_bytes())
        self.assertEqual({r['id'] for r in bundle['students']}, {'S/1', 'S2', 'S3', 'S4'})
        student = next(r for r in bundle['students'] if r['id'] == 'S/1')
        self.assertEqual(student['snapshot']['violations'][0]['id'], self.case_id)
        self.assertGreater(student['snapshot']['violations'][0]['id'], 0)
        self.assertEqual(student['account'], self.expected_accounts['S/1'])
        self.assertEqual(student['email'], hashlib.sha256(b'S/1').hexdigest() + '@cbvms.invalid')
        self.assertEqual(student['snapshot']['profile']['email'], 'S_1@example.test')
        self.assertEqual(bundle['preferences'][0]['student_id'], 'S/1')
        self.assertEqual(json.loads(bundle['preferences'][0]['value']), {'dark_mode': True, 'compact_sidebar': False})
        original = next(item for item in bundle['evidence'] if item['kind'] == 'original')
        supporting = next(item for item in bundle['evidence'] if item['kind'] == 'supporting')
        self.assertEqual(original['key'], f"original-v2/S%2F1/{self.case_id}/{original['sha256']}")
        self.assertEqual(supporting['key'], f"original-v2/S%2F1/{self.case_id}/{supporting['sha256']}")
        self.assertEqual(supporting['violation_id'], self.case_id)
        appeal = student['snapshot']['appeals'][0]
        self.assertEqual(appeal['supporting_evidence'][0]['storage_key'], supporting['key'])
        self.assertEqual((target / supporting['path']).stat().st_size, len(self.supporting))
        self.assertEqual(hashlib.sha256((target / supporting['path']).read_bytes()).hexdigest(), supporting['sha256'])
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertEqual((target / 'bundle.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual((target / supporting['path']).stat().st_mode & 0o777, 0o600)
        self.assertFalse(any(secret in (target / 'bundle.json').read_text() for secret in ('biometric-secret', 'photo-secret')))

    def test_duplicate_and_blank_contact_emails_do_not_conflict_with_portal_ids(self):
        with sqlite3.connect(self.source) as conn:
            conn.execute("UPDATE students SET email='shared@example.test' WHERE student_id IN ('S/1','S2')")
            conn.execute("UPDATE students SET email='' WHERE student_id IN ('S3','S4')")
        _, bundle = self.bundle()
        by_id = {row['id']: row for row in bundle['students']}
        for sid in by_id:
            self.assertEqual(by_id[sid]['email'], hashlib.sha256(sid.encode()).hexdigest() + '@cbvms.invalid')
        self.assertEqual(by_id['S/1']['snapshot']['profile']['email'], 'shared@example.test')
        self.assertEqual(by_id['S2']['snapshot']['profile']['email'], 'shared@example.test')
        self.assertEqual(by_id['S3']['snapshot']['profile']['email'], '')

    def test_snapshot_size_limit_is_checked_after_snapshot_creation(self):
        def oversized(database, row):
            result = campus_student_snapshot(database, row)
            result['snapshot']['test_payload'] = 'x' * 1_500_001
            return result

        target = self.root / 'oversized'
        with patch('core.portal_seed.student_snapshot', side_effect=oversized):
            with self.assertRaisesRegex(ValueError, 'size limit'):
                prepare(self.source, target)
        self.assertFalse(target.exists())

    def test_disabled_archived_and_pending_students_are_inactive(self):
        _, bundle = self.bundle()
        active = {row['id']: row['active'] for row in bundle['students']}
        self.assertTrue(active['S/1'])
        self.assertFalse(active['S2'])
        self.assertFalse(active['S3'])
        self.assertFalse(active['S4'])

    def test_missing_digest_is_computed_without_source_change(self):
        with sqlite3.connect(self.source) as conn:
            conn.execute('UPDATE violations SET snapshot_sha256=NULL WHERE id=?', (self.case_id,))
            conn.execute('UPDATE evidence_files SET file_sha256=NULL')
        before = self.source.read_bytes()
        _, bundle = self.bundle()
        self.assertEqual(before, self.source.read_bytes())
        self.assertEqual(len(bundle['evidence']), 2)
        self.assertTrue(all(len(row['sha256']) == 64 for row in bundle['evidence']))

    def test_tampered_stored_digest_is_rejected_and_output_removed(self):
        with sqlite3.connect(self.source) as conn:
            conn.execute("UPDATE violations SET snapshot_sha256=? WHERE id=?", ('0' * 64, self.case_id))
        target = self.root / 'tampered'
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            prepare(self.source, target)
        self.assertFalse(target.exists())

    def test_cross_owner_supporting_evidence_is_rejected(self):
        with sqlite3.connect(self.source) as conn:
            conn.execute("UPDATE evidence_files SET student_id='S2'")
        target = self.root / 'cross-owner'
        with self.assertRaisesRegex(ValueError, 'ownership'):
            prepare(self.source, target)
        self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
