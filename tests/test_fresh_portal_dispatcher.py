"""Fresh portal scheduling must never fall back to the former provider target."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from scripts.lifecycle_dispatcher import run


class FreshPortalDispatcherTests(unittest.TestCase):
    def test_disabled_dispatcher_does_not_open_database(self):
        self.assertEqual(run({'enabled': False})['status'], 'disabled')

    def test_unknown_transport_never_falls_back_to_provider(self):
        with patch('scripts.lifecycle_dispatcher.RefreshingProvider') as old:
            with self.assertRaisesRegex(ValueError, 'Unknown lifecycle'):
                run({'transport':'portall'})
            old.assert_not_called()

    def test_portal_dispatcher_requires_both_connections_to_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=root/'campus.db'; publication=root/'cloud-sync.json'
            with sqlite3.connect(db) as conn:
                conn.execute('CREATE TABLE student_archive_operations(lifecycle_version INTEGER)')
                conn.execute('CREATE TABLE campus_sync_identity(singleton INTEGER,source_id TEXT,writer_id TEXT)')
                conn.execute("INSERT INTO campus_sync_identity VALUES(1,'fresh','writer')")
            config={'transport':'portal','local_db':str(db),'source_id':'fresh','origin':'https://portal.test'}
            registration={'source_id':'fresh','origin':'https://portal.test','record_sync':False}
            publication.write_text(json.dumps({'enabled':True,**registration,'writer_id':'writer'}))
            database=Mock();database.list_pending_lifecycle_operations.return_value=[]
            with patch('core.registration_sync.load_config',return_value={**registration,'source_id':'old'}), \
                 patch('core.registration_sync.run_once') as register, \
                 patch('scripts.lifecycle_dispatcher.RefreshingProvider') as old:
                with self.assertRaises(ValueError):run(config)
                register.assert_not_called();old.assert_not_called()
            with patch('core.registration_sync.load_config',return_value=registration), \
                 patch('core.registration_sync.run_once') as register, \
                 patch('scripts.lifecycle_dispatcher.CBVMSDatabase',return_value=database), \
                 patch('core.cloud_sync.CONFIG',publication), \
                 patch('core.cloud_sync.CloudClient') as client, \
                 patch('core.cloud_sync.sync_once',return_value=6) as sync, \
                 patch('scripts.lifecycle_dispatcher.RefreshingProvider') as old:
                result=run(config)
                self.assertEqual(result,{'status':'ready','pending':0,'published_students':6})
                register.assert_called_once_with(database);sync.assert_called_once_with(database,client.return_value)
                old.assert_not_called()
                register.reset_mock()
                publication.write_text(json.dumps({'enabled':True,**registration,'source_id':'old'}))
                with self.assertRaises(ValueError):run(config)
                register.assert_not_called()
                self.assertEqual(sync.call_count,1)
                publication.write_text(json.dumps({'enabled':True,**registration,'writer_id':'foreign'}))
                with self.assertRaisesRegex(ValueError, 'local authority'):run(config)
                register.assert_not_called()
                self.assertEqual(sync.call_count,1)
