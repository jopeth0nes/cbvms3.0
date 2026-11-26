"""Build an offline, privacy-filtered seed bundle for an empty student portal."""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from core.cloud_sync import frozen_database, student_snapshot, violation_identity
from web_portal import public

HASH_RE = re.compile(r'(?:[0-9a-f]{64}|pbkdf2_sha256\$v1\$(?:[1-9][0-9]{5}|1[0-9]{6}|2000000)\$[0-9a-f]{32}\$[0-9a-f]{64})')
ENCODE_SAFE = "!~*'()-._"
MAX_SNAPSHOT_BYTES = 1_500_000
FORBIDDEN = {'encoding', 'photo', 'profile_photo', 'portal_photo', 'password_hash',
             'password', 'file_data', 'face_encoding', 'face_embedding', 'embedding',
             'embeddings', 'biometric', 'capture_id', 'capture_hashes', 'provenance',
             'session_token'}


def _logical_checkpoint(conn):
    digest = hashlib.sha256()
    for statement in conn.iterdump():
        digest.update(statement.encode('utf-8'))
        digest.update(b'\n')
    return digest.hexdigest()


def _validate_public(value):
    if isinstance(value, dict):
        if FORBIDDEN.intersection(value):
            raise ValueError('Student snapshot contains private local fields')
        for child in value.values():
            _validate_public(child)
    elif isinstance(value, list):
        for child in value:
            _validate_public(child)


def _write_object(output_dir, blob, digest):
    relative = f'objects/{digest}'
    target = output_dir / relative
    target.parent.mkdir(mode=0o700, exist_ok=True)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError('Seed object checksum conflict')
        return relative
    target.write_bytes(blob)
    os.chmod(target, 0o600)
    return relative


def prepare(database_backup, output_dir, bundle_id=None):
    """Create a new private output directory from a supplied SQLite backup."""
    database_backup, output_dir = Path(database_backup), Path(output_dir)
    try:
        bundle_id = str(uuid.UUID(str(bundle_id))) if bundle_id is not None else str(uuid.uuid4())
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid bundle identifier') from None
    if output_dir.exists():
        raise ValueError('Output directory must be new')
    if not database_backup.is_file():
        raise ValueError('Database backup is unavailable')
    output_dir.mkdir(mode=0o700, parents=True)
    os.chmod(output_dir, 0o700)
    try:
        rows_out, evidence_out, preferences_out = [], [], []
        with frozen_database(type('ReadOnlySource', (), {'db_path': database_backup})()) as frozen:
            with frozen.connect() as conn:
                required = {'students', 'student_accounts', 'violations', 'appeals', 'evidence_files'}
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not required.issubset(tables):
                    raise ValueError('Campus backup schema is incomplete')
                student_cols = {r[1] for r in conn.execute('PRAGMA table_info(students)')}
                account_cols = {r[1] for r in conn.execute('PRAGMA table_info(student_accounts)')}
                violation_cols = {r[1] for r in conn.execute('PRAGMA table_info(violations)')}
                evidence_cols = {r[1] for r in conn.execute('PRAGMA table_info(evidence_files)')}
                if not {'student_id', 'name', 'email', 'registration_pending'}.issubset(student_cols):
                    raise ValueError('Campus student schema is incomplete')
                if not {'student_id', 'username', 'password_hash', 'must_change_password', 'credential_version', 'is_disabled'}.issubset(account_cols):
                    raise ValueError('Campus credential schema is incomplete')
                if not {'id', 'student_id', 'snapshot'}.issubset(violation_cols):
                    raise ValueError('Campus case schema is incomplete')
                source_checkpoint = _logical_checkpoint(conn)
                source_rows = [dict(r) for r in conn.execute('SELECT * FROM students ORDER BY student_id')]
                exported_ids = {r['student_id'] for r in source_rows}
                seen_usernames = set()
                accounts_by_sid = {}
                for account in conn.execute('SELECT * FROM student_accounts ORDER BY student_id'):
                    account = dict(account)
                    sid, username = account['student_id'], account['username']
                    if sid not in exported_ids or sid in accounts_by_sid or not isinstance(username, str) or not username.strip():
                        raise ValueError('Campus credential ownership or uniqueness is invalid')
                    password_hash = account['password_hash'] or ''
                    version = account['credential_version']
                    if not HASH_RE.fullmatch(password_hash) or not isinstance(version, int) or version < 0:
                        raise ValueError('Campus credential data is incomplete')
                    if username in seen_usernames:
                        raise ValueError('Campus credentials are not unique')
                    seen_usernames.add(username)
                    accounts_by_sid[sid] = account

                # Verify stored checksums across all source evidence rows, including rows
                # that later fail ownership validation, before extracting any object.
                for row in conn.execute('SELECT id,snapshot,snapshot_sha256 FROM violations'):
                    stored = row['snapshot_sha256'] if 'snapshot_sha256' in row.keys() else None
                    blob = bytes(row['snapshot'] or b'')
                    if stored and (not blob or hashlib.sha256(blob).hexdigest() != stored):
                        raise ValueError('Original campus evidence checksum mismatch')

                for source in source_rows:
                    sid = source['student_id']
                    account = accounts_by_sid.get(sid)
                    if not account:
                        raise ValueError('Campus student credential is unavailable')
                    snapshot_record = student_snapshot(frozen, source)
                    snapshot = public(snapshot_record['snapshot'])
                    _validate_public(snapshot)
                    # Campus IDs remain authoritative and positive throughout the bundle.
                    owned_cases = {int(r['id']): dict(r) for r in conn.execute(
                        'SELECT id,student_id,timestamp,violation_code FROM violations WHERE student_id=?', (sid,))}
                    for violation in snapshot.get('violations', []):
                        case_id = violation.get('id')
                        if not isinstance(case_id, int) or case_id <= 0 or case_id not in owned_cases:
                            raise ValueError('Campus violation identifiers or ownership are invalid')
                        violation['identity'] = violation_identity(owned_cases[case_id])
                    owned_case_ids = set(owned_cases)

                    def validate_case_refs(value):
                        if isinstance(value, dict):
                            for key, child in value.items():
                                if key == 'violation_id' and child is not None and (not isinstance(child, int) or child not in owned_case_ids):
                                    raise ValueError('Campus case relationship is invalid')
                                validate_case_refs(child)
                        elif isinstance(value, list):
                            for child in value:
                                validate_case_refs(child)

                    validate_case_refs(snapshot)
                    # Evidence IDs are carried separately from their immutable case
                    # identity in the visible snapshot.
                    for violation in snapshot.get('violations', []):
                        if not violation.get('has_snapshot'):
                            continue
                        case_id = violation['id']
                        select = 'snapshot,snapshot_sha256' if 'snapshot_sha256' in violation_cols else 'snapshot'
                        row = conn.execute(f'SELECT {select} FROM violations WHERE id=? AND student_id=?', (case_id, sid)).fetchone()
                        blob = bytes(row['snapshot'] or b'') if row else b''
                        if not blob:
                            raise ValueError('Original campus evidence is unavailable')
                        digest = hashlib.sha256(blob).hexdigest()
                        stored = row['snapshot_sha256'] if row and 'snapshot_sha256' in row.keys() else None
                        if stored and stored != digest:
                            raise ValueError('Original campus evidence checksum mismatch')
                        key = f'original-v2/{quote(sid, safe=ENCODE_SAFE)}/{case_id}/{digest}'
                        violation['evidence_sha256'] = digest
                        evidence_out.append({'key': key, 'sha256': digest,
                            'path': _write_object(output_dir, blob, digest), 'student_id': sid,
                            'kind': 'original', 'parent_id': str(case_id)})

                    portal_email = hashlib.sha256(sid.encode('utf-8')).hexdigest() + '@cbvms.invalid'
                    rows_out.append({'id': sid, 'email': portal_email, 'name': source['name'],
                        'active': not bool(source.get('registration_pending') or source.get('is_archived') or account.get('is_disabled')),
                        'snapshot': snapshot,
                        'account': {'username': account['username'], 'password_hash': account['password_hash'],
                            'must_change_password': int(bool(account['must_change_password'] or not account.get('first_login_completed_at'))),
                            'credential_version': account['credential_version']}})
                    preferences_out.append({'student_id': sid,
                        'value': json.dumps(snapshot.get('preferences') or {}, sort_keys=True, separators=(',', ':'))})

                all_evidence = conn.execute('SELECT * FROM evidence_files ORDER BY id').fetchall()
                joined = conn.execute('''SELECT e.*,a.id AS parent_appeal,a.student_id AS appeal_owner,
                    v.student_id AS violation_owner,a.violation_id FROM evidence_files e
                    JOIN appeals a ON a.id=e.appeal_id JOIN violations v ON v.id=a.violation_id''').fetchall()
                if len(joined) != len(all_evidence):
                    raise ValueError('Supporting evidence ownership or parent validation failed')
                snapshots = {row['id']: {int(a['id']): a for a in row['snapshot'].get('appeals', [])} for row in rows_out}
                cases_by_sid = {row['id']: {int(v['id']) for v in row['snapshot'].get('violations', [])} for row in rows_out}
                appeals = conn.execute('''SELECT a.id,a.student_id,a.violation_id,v.student_id AS violation_owner
                    FROM appeals a LEFT JOIN violations v ON v.id=a.violation_id ORDER BY a.id''').fetchall()
                for appeal_row in appeals:
                    sid = appeal_row['student_id']
                    if (sid not in exported_ids or appeal_row['violation_owner'] != sid
                            or int(appeal_row['violation_id']) not in cases_by_sid[sid]
                            or int(appeal_row['id']) not in snapshots[sid]):
                        raise ValueError('Campus appeal ownership or parent validation failed')
                evidence_keys = {row['key'] for row in evidence_out}
                for item in joined:
                    sid = item['appeal_owner']
                    if sid != item['student_id'] or sid != item['violation_owner'] or sid not in exported_ids:
                        raise ValueError('Supporting evidence ownership or parent validation failed')
                    blob = bytes(item['file_data'] or b'')
                    if not blob:
                        raise ValueError('Supporting evidence bytes are unavailable')
                    digest = hashlib.sha256(blob).hexdigest()
                    stored = item['file_sha256'] if 'file_sha256' in evidence_cols else None
                    if stored and stored != digest:
                        raise ValueError('Supporting evidence checksum mismatch')
                    appeal_id, file_id = int(item['parent_appeal']), int(item['id'])
                    appeal = snapshots[sid].get(appeal_id)
                    violation_id = int(item['violation_id'])
                    if appeal is None or violation_id not in cases_by_sid[sid]:
                        raise ValueError('Supporting evidence appeal or case is absent from snapshot')
                    key = f'original-v2/{quote(sid, safe=ENCODE_SAFE)}/{violation_id}/{digest}'
                    appeal.setdefault('supporting_evidence', []).append({'id': file_id,
                        'filename': item['filename'], 'sha256': digest, 'storage_key': key,
                        'checksum_origin': 'stored' if stored else 'computed'})
                    if key not in evidence_keys:
                        evidence_out.append({'key': key, 'sha256': digest,
                            'path': _write_object(output_dir, blob, digest), 'student_id': sid,
                            'kind': 'supporting', 'parent_id': str(appeal_id), 'violation_id': violation_id})
                        evidence_keys.add(key)

        prepared_at = datetime.now(timezone.utc).isoformat()
        for row in rows_out:
            encoded_snapshot = json.dumps(row['snapshot'], ensure_ascii=False, sort_keys=True,
                                          separators=(',', ':')).encode('utf-8')
            if len(encoded_snapshot) > MAX_SNAPSHOT_BYTES:
                raise ValueError('Student snapshot exceeds the portal size limit')
        bundle = {'version': 1, 'bundle_id': bundle_id, 'prepared_at': prepared_at,
            'source_checkpoint': source_checkpoint,
            'students': rows_out, 'evidence': evidence_out, 'preferences': preferences_out,
            'counts': {'students': len(rows_out), 'active_students': sum(bool(r['active']) for r in rows_out),
                       'evidence_objects': len(evidence_out), 'original_evidence': sum(r['kind'] == 'original' for r in evidence_out),
                       'supporting_evidence': sum(r['kind'] == 'supporting' for r in evidence_out),
                       'preferences': len(preferences_out)}}
        path = output_dir / 'bundle.json'
        path.write_text(json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(',', ':')), encoding='utf-8')
        os.chmod(path, 0o600)
        return {'student_count': len(rows_out), 'evidence_count': len(evidence_out), 'bundle': str(path)}
    except Exception:
        import shutil
        shutil.rmtree(output_dir, ignore_errors=True)
        raise
