"""Local forecast and receipt accounting. Only the trusted adapter binds activity evidence."""
import json

from .preferences import read_policy
from .records import Conflict, RecordError, _identifier, _payload
from .risk import RUN_LIMIT


def install_tables(connection, version):
    if version >= 9:
        for table in ('spending_runs', 'spending_receipts'):
            if not connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
            ).fetchone():
                raise RecordError('royalty database is missing spending history')
    connection.execute("""CREATE TABLE IF NOT EXISTS spending_runs (
        activity_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
        evidence TEXT NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS spending_receipts (
        receipt_id TEXT PRIMARY KEY, activity_id TEXT NOT NULL REFERENCES spending_runs(activity_id),
        kind TEXT NOT NULL, item TEXT NOT NULL, cents INTEGER NOT NULL CHECK(cents >= 0))""")
    if 'forecast_version' not in {row[1] for row in connection.execute('PRAGMA table_info(spending_receipts)')}:
        if version >= 10:
            raise RecordError('royalty database is missing spending forecast history')
        # Version zero preserves the unordered high-water semantics of all pre-v10 receipts.
        connection.execute('ALTER TABLE spending_receipts ADD COLUMN forecast_version INTEGER NOT NULL DEFAULT 0')
    connection.execute('CREATE INDEX IF NOT EXISTS spending_by_task ON spending_runs(task_id)')
    connection.execute('CREATE INDEX IF NOT EXISTS spending_by_run ON spending_receipts(activity_id)')


def _check_cents(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise RecordError('amount requires nonnegative integer cents')


def bind_activity(records, activity_id, task_id, *, kind, synthetic_data, tester_role=None,
                  automatic_expiry_verified=False, lifetime_estimates=None):
    """Record an immutable inventory observation. Use the environment ID for a provisioned resource.

    lifetime_estimates maps stable item IDs to expected cents over the entire lifetime.
    Request IDs, worker reports and spending requests are never sources for these fields.
    """
    _identifier(activity_id, 'canonical activity id')
    _identifier(task_id, 'task id')
    if kind not in ('synthetic-test', 'environment', 'ordinary', 'unknown'):
        raise RecordError('invalid observed activity kind')
    if type(synthetic_data) is not bool or type(automatic_expiry_verified) is not bool:
        raise RecordError('evidence flags must be boolean')
    if tester_role not in (None, 'non-admin-tester', 'admin', 'other'):
        raise RecordError('invalid observed tester role')
    if kind != 'environment' and (tester_role is not None or automatic_expiry_verified):
        raise RecordError('environment evidence requires environment identity')
    if lifetime_estimates is not None:
        if type(lifetime_estimates) is not dict or not lifetime_estimates:
            raise RecordError('expected a nonempty lifetime item forecast')
        for item, amount in lifetime_estimates.items():
            _identifier(item, 'item')
            _check_cents(amount)
    evidence = _payload(dict(kind=kind, synthetic_data=synthetic_data, tester_role=tester_role,
                             automatic_expiry_verified=automatic_expiry_verified,
                             lifetime_estimates=lifetime_estimates))
    with records._transaction():
        records.get_task(task_id)
        db = records._connection
        row = db.execute('SELECT task_id,evidence FROM spending_runs WHERE activity_id=?', (activity_id,)).fetchone()
        if row is None:
            db.execute('INSERT INTO spending_runs VALUES(?,?,?)', (activity_id, task_id, evidence))
        elif tuple(row) != (task_id, evidence):
            raise Conflict('activity already bound to different evidence or task')
    return SpendingRun(records, activity_id)


def _eligible(evidence):
    return evidence['synthetic_data'] and (
        evidence['kind'] == 'synthetic-test' or
        (evidence['kind'] == 'environment' and evidence['tester_role'] == 'non-admin-tester'
         and evidence['automatic_expiry_verified'] and evidence['lifetime_estimates'] is not None))


class SpendingRun:
    """Trusted code selects the bound run. A request contributes only a receipt, item and cents."""
    def __init__(self, records, activity_id):
        self.records = records
        self.activity_id = _identifier(activity_id, 'canonical activity id')

    def _binding(self):
        row = self.records._connection.execute(
            'SELECT evidence,repository,task_id FROM spending_runs JOIN tasks USING(task_id) WHERE activity_id=?',
            (self.activity_id,)).fetchone()
        if row is None:
            raise RecordError('missing trusted activity binding')
        return json.loads(row['evidence']), row['repository'], row['task_id']

    def _record(self, kind, receipt_id, item, cents, evidence, expected_version=None):
        _identifier(receipt_id, 'receipt')
        _identifier(item, 'item')
        _check_cents(cents)
        db = self.records._connection
        content = (self.activity_id, kind, item, cents)
        row = db.execute('SELECT activity_id,kind,item,cents,forecast_version FROM spending_receipts WHERE receipt_id=?',
                         (receipt_id,)).fetchone()
        if row is not None:
            if row[:4] != content or (kind == 'revision' and row['forecast_version'] != expected_version + 1):
                raise Conflict('receipt already bound to different activity or content')
            return
        version = 0
        if kind != 'actual':
            current = self._forecast(item, evidence)
            if kind == 'revision' and (current['cents'] is None or expected_version != current['version']):
                raise Conflict('missing forecast or stale forecast version')
            version = current['version'] + 1
        db.execute('INSERT INTO spending_receipts(receipt_id,activity_id,kind,item,cents,forecast_version) '
                   'VALUES(?,?,?,?,?,?)', (receipt_id, *content, version))

    def _forecast(self, item, evidence):
        estimates, _, versions = self._balances(evidence, item)
        return dict(cents=estimates.get(item), version=versions.get(item, 0))

    def forecast(self, item):
        """Read the current whole-line forecast and its compare-and-swap version together."""
        _identifier(item, 'item')
        with self.records._transaction():
            evidence, _, _ = self._binding()
            return self._forecast(item, evidence)

    def _balances(self, evidence, only_item=None):
        estimates = dict(evidence['lifetime_estimates'] or {})
        actuals = {}
        versions = {}
        query = 'SELECT kind,item,cents,forecast_version FROM spending_receipts WHERE activity_id=?'
        params = [self.activity_id]
        if only_item is not None:
            query += ' AND item=?'
            params.append(only_item)
        for kind, item, cents, version in self.records._connection.execute(query + ' ORDER BY forecast_version', params):
            if kind == 'actual':
                actuals[item] = actuals.get(item, 0) + cents
                continue
            versions[item] = version
            if kind == 'estimate':
                estimates[item] = max(estimates.get(item, 0), cents)
            else:  # Trusted revision of the complete line.
                estimates[item] = cents
        return estimates, actuals, versions

    def _totals(self, evidence):
        estimates, actuals, _ = self._balances(evidence)
        expected = sum(max(estimates.get(k, 0), actuals.get(k, 0)) for k in estimates.keys() | actuals.keys())
        return dict(activity_id=self.activity_id, estimate_cents=sum(estimates.values()),
                    actual_cents=sum(actuals.values()), expected_total_cents=expected)

    def _task_expected(self, task_id):
        total = 0
        for row in self.records._connection.execute(
                'SELECT activity_id,evidence FROM spending_runs WHERE task_id=?', (task_id,)):
            run = SpendingRun(self.records, row['activity_id'])
            total += run._totals(json.loads(row['evidence']))['expected_total_cents']
        return total

    def estimate(self, receipt_id, item, cents):
        """Observe a lifetime line-item forecast and evaluate the total against the current pin."""
        return self._decide('estimate', receipt_id, item, cents)

    def revise_forecast(self, receipt_id, item, cents, *, expected_version):
        """Trusted forecaster only. Replace the complete estimate for the verified line version."""
        if type(expected_version) is not int or expected_version < 0:
            raise RecordError('expected a nonnegative forecast version')
        return self._decide('revision', receipt_id, item, cents, expected_version)

    def _decide(self, kind, receipt_id, item, cents, expected_version=None):
        with self.records._transaction():
            evidence, repository, task_id = self._binding()
            policy = read_policy(self.records, repository)
            self._record(kind, receipt_id, item, cents, evidence, expected_version)
            result = self._totals(evidence)
            limit = policy.get(RUN_LIMIT)
            if limit is None or not _eligible(evidence):
                task_cap = policy.get('policy.spending.cap_usd_cents', 0)
                expected = self._task_expected(task_id)
                return dict(result, decision='general-task-policy', task_cap_usd_cents=task_cap,
                            task_expected_total_cents=expected, within_task_ceiling=expected <= task_cap)
            if evidence['lifetime_estimates'] is None:
                return dict(result, decision='whole-run-forecast-required')
            ceiling = limit['ceiling_usd_cents']
            if result['expected_total_cents'] > ceiling:
                return dict(result, decision='human-decision-required', ceiling_usd_cents=ceiling,
                            approver=limit['approver'], seat=limit['seat'])
            return dict(result, decision='within-run-ceiling', ceiling_usd_cents=ceiling)

    def actual(self, receipt_id, item, cents):
        """Journal an already incurred observation, independently of limits, pin holds or estimates."""
        with self.records._transaction():
            evidence, _, _ = self._binding()
            self._record('actual', receipt_id, item, cents, evidence)
            return self._totals(evidence)
