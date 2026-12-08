import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from threading import Barrier
import tempfile
import unittest

from monarchy.config import ConfigError, defaults_digest, resolve
from monarchy.orders import render
from monarchy.preferences import digest, Preferences
from monarchy.records import Conflict, RecordError, RoyaltyRecords
from monarchy.risk import RUN_LIMIT
from monarchy.spending import SpendingRun, bind_activity
from spending_witness import GENERAL, LIMIT, PROFILE, PROJECT, pin_fixture, witness
from test_controls import source

ROOT = Path(__file__).resolve().parents[1]


class SpendingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'royalty.db'

    def test_runtime_receipts(self):
        rows = {row['claim']: row['result'] for row in witness(self.path)}
        for label, total in [('just-below', 2712), ('inclusive', 2713), ('distinct-run', 11)]:
            self.assertEqual((rows[label]['decision'], rows[label]['expected_total_cents']),
                             ('within-run-ceiling', total))
        for label in ('additional-item', 'smaller-revision', 'qualified-environment'):
            result = rows[label]
            self.assertEqual((result['expected_total_cents'], result['decision'], result['approver'], result['seat']),
                             (2714, 'human-decision-required', LIMIT['approver'], LIMIT['seat']))
        self.assertEqual(rows['mixed-task']['task_expected_total_cents'], 3014)
        self.assertFalse(rows['mixed-task']['within_task_ceiling'])
        self.assertTrue(rows['ordinary-below']['within_task_ceiling'])
        self.assertEqual(rows['ordinary-cumulative']['task_expected_total_cents'], 138)
        self.assertFalse(rows['ordinary-cumulative']['within_task_ceiling'])
        self.assertEqual(rows['incomplete-run']['decision'], 'whole-run-forecast-required')
        for label in ('unknown', 'real-data', 'admin', 'missing-tester', 'unverified-expiry',
                      'missing-lifetime', 'mixed-data', 'disabled'):
            self.assertEqual((rows[label]['decision'], rows[label]['task_cap_usd_cents']), ('general-task-policy', 137))
        actual = rows['actual-overrun']
        self.assertEqual((actual['estimate_cents'], actual['actual_cents'], actual['expected_total_cents']),
                         (2714, 3001, 3002))
        self.assertEqual(actual, rows['actual-replay-after-reopen'])
        replay = rows['estimate-replay-after-reopen']
        self.assertEqual((replay['expected_total_cents'], replay['decision']), (3002, 'human-decision-required'))
        for label in ('conflicting-replay', 'cross-kind-replay', 'cross-run-replay', 'relabel-real',
                      'relabel-environment', 'missing-identity', 'unbound-identity', 'negative', 'boolean',
                      'decimal', 'text', 'negative-actual', 'boolean-actual', 'decimal-actual', 'text-actual'):
            self.assertIn('error', rows[label], label)

    def test_forecast_corrections_and_reopened_history(self):
        rows = {row['claim']: row['result'] for row in witness(self.path)}
        self.assertEqual(rows['original-binding'], {'cents': 2714, 'version': 0})
        for label in ('environment-inclusive', 'binding-down', 'trusted-down', 'high-replay-after-reopen'):
            self.assertEqual((rows[label]['decision'], rows[label]['expected_total_cents']),
                             ('within-run-ceiling', 2713), label)
        for label in ('new-high', 'trusted-up', 'revision-replay'):
            self.assertEqual((rows[label]['decision'], rows[label]['expected_total_cents']),
                             ('human-decision-required', 2714), label)
        self.assertIn('error', rows['stale-after-reopen'])
        floor = rows['actual-floor']
        self.assertEqual((floor['estimate_cents'], floor['actual_cents'], floor['expected_total_cents']),
                         (2702, 2714, 2716))
        self.assertEqual(rows['distinct-run'], rows['distinct-after-revisions'])

    def test_forecast_revision_conflicts_and_ordinary_cap(self):
        with RoyaltyRecords(self.path) as records:
            pin_fixture(records, PROFILE['settings'])
            records.create_task('build', PROJECT, 'worker')
            run = bind_activity(records, 'opal', 'build', kind='ordinary', synthetic_data=True,
                                lifetime_estimates={'ink': 138})
            peer = bind_activity(records, 'ochre', 'build', kind='ordinary', synthetic_data=True,
                                 lifetime_estimates={'ink': 138})
            self.assertEqual(run.forecast('ink'), dict(cents=138, version=0))
            self.assertFalse(run.estimate('low', 'ink', 1)['within_task_ceiling'])
            with self.assertRaises(Conflict):
                run.revise_forecast('revision', 'ink', 1, expected_version=0)
            decision = run.revise_forecast('revision', 'ink', 1, expected_version=1)
            self.assertEqual((decision['decision'], decision['task_expected_total_cents'],
                              decision['within_task_ceiling']), ('general-task-policy', 139, False))
            for target, item, cents, version in [(peer, 'ink', 1, 1), (run, 'tiles', 1, 1),
                                                 (run, 'ink', 2, 1), (run, 'ink', 1, 2)]:
                with self.assertRaises(Conflict):
                    target.revise_forecast('revision', item, cents, expected_version=version)
            for method in (run.actual, run.estimate):
                with self.assertRaises(Conflict):
                    method('revision', 'ink', 1)
            with self.assertRaises(Conflict):
                run.revise_forecast('missing', 'tiles', 1, expected_version=0)
            self.assertEqual(run.forecast('ink'), dict(cents=1, version=2))
            self.assertEqual(run.revise_forecast('revision', 'ink', 1, expected_version=1), decision)

    def test_concurrent_forecast_corrections(self):
        with RoyaltyRecords(self.path) as records:
            pin_fixture(records, PROFILE['settings'])
            records.create_task('t', PROJECT, 'worker')
            bind_activity(records, 'opal', 't', kind='synthetic-test', synthetic_data=True,
                          lifetime_estimates={'ink': 2714})
        ready = Barrier(2)
        def correct(amount):
            with RoyaltyRecords(self.path) as records:
                run = SpendingRun(records, 'opal')
                seen = run.forecast('ink')
                ready.wait(timeout=10)
                try:
                    return run.revise_forecast(str(amount), 'ink', amount, expected_version=seen['version'])
                except Conflict:
                    return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(correct, (2713, 2715)))
        winners = [result for result in outcomes if result is not None]
        self.assertEqual(len(winners), 1)
        amount = winners[0]['expected_total_cents']
        with RoyaltyRecords(self.path) as records:
            run = SpendingRun(records, 'opal')
            self.assertEqual(run.forecast('ink'), dict(cents=amount, version=1))
            self.assertEqual(run.revise_forecast(str(amount), 'ink', amount, expected_version=0), winners[0])

    def test_native_cli_validation_and_explain(self):
        profile = self.path.with_suffix('.json')
        check = [sys.executable, str(ROOT / 'bin/monarchy.py'), 'check', '--preferences', str(profile)]
        profile.write_text(json.dumps(PROFILE))
        self.assertTrue(json.loads(subprocess.check_output(check))['valid'])
        explain = [sys.executable, '-m', 'monarchy', 'config', 'explain', RUN_LIMIT, '--owner', str(profile)]
        row = json.loads(subprocess.check_output(explain, cwd=ROOT))['config'][RUN_LIMIT]
        self.assertEqual(row['value'], LIMIT)
        self.assertEqual(row['effective_sources'], [{'kind': 'explicit', 'layer': 'owner'}])
        for change in [{'ceiling_usd_cents': v} for v in (-1, True, 1.5, '37', 1000001)] + [
                {'approver': ''}, {'seat': 'bad/seat'}, {'extra': True}]:
            profile.write_text(json.dumps({'version': 1, 'settings': {RUN_LIMIT: {**LIMIT, **change}}}))
            self.assertNotEqual(subprocess.run(check, capture_output=True).returncode, 0)
        for missing in LIMIT:
            with self.assertRaises(ConfigError):
                resolve(owner={RUN_LIMIT: {k: v for k, v in LIMIT.items() if k != missing}})

    def test_scope_and_lock(self):
        tighter = dict(LIMIT, ceiling_usd_cents=201)
        self.assertIsNone(resolve(project={RUN_LIMIT: LIMIT})[RUN_LIMIT]['value'])
        self.assertIsNone(resolve(owner={RUN_LIMIT: LIMIT}, overrides={RUN_LIMIT: None})[RUN_LIMIT]['value'])
        self.assertEqual(resolve(owner={RUN_LIMIT: LIMIT}, project={RUN_LIMIT: tighter},
                                 overrides={RUN_LIMIT: LIMIT})[RUN_LIMIT]['value'], tighter)
        change = dict(repository=PROJECT, layer='overrides', key=RUN_LIMIT, **{'from': tighter, 'to': LIMIT})
        project = {'project.repository': PROJECT}
        def value(exception, proposed=LIMIT):
            return resolve(owner={RUN_LIMIT: tighter, 'policy.relaxations': [exception]},
                           project=project, overrides={RUN_LIMIT: proposed})[RUN_LIMIT]['value']
        self.assertEqual(value(change), LIMIT)
        for field, wrong in [('layer', 'project'), ('repository', 'example/other'), ('from', None),
                             ('to', dict(LIMIT, ceiling_usd_cents=2712))]:
            self.assertEqual(value({**change, field: wrong}), tighter)
        self.assertIsNone(value(change, dict(LIMIT, seat='other-desk')))
        with self.assertRaises(ConfigError):
            resolve(owner={'policy.locks': [RUN_LIMIT], 'policy.relaxations': [change]})
        config = resolve(owner={RUN_LIMIT: tighter, 'policy.locks': [RUN_LIMIT]}, overrides={RUN_LIMIT: LIMIT})
        self.assertEqual(config[RUN_LIMIT]['value'], tighter)
        with RoyaltyRecords(self.path) as records:
            pin_fixture(records, PROFILE['settings'])
            prefs = Preferences(records)
            prefs.override(RUN_LIMIT, tighter, owner_message='lower')
            prefs.override(RUN_LIMIT, LIMIT, project=PROJECT, owner_message='raise')
            current = prefs.require_current(PROJECT)['config']
            self.assertEqual(current[RUN_LIMIT]['value'], tighter)
            for role in ('worker', 'secretary', 'queen'):
                orders = render(role, current)['text']
                self.assertIn(RUN_LIMIT, orders)
                self.assertIn(tighter['seat'], orders)

    def test_existing_risk_pin_matches_base_and_reopens(self):
        # Measured on the unchanged 9867a00 resolver and orders.
        owner = source({'voice.zone': 'UTC', 'policy.preset': 'cautious'}, 'owner')
        with RoyaltyRecords(self.path) as records:
            prefs = Preferences(records)
            for box in prefs.founding(owner):
                records.answer_decision(box['decision_id'], {'accept': True}, expected_revision=box['revision'],
                                        owner_message='sample-founding')
            prefs.pin(owner, owner_message='sample-pin', monarchy_revision='a' * 40)
        with RoyaltyRecords(self.path) as records:
            config = Preferences(records).require_current()['config']
            self.assertNotIn(RUN_LIMIT, config)
            self.assertEqual(defaults_digest(config), '287c453f22a2daddb4985e66ebcfa620722dd65b01d7ee4c0df1110b90983a55')
            self.assertEqual(digest(config), '85f2c8a51838ee1fcec1d5159175241e792724f136143ff8cf61553f41576f03')
            self.assertEqual([render(role, config)['sha256'] for role in ('queen', 'secretary', 'worker')], [
                '3e6579615f0fa2e2f3def6b36f1dcbd7d7c13689971e30c90dae8ab1d66c86c7',
                '82d61b0d9af4d6ca86ec49066b807434cfb8bbc8da0478a133589cfabaf40ff2',
                'aa2cf838bb34f3ac57497ed4358ceafb3bd121d46ee750bb1b3ebab5a084e4d1'])

    def test_pinned_hold_and_actuals_without_exception(self):
        with RoyaltyRecords(self.path) as records:
            pin_fixture(records, {'voice.zone': 'UTC', GENERAL: 137})
            records.create_task('t', PROJECT, 'worker')
            run = bind_activity(records, 'opal', 't', kind='synthetic-test', synthetic_data=True,
                                lifetime_estimates={'tiles': 100})
            self.assertEqual(run.estimate('estimate', 'tiles', 138)['decision'], 'general-task-policy')
            Preferences(records).override('royalty.paused', True, owner_message='pause')
            with self.assertRaises(Conflict):
                run.estimate('blocked', 'tiles', 200)
            row = run.actual('observed', 'tiles', 150)
            self.assertEqual((row['estimate_cents'], row['actual_cents']), (138, 150))

    def test_concurrent_and_retried_receipts(self):
        with RoyaltyRecords(self.path) as records:
            pin_fixture(records, PROFILE['settings'])
            records.create_task('t', PROJECT, 'worker')
            bind_activity(records, 'opal', 't', kind='synthetic-test', synthetic_data=True,
                          lifetime_estimates={'ink': 850})
        def add(receipt):
            with RoyaltyRecords(self.path) as records:
                return SpendingRun(records, 'opal').actual(receipt, 'ink', 23)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(add, ['r1', 'r1', 'r2', 'r3', 'r2', 'r1']))
        self.assertEqual(add('r3')['actual_cents'], 69)
        with RoyaltyRecords(self.path) as records:
            records._connection.execute('DROP TABLE spending_receipts')
        with self.assertRaises(RecordError):
            RoyaltyRecords(self.path)
