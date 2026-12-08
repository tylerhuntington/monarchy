"""Run with PYTHONPATH=. python3 tests/spending_witness.py for offline JSON Lines receipts."""
import json
from pathlib import Path
import tempfile

from monarchy.preferences import Preferences
from monarchy.records import RecordError, RoyaltyRecords
from monarchy.risk import RUN_LIMIT
from monarchy.spending import bind_activity, SpendingRun
from test_controls import source

PROJECT = 'example/project'
GENERAL = 'policy.spending.cap_usd_cents'
LIMIT = {'ceiling_usd_cents': 2713, 'approver': 'opal-reader', 'seat': 'ochre-desk'}
PROFILE = {'version': 1, 'settings': {'voice.zone': 'UTC', RUN_LIMIT: LIMIT, GENERAL: 137}}


def pin_fixture(records, settings):
    # Only this in-process fixture supplies the founding answers for these invented sources.
    owner = source({'version': 1, 'settings': settings}, 'owner')
    project = source({'project.repository': PROJECT}, 'project')
    prefs = Preferences(records)
    for box in prefs.founding(owner, project):
        records.answer_decision(box['decision_id'], {'accept': True},
                                expected_revision=box['revision'], owner_message='sample-answer')
    return prefs.pin(owner, project, owner_message='sample-pin', monarchy_revision='b' * 40)


def witness(path):
    def observe(label, method, *args, **kwargs):
        try:
            result = method(*args, **kwargs)
        except RecordError as error:
            result = {'error': str(error)}
        return {'claim': label, 'method': method.__name__, 'args': args, 'kwargs': kwargs, 'result': result}

    with RoyaltyRecords(path) as records:
        pin_fixture(records, PROFILE['settings'])
        task = 'mosaic-task'
        records.create_task(task, PROJECT, 'mosaic-worker')
        ordinary_task = 'mosaic-build-task'
        records.create_task(ordinary_task, PROJECT, 'mosaic-worker')

        def bind(identity, kind='synthetic-test', synthetic_data=True, *, bound_task=task, **evidence):
            if kind == 'synthetic-test':
                evidence.setdefault('lifetime_estimates', {'tiles': 11})
            return bind_activity(records, identity, bound_task, kind=kind, synthetic_data=synthetic_data, **evidence)

        run = bind('mosaic-run')
        yield observe('just-below', run.estimate, 'first', 'tiles', 2712)
        yield observe('inclusive', run.estimate, 'second', 'tiles', 2713)
        yield observe('additional-item', run.estimate, 'third', 'ink', 1)
        yield observe('smaller-revision', run.estimate, 'fourth', 'tiles', 1)
        yield observe('actual-overrun', run.actual, 'invoice', 'tiles', 3001)
        other = bind('ochre-run')
        yield observe('distinct-run', other.estimate, 'separate', 'tiles', 11)
        mixed = bind('mosaic-mixed', 'ordinary')
        yield observe('mixed-task', mixed.estimate, 'mixed', 'tiles', 1)
        ordinary = bind('mosaic-build', 'ordinary', bound_task=ordinary_task)
        yield observe('ordinary-below', ordinary.estimate, 'ordinary', 'tiles', 100)
        second = bind('ordinary-second', 'ordinary', bound_task=ordinary_task)
        yield observe('ordinary-cumulative', second.estimate, 'ordinary-second', 'ink', 38)
        no_forecast = bind('unknown-forecast', lifetime_estimates=None)
        yield observe('incomplete-run', no_forecast.estimate, 'incomplete', 'tiles', 10)
        yield observe('unknown', bind('mosaic-unknown', 'unknown').estimate, 'unknown', 'tiles', 900)
        real = bind('amber-run', synthetic_data=False)
        yield observe('real-data', real.estimate, 'real', 'tiles', 900)
        yield observe('relabel-real', bind, 'amber-run')
        env = dict(tester_role='non-admin-tester', automatic_expiry_verified=True,
                   lifetime_estimates={'rental': 2710})
        for label, changes in [
            ('qualified-environment', {}), ('admin', {'tester_role': 'admin'}),
            ('missing-tester', {'tester_role': None}), ('unverified-expiry', {'automatic_expiry_verified': False}),
            ('missing-lifetime', {'lifetime_estimates': None}), ('mixed-data', {'synthetic_data': False}),
        ]:
            activity = bind(label, 'environment', **{**env, **changes})
            if label == 'qualified-environment':
                yield observe('environment-inclusive', activity.estimate, 'env-delivery', 'delivery', 3)
            yield observe(label, activity.estimate, label, 'delivery', 4)
        revised = bind('forecast-run', lifetime_estimates={'tiles': 2714})
        yield observe('original-binding', revised.forecast, 'tiles')
        yield observe('binding-down', revised.revise_forecast, 'binding-down', 'tiles', 2713, expected_version=0)
        yield observe('new-high', revised.estimate, 'high-proposal', 'tiles', 2714)
        yield observe('trusted-down', revised.revise_forecast, 'verified-down', 'tiles', 2713, expected_version=2)
        yield observe('relabel-environment', bind, 'admin')
        yield observe('missing-identity', bind, '')
        yield observe('unbound-identity', SpendingRun(records, 'unseen').estimate, 'unseen', 'ink', 1)
        for label, amount in [('negative', -1), ('boolean', True), ('decimal', 1.0), ('text', '2')]:
            yield observe(label, run.estimate, 'invalid', 'tiles', amount)
            yield observe(label + '-actual', run.actual, 'invalid', 'tiles', amount)
    with RoyaltyRecords(path) as records:
        run = SpendingRun(records, 'mosaic-run')
        yield observe('actual-replay-after-reopen', run.actual, 'invoice', 'tiles', 3001)
        yield observe('conflicting-replay', run.actual, 'invoice', 'tiles', 3002)
        yield observe('cross-kind-replay', run.estimate, 'invoice', 'tiles', 3001)
        yield observe('cross-run-replay', SpendingRun(records, 'ochre-run').actual, 'invoice', 'tiles', 3001)
        yield observe('estimate-replay-after-reopen', run.estimate, 'second', 'tiles', 2713)
        revised = SpendingRun(records, 'forecast-run')
        yield observe('high-replay-after-reopen', revised.estimate, 'high-proposal', 'tiles', 2714)
        yield observe('stale-after-reopen', revised.revise_forecast, 'stale', 'tiles', 1, expected_version=2)
        yield observe('trusted-up', revised.revise_forecast, 'verified-up', 'tiles', 2714, expected_version=3)
        yield observe('revision-replay', revised.revise_forecast, 'verified-down', 'tiles', 2713, expected_version=2)
        yield observe('incurred', revised.actual, 'incurred', 'tiles', 2714)
        yield observe('other-line', revised.estimate, 'ink-proposal', 'ink', 2)
        yield observe('actual-floor', revised.revise_forecast, 'below-incurred', 'tiles', 2700, expected_version=4)
        yield observe('distinct-after-revisions', SpendingRun(records, 'ochre-run').estimate, 'separate', 'tiles', 11)
        Preferences(records).override(RUN_LIMIT, None, project=PROJECT, owner_message='sample-disable')
        yield observe('disabled', run.estimate, 'disabled', 'tiles', 1)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        for row in witness(Path(directory) / 'royalty.db'):
            print(json.dumps(row, sort_keys=True))
