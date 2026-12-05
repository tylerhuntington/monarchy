"""Exercise persisted identities and inputs from before the terminology change."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from monarchy.config import ConfigError, load
from monarchy.conductor import TransportError, report_text
from monarchy.controls import Controls
from monarchy.records import RecordError, RoyaltyRecords, routing_metadata


class RoyaltyCompatibilityTests(unittest.TestCase):
    def test_either_name_opens_one_journal_and_rejects_a_split(self):
        for suffix in ('.db', '.sqlite3'):
            with self.subTest(suffix=suffix), TemporaryDirectory() as directory:
                old = Path(directory, 'court' + suffix)
                new = Path(directory, 'royalty' + suffix)
                with RoyaltyRecords(old) as records:
                    self.assertEqual(records.path, new)
                    records.create_task('work', 'example/repo', 'worker')
                new.rename(old)
                with RoyaltyRecords(new) as records:
                    self.assertEqual(records.path, old)
                    self.assertEqual(records.get_task('work')['owner'], 'worker')
                alternate = Path(directory, 'royalty' + ('.sqlite3' if suffix == '.db' else '.db'))
                with RoyaltyRecords(alternate) as records:
                    self.assertEqual(records.path, old)
                old.rename(new)
                with RoyaltyRecords(old) as records:
                    self.assertEqual(records.get_task('work')['owner'], 'worker')
                old.touch(mode=0o600)
                with self.assertRaises(RecordError):
                    RoyaltyRecords(new)

    def test_legacy_system_task_and_receipts_survive_a_new_resume(self):
        with TemporaryDirectory() as directory, RoyaltyRecords(Path(directory, 'royalty.db')) as records:
            records.create_task('court.control', 'monarchy/court', 'queen', metadata={'kind': 'owner-controls'})
            controls = Controls(records)
            old = {verb: 'court.' + key for verb, key in
                   (('pause', 'paused'), ('stop', 'stopped'), ('away', 'away'))}
            with patch('monarchy.controls.RESTRICTIONS', old):
                receipt = controls.command('pause', owner_message='original-pause')
            self.assertEqual(receipt['receipt']['effects']['set'], {'court.paused': True})
            self.assertEqual(records.config_overrides(), {'royalty.paused': True})
            box = controls.command('resume', owner_message='resume-request')
            self.assertEqual(box['task_id'], 'court.control')
            records.answer_decision(box['decision_id'], {'accept': True},
                                    expected_revision=box['revision'], owner_message='owner-confirmed')
            controls.apply(box['decision_id'])
            self.assertEqual(records.config_overrides(), {})
            self.assertEqual([task['task_id'] for task in records.list_tasks()], ['court.control'])

    def test_registration_retry_with_renamed_keys_keeps_original_metadata(self):
        with TemporaryDirectory() as directory, RoyaltyRecords(Path(directory, 'royalty.db')) as records:
            old = {'court_id': 'a', 'secretary_binding': {'session_id': 's'}}
            records.create_task('same-task', 'example/repo', 'worker', metadata=old)
            new = {'royalty_id': 'a', 'emissary_binding': {'session_id': 's'}}
            present = records.create_task('same-task', 'example/repo', 'worker', metadata=new)
            self.assertEqual(present['metadata'], old)
            with self.assertRaises(RecordError):
                records.create_task('same-task', 'example/repo', 'worker', metadata=dict(new, royalty_id='b'))

    def test_ambiguous_config_and_route_aliases_are_rejected(self):
        with self.assertRaises(ConfigError):
            load('{"court.stopped":true,"royalty.stopped":true}', 'overrides')
        with self.assertRaises(RecordError):
            routing_metadata({'royalty_id': 'a', 'court_id': 'b'})
        self.assertEqual(routing_metadata({'court_id': 'a', 'secretary_binding': {'session_id': 's'}}),
                         {'royalty_id': 'a', 'emissary_binding': {'session_id': 's'}})
        report = {'version': 1, 'kind': 'monarchy.report', 'court_id': 'example', 'task_id': 'task',
                  'attempt_id': 'one', 'sender_session_id': 'sender', 'recipient_session_id': 'receiver',
                  'report_id': 'b38f269e-9381-479d-a3e8-17c21bbd230e',
                  'report': {'status': 'progress', 'summary': 'ok', 'evidence': [], 'next_action': 'check'}}
        self.assertIn('"court_id"', report_text(report))
        with self.assertRaises(TransportError):
            report_text(dict(report, royalty_id='other'))
        report['royalty_id'] = report.pop('court_id')
        self.assertIn('"royalty_id"', report_text(report))
