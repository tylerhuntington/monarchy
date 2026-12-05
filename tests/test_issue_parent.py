"""Exercise public command paths with a synthetic independently held host read model."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from monarchy.__main__ import main
from monarchy.backlog import Backlog
from monarchy.config import ConfigError
from monarchy.delivery import Delivery
from monarchy.orders import OrdersError, render
from monarchy.preferences import Preferences, digest
from monarchy.records import Conflict, RoyaltyRecords
from monarchy.variants import ROOT
from test_approval import source
import test_delivery as delivery

PROJECT = delivery.PROJECT


class IssueParentTests(unittest.TestCase):
    inputs = delivery.DeliveryTests.inputs
    review = delivery.DeliveryTests.review

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'state.db'
        self.records = RoyaltyRecords(self.db)
        self.addCleanup(self.records.close)
        self.host = 'coordinator'
        self.board = Delivery(self.records)
        self.prefs = Preferences(self.records)
        self.owner = source({'voice.zone': 'UTC'}, 'owner')
        self.project = source({'project.repository': PROJECT, 'project.required_checks': ['unit']}, 'project')
        self.events = {}
        self.serial = 0
        self.addCleanup(patch.stopall)
        patch('monarchy.t3_readback.read_event', side_effect=self.events.__getitem__).start()

    def cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            main(['--state', str(self.db), *args])
        return json.loads(output.getvalue())

    def pin(self, project=None, profile=None):
        for d in self.prefs.founding(self.owner, project, profile=profile):
            self.records.answer_decision(d['decision_id'], {'accept': True}, expected_revision=1,
                                         owner_message='owner-answer')
        return self.prefs.pin(self.owner, project, profile=profile, monarchy_revision='a' * 40,
                              owner_message='approved')

    def test_pins_orders_and_already_pinned_projects(self):
        old = self.pin(self.project)
        view = self.prefs.require_current(PROJECT)
        plain = self.cli('orders', 'worker', '--project', PROJECT)
        self.assertEqual(plain, render('worker', view['config']))
        self.assertNotIn('runtime_profile', old['payload'])
        self.pin(profile='t3')
        self.assertIn('runtime-profile-repin-required', self.prefs.show(PROJECT)['drift'])
        with self.assertRaises(SystemExit):
            self.cli('orders', 'worker', '--project', PROJECT)
        new = self.pin(self.project)
        for role in ('queen', 'secretary', 'worker'):
            orders = self.cli('orders', role, '--project', PROJECT)
            self.assertEqual(new['payload']['orders'][role], orders['sha256'])
            self.assertIn('t3.issue-parent.' + role, orders['rule_ids'])
        with self.assertRaises(ConfigError):
            self.prefs.founding(self.owner, self.project, profile='t3')
        with self.assertRaises(OrdersError):
            self.prefs.founding(self.owner, profile='unknown')
        with tempfile.TemporaryDirectory() as altered:
            for src in ROOT.iterdir():
                Path(altered, src.name).write_bytes(src.read_bytes())
            Path(altered, 'worker.md').write_text('changed')
            with patch('monarchy.variants.ROOT', Path(altered)), self.assertRaises(SystemExit):
                self.cli('orders', 'worker', '--project', PROJECT)

    def test_selected_orders_resolve_delivery_roles_in_place(self):
        self.pin(profile='t3')
        self.pin(self.project)
        expected = {
            'queen': ("The Emissary verifies the packet", "Verify the parent's packet"),
            'secretary': ('Follow up with that same parent', 'Monitor the published head, repair'),
            'worker': ('registers and owns the single native PR watch', 'Send routine reports to the recorded Emissary'),
        }
        for role, (included, displaced) in expected.items():
            orders = self.cli('orders', role, '--project', PROJECT)
            text = ' '.join(orders['text'].split())
            with self.subTest(role=role):
                self.assertIn(included, text)
                self.assertNotIn(displaced, text)
                self.assertEqual(len(orders['rule_ids']), len(set(orders['rule_ids'])))

        secretary = ' '.join(self.cli('orders', 'secretary', '--project', PROJECT)['text'].split())
        self.assertIn('Classify a PR-only item before reserving an issue parent', secretary)
        self.assertIn('Give the Queen a decision only when the operator must change authority', secretary)
        self.assertIn("the Queen's declaration of the step and its existing grant", secretary)
        self.assertNotIn('Select open PRs', secretary)
        self.assertNotIn('sources in an owner review box', secretary)

    def call(self, action, req):
        target = self.root / 'input.json'
        target.write_text(json.dumps(req))
        return self.cli('delivery', action, str(target))

    def request(self, action, native=None, **fields):
        self.serial += 1
        req = dict(project=PROJECT, host=self.host, event='event-' + str(self.serial),
                   wake=delivery.WAKE, revision=self.board.state(PROJECT)['revision'], **fields)
        proof = dict(action=action, coordinator=self.host, event=req['event'], repository=PROJECT,
                     environment='environment', project_id='project', request_digest=digest(req))
        if native is not None:
            proof['native'] = native
        self.events[req['event']] = proof
        return req

    def activate(self):
        self.pin(profile='t3')
        self.pin(self.project)
        self.view = self.prefs.require_current(PROJECT)
        b = Backlog(self.records)
        d = b.propose(PROJECT, owner_message='grant', builder_cap=1)
        self.records.answer_decision(d['decision_id'], {'accept': True}, expected_revision=1,
                                     owner_message='grant-answer')
        b.apply(d['decision_id'])
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        self.reserve = self.request('reserve', number=1)
        self.parent = self.call('reserve', self.reserve)['parent']
        self.native = {**self.parent, 'thread': 'parent', 'parent': None, 'relationship': 'top-level',
                       'endpoint': 'staging', 'endpoint_state': 'merged', 'launch_authorized': True, 'config_pin': self.view['pin_id'],
                       'orders_sha256': self.view['orders']['worker']}

    def lane(self):
        return self.board.state(PROJECT)['lanes'][0]

    def bind(self):
        self.call('bind-parent', self.request('bind-parent', self.native, number=1))

    def stage(self, stage, /, action='admit', observation=None, *, attempt='', **overrides):
        ids = dict(thread='child-' + stage, task='task-' + stage, run='run-' + stage, stage=stage)
        if stage == 'review':
            ids['thread'] = 'independent'
        for key in ('thread', 'task', 'run'):
            ids[key] += attempt
        native = dict(self.native, **ids, candidate=self.lane()['candidate_id'], branch=self.lane()['branch'],
                      parent='parent', relationship='subagent', authority_verified=True,
                      isolated_writer=True, fresh_review=True, head=delivery.HEAD, base=delivery.BASE,
                      status='running' if action == 'admit' else 'completed', merge_commit='c'*40)
        fields = dict(ids, number=1)
        if action == 'return':
            fields['observation'] = observation or {'evidence': 'native-result'}
            child_result = fields['observation'].copy()
            if child_result.get('kind') == 'published':
                del child_result['watch_ref']
            if child_result.get('kind') == 'review-ready':
                child_result['packet'] = child_result['packet'].copy()
                for key in ('why', 'change', 'impact', 'inspect', 'risk', 'decision'):
                    del child_result['packet'][key]
            native['result_digest'] = digest(child_result)
        native.update(overrides)
        req = self.request(action, native, **fields)
        self.events[req['event']]['occupied'] = [ids['thread']]
        if action == 'return':
            self.events[req['event']]['parent_receipt'] = dict(actor='parent', task=ids['task'],
                run=ids['run'], result_digest=native['result_digest'])
            kind = fields['observation'].get('kind')
            if kind in ('published', 'review-ready'):
                self.events[req['event']]['pr_watches'] = {
                    'repository': PROJECT, 'pr': 12, 'complete': True,
                    'active': [{'owner': 'parent', 'ref': 'watch'}]}
            if kind == 'review-ready':
                self.events[req['event']]['parent_receipt']['assembled_packet_digest'] = digest(
                    fields['observation']['packet'])
        return req

    def test_reservation_binding_and_untrusted_input(self):
        self.activate()
        self.assertEqual(self.call('reserve', self.reserve)['parent'], self.parent)
        self.assertEqual(self.call('reserve', self.request('reserve', number=1))['parent'], self.parent)
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('plan'))
        for change in ({'parent': 'coordinator'}, {'issue': 2}, {'project_id': 'other'},
                       {'environment': 'other'}, {'repository': 'example/other'}, {'thread': self.host},
                       {'request_id': 'another-launch'}, {'launch_authorized': False}):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.call('bind-parent', self.request('bind-parent', {**self.native, **change}, number=1))
        self.bind()
        with self.assertRaises(SystemExit):
            self.call('bind-parent', self.request('bind-parent', {**self.native, 'thread':'replacement'}, number=1))
        req = self.request('admit', number=1)
        req['proof'] = self.native
        with self.assertRaises(SystemExit):
            self.call('admit', req)
        with self.assertRaises(SystemExit):
            self.call('observe', self.request('observe', number=1,
                observation={'kind': 'started', 'session': 'sibling', 'native_ref': 'claim'}))
        req = self.request('reserve', number=1)
        self.events[req['event']]['coordinator'] = 'caller'
        with self.assertRaises(SystemExit):
            self.call('reserve', req)

    def test_direct_ancestry_at_admit_and_return_with_replay(self):
        self.activate()
        self.bind()
        for action in ('admit', 'return'):
            for change in ({'parent': 'sibling'}, {'parent': self.host}, {'parent': None},
                           {'issue': 2}, {'project_id': 'other'}, {'environment': 'other'},
                           {'task': 'other'}, {'run': 'other'}, {'stage': 'ship'}, {'candidate': 'other'},
                           {'thread': self.host}, {'relationship': 'fork'}):
                with self.subTest(action=action, change=change), self.assertRaises(SystemExit):
                    self.call(action, self.stage('plan', action, **change))
            req = self.stage('plan', action)
            self.call(action, req)
            self.assertTrue(self.call(action, req)['replayed'])
            with self.assertRaises(SystemExit):
                self.call(action, {**req, 'run': 'other'})
            if action == 'admit':
                with self.assertRaises(SystemExit):
                    self.call('admit', self.stage('test'))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('plan'))

    def test_every_stage_through_human_approval_and_endpoint(self):
        self.activate()
        self.bind()
        for stage in ('reproduce', 'diagnose', 'plan', 'test'):
            self.call('admit', self.stage(stage))
            self.call('return', self.stage(stage, 'return'))
        self.call('admit', self.stage('implement'))
        published = dict(kind='published', pr=12, head=delivery.HEAD, base=delivery.BASE,
                         stopped_ref='stopped', watch_ref='watch', head_repository=PROJECT,
                         head_branch='work/item-1')
        for active in ([], [{'owner': self.host, 'ref': 'watch'}],
                       [{'owner': 'parent', 'ref': 'watch'}, {'owner': self.host, 'ref': 'another'}]):
            req = self.stage('implement', 'return', published)
            self.events[req['event']]['pr_watches']['active'] = active
            with self.subTest(active=active), self.assertRaises(SystemExit):
                self.call('return', req)
        self.call('return', self.stage('implement', 'return', published))
        self.assertEqual(self.lane()['issue_parent']['watch_owner'], 'parent')
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review', fresh_review=False))
        self.call('admit', self.stage('review'))
        review = dict(kind='review-ready', packet=self.review(), stopped_ref='stopped')
        req = self.stage('review', 'return', review)
        self.events[req['event']]['parent_receipt'].pop('assembled_packet_digest')
        with self.assertRaises(SystemExit):
            self.call('return', req)
        self.call('return', self.stage('review', 'return', review))
        self.assertEqual(self.lane()['issue_parent']['packet_owner'], 'parent')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('ship'))
        self.records.answer_decision(self.lane()['decision_id'], {'accept': True}, expected_revision=1,
                                     owner_message='merge-answer')
        self.call('admit', self.stage('ship'))
        merged = dict(kind='merged', approved_head=delivery.HEAD, approved_base=delivery.BASE, pr=12,
                      merge_commit='c'*40, merge_ref='observed')
        self.call('return', self.stage('ship', 'return', merged))
        self.assertNotIn('verified_endpoint', self.lane()['issue_parent'])
        self.call('admit', self.stage('verify'))
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', endpoint='other'))
        self.call('return', self.stage('verify', 'return'))
        self.assertEqual(self.lane()['issue_parent']['verified_endpoint'], 'native-result')

    def test_capability_recovery_preserves_bound_parent_before_first_child(self):
        self.activate()
        self.bind()
        binding = self.lane()['issue_parent'].copy()
        self.call('observe', self.request('observe', number=1, observation={
            'kind': 'provisioning-blocked', 'capability': 'workspace-a', 'evidence': 'needs-setup',
            'setup_ref': 'project-guide', 'not_started_ref': 'no-child'}))
        self.call('capability', self.request('capability', capability='workspace-a',
                                            evidence='setup-verified', previous_evidence='needs-setup'))
        self.assertEqual(self.lane()['state'], 'rework')
        self.assertEqual(self.lane()['issue_parent'], binding)
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        self.assertEqual(self.call('reserve', self.reserve)['parent'], binding)
        self.call('admit', self.stage('plan'))

    def test_inventory_refill_preserves_admitted_candidate_until_return(self):
        self.activate()
        self.bind()
        self.call('admit', self.stage('plan'))
        original = self.lane()['candidate_id']
        inventory = self.inputs([1], occupied=['child-plan'])
        self.call('refill', self.request('refill', **inventory))
        self.assertEqual(self.lane()['candidate_id'], original)
        self.call('return', self.stage('plan', 'return', candidate=original))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('test'))
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.assertNotEqual(self.lane()['candidate_id'], original)
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('test', candidate=original))
        self.call('admit', self.stage('test'))

    def test_first_local_review_findings_release_stage_for_rework(self):
        self.activate()
        self.bind()
        self.call('admit', self.stage('implement'))
        self.call('return', self.stage('implement', 'return', dict(kind='local-candidate',
                  head=delivery.HEAD, base=delivery.BASE, candidate_ref='diff', stopped_ref='stopped')))
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.call('admit', self.stage('review'))
        findings = dict(kind='findings', head=delivery.HEAD, base=delivery.BASE,
                        reason='Correct missing check', evidence='review-result', stopped_ref='stopped')
        for field in ('head', 'base'):
            with self.assertRaises(SystemExit):
                self.call('return', self.stage('review', 'return', {**findings, field: 'e' * 40}))
        self.call('return', self.stage('review', 'return', findings))
        lane = self.lane()
        self.assertEqual(lane['state'], 'rework')
        self.assertNotIn('stage_assignment', lane)
        self.assertIsNone(lane['head'])
        self.assertEqual(lane['local_findings'], {'head': delivery.HEAD, 'base': delivery.BASE,
                         'reviewer': 'independent', 'reason': 'Correct missing check', 'evidence': 'review-result'})
        self.assertEqual(self.call('refill', self.request('refill', **self.inputs([1])))['selected'], [1])

    def test_capacity_stale_concurrent_reservation_and_legacy_routes(self):
        self.activate()
        competing = self.request('reserve', number=1)
        competing['revision'] = self.reserve['revision']
        self.events[competing['event']]['request_digest'] = digest(competing)
        self.assertEqual(self.call('reserve', competing)['parent'], self.parent)
        self.bind()
        req = self.stage('plan')
        self.events[req['event']]['occupied'].append('other-worker')
        with self.assertRaises(SystemExit):
            self.call('admit', req)
        self.assertNotIn('stage_assignment', self.lane())
        self.records.create_task('legacy', PROJECT, 'child', metadata={})
        for args in [('prepare-dispatch', 'legacy'), ('ingest', 'legacy', 'report'),
                     ('tick', 'legacy')]:
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.cli(*args)
        with self.assertRaises(Conflict):
            self.records.prepare_operation('legacy-send', 'legacy', 'send_message', {})
        with self.assertRaises(SystemExit):
            self.cli('deliver', 'legacy-send')

    def test_superseded_reviewer_settles_original_pair_without_review_credit(self):
        self.activate()
        self.bind()
        self.call('admit', self.stage('implement'))
        self.call('return', self.stage('implement', 'return', dict(kind='published', pr=12,
                  head=delivery.HEAD, base=delivery.BASE, stopped_ref='stopped', watch_ref='watch',
                  head_repository=PROJECT, head_branch='work/item-1')))
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        self.call('admit', self.stage('review'))
        new_base = 'd' * 40
        inventory = delivery.DeliveryTests.native_input(self, 12, 'PullRequest', headRefOid=delivery.HEAD,
                                baseRefOid=new_base, headRefName='work/item-1')
        self.call('refill', self.request('refill', **inventory))
        self.assertEqual(self.lane()['base'], new_base)
        stale = dict(kind='findings', reason='stale finding', head=delivery.HEAD,
                     base=delivery.BASE, evidence='old-review', stopped_ref='stopped')
        for base in (delivery.BASE, new_base):
            with self.assertRaises(SystemExit):
                self.call('return', self.stage('review', 'return', stale, base=base))
        terminal = dict(kind='superseded', reason='base changed', stopped_ref='stopped')
        proof = dict(quiescent=True, stopped_ref='stopped')
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('review', 'return', terminal, base=new_base, **proof))
        self.call('return', self.stage('review', 'return', terminal, **proof))
        lane = self.lane()
        self.assertEqual((lane['base'], lane['state'], lane['session']), (new_base, 'awaiting-review', None))
        self.assertNotIn('decision_id', lane)
        self.assertNotIn('stage_assignment', lane)
        self.assertNotIn('old-review', str(lane))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('ship'))
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review', base=new_base))
        self.call('admit', self.stage('review', attempt='-new', base=new_base))

    def settle_writer(self, disposition, status):
        self.activate()
        self.bind()
        self.call('admit', self.stage('implement'))
        result = dict(kind=disposition, reason='work interrupted', stopped_ref='host-stopped')
        proof = dict(status=status, stopped_ref='host-stopped', quiescent=True)
        for wrong in (dict(quiescent=False), dict(status='running'), dict(stopped_ref='other'),
                      dict(parent='another-parent'), dict(task='another-task'), dict(run='another-run')):
            with self.subTest(wrong=wrong), self.assertRaises(SystemExit):
                self.call('return', self.stage('implement', 'return', result, **{**proof, **wrong}))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('implement', attempt='-replacement'))
        self.assertEqual(self.cli('delivery', 'state', PROJECT)['charged'], 1)
        req = self.stage('implement', 'return', result, **proof)
        self.call('return', req)
        state = self.cli('delivery', 'state', PROJECT)
        self.assertEqual(state['charged'], 0)
        self.assertEqual(state['lanes'][0]['state'], 'blocked')
        self.assertIsNone(self.lane()['head'])
        self.assertTrue(self.call('return', req)['replayed'])
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('implement', attempt='-replacement'))
        self.call('observe', self.request('observe', number=1, observation=dict(
                  kind='unblocked', evidence='setup-restored', authorization_ref='original-grant')))
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.call('admit', self.stage('implement', attempt='-replacement'))

    def test_cancelled_writer_releases_only_after_quiescence(self):
        self.settle_writer('cancelled', 'cancelled')

    def test_blocked_writer_releases_only_after_quiescence(self):
        self.settle_writer('blocked', 'completed')

    def test_deferred_return_after_pause_persists_evidence_and_wake_across_replay(self):
        self.activate()
        self.bind()
        self.call('admit', self.stage('plan'))
        self.cli('control', 'pause', '--owner-message', 'pause')
        req = self.stage('plan', 'return', {'evidence': 'plan-result'})
        req['wake'] = {'kind': 'reconciliation', 'ref': 'after-plan'}
        self.events[req['event']]['request_digest'] = digest(req)
        before = self.cli('delivery', 'state', PROJECT)
        for action, attempted in [('return', req), ('admit', self.stage('test'))]:
            with self.assertRaises(SystemExit):
                self.call(action, attempted)
        self.assertEqual(before, self.cli('delivery', 'state', PROJECT))
        box = self.cli('control', 'resume', '--owner-message', 'resume')
        answer = self.root / 'answer.json'
        answer.write_text('{"accept":true}')
        self.cli('answer', box['decision_id'], str(answer), '--revision', str(box['revision']),
                 '--owner-message', 'resume-confirmed')
        self.cli('control', 'apply', box['decision_id'])
        self.call('return', req)
        state = self.cli('delivery', 'state', PROJECT)
        receipt = state['stage_returns'][0]
        self.assertEqual(receipt['observation'], {'evidence': 'plan-result'})
        self.assertEqual((receipt['event'], receipt['wake']), (req['event'], req['wake']))
        self.assertEqual((state['lanes'][0]['event'], state['lanes'][0]['wake']), (req['event'], req['wake']))
        next_admit = self.stage('test')
        self.call('admit', next_admit)
        self.assertTrue(self.call('return', req)['replayed'])
        running = self.cli('delivery', 'state', PROJECT)['lanes'][0]
        self.assertEqual((running['event'], running['wake']), (next_admit['event'], next_admit['wake']))
        self.call('return', self.stage('test', 'return'))
        newer = self.cli('delivery', 'state', PROJECT)
        self.assertEqual(newer['stage_returns'][0], receipt)
        self.assertNotEqual(newer['lanes'][0]['wake'], receipt['wake'])
        self.assertTrue(self.call('return', req)['replayed'])
        self.assertEqual(self.cli('delivery', 'state', PROJECT), newer)

    def test_legacy_stage_migration_exposes_only_known_return_fields(self):
        import sqlite3
        self.activate()
        self.bind()
        self.call('admit', self.stage('plan'))
        req = self.stage('plan', 'return')
        self.call('return', req)
        with sqlite3.connect(self.db) as db:
            db.execute('ALTER TABLE t3_stages DROP COLUMN receipt')
            db.execute('PRAGMA user_version=9')
        recovered = self.cli('delivery', 'state', PROJECT)['stage_returns']
        self.assertEqual(recovered, [{'event': req['event'], 'number': 1,
                          'assignment': {k: req[k] for k in ('task', 'run', 'thread', 'stage')}}])

    def test_profile_switch_waits_for_conductor_recovery_and_writer_release(self):
        from datetime import datetime, timezone
        self.pin(self.project)
        session = '22222222-2222-4222-8222-222222222222'
        path = self.root / 'writer.json'
        path.write_text(json.dumps(dict(task_id='work', repository=PROJECT, owner=session,
            metadata=dict(authority_ref='grant', brief='Original work', execution_mode='writer',
                          writer_branch=dict(repository=PROJECT, ref='work/item'),
                          binding=dict(session_id=session, workspace_id='11111111-1111-4111-8111-111111111111',
                                       repo=PROJECT)))))
        task = self.cli('register', str(path))
        operation = self.cli('prepare-dispatch', 'work')
        op = operation['operation_id']
        reservation = operation['request']['reservation_id']
        args = ['--owner-repo', str(self.root), '--owner-commit', 'a'*40, '--runtime-profile', 't3']
        pin = ['config', 'pin', *args, '--owner-message', 'approved-pin']
        with patch('monarchy.__main__.sources', return_value=(self.owner, None)), patch(
                'monarchy.__main__._git', side_effect=lambda root, *args: b'' if 'status' in args else b'a'*40):
            for box in self.cli('config', 'founding', *args)['decisions']:
                self.records.answer_decision(box['decision_id'], {'accept': True}, expected_revision=1,
                                             owner_message='owner-answer')
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            self.records.set_operation_state(op, 'in_flight', expected_state='prepared')
            self.records.set_operation_state(op, 'unknown', expected_state='in_flight')
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            self.assertIsNone(self.prefs.installation_profile())
            with patch('monarchy.conductor.ConductorTransport._binding', return_value={'repo': PROJECT}), patch(
                    'monarchy.conductor.ConductorTransport._scan_message', return_value={'event': 'original'}) as scan, patch(
                    'monarchy.conductor.ConductorTransport._run', side_effect=AssertionError('unexpected transport call')):
                self.assertEqual(self.cli('deliver', op)['state'], 'confirmed')
                self.assertEqual(scan.call_args.args[0]['message_id'], operation['request']['message_id'])
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            self.records.record_outcome('stopped-proof', task['task_id'], dict(
                kind='writer-custody', generation=task['generation'], session_id=session, writer_repository=PROJECT,
                branch_ref='refs/heads/work/item', native_status='idle', processes_stopped=True,
                background_work_clear=True, observed_at=datetime.now(timezone.utc).isoformat(),
                evidence_refs=['native-process-readback']))
            path.write_text(json.dumps(dict(kind='writer-stopped', outcome_id='stopped-proof')))
            self.cli('backlog', 'release', reservation, str(path), '--receipt-id', 'release')
            self.cli(*pin)
            self.assertEqual(self.prefs.installation_profile()['id'], 't3')

    def test_runtime_selection_from_normal_config_commands(self):
        args = ['--owner-repo', str(self.root), '--owner-commit', 'a'*40, '--runtime-profile', 't3']
        with patch('monarchy.__main__.sources', return_value=(self.owner, None)), patch(
                'monarchy.__main__._git', side_effect=[b'', b'a'*40]):
            boxes = self.cli('config', 'founding', *args)['decisions']
            self.assertIn('config.pin-review', [box['payload']['kind'] for box in boxes])
            for box in boxes:
                self.records.answer_decision(box['decision_id'], {'accept': True},
                                             expected_revision=1, owner_message='owner-answer')
            receipt = self.cli('config', 'pin', *args, '--owner-message', 'approved-pin')
        self.assertEqual(self.records.get_pin(receipt['pin_id'])['payload']['runtime_profile']['id'], 't3')


class HostReadbackTests(unittest.TestCase):
    def test_no_service_and_untrusted_socket_hold(self):
        from monarchy import t3_readback
        with tempfile.TemporaryDirectory() as root, patch.object(
                t3_readback, 'SOCKET_PATH', Path(root) / 'readback.sock'):
            with self.assertRaises(ConfigError):
                t3_readback.read_event('event')
            t3_readback.SOCKET_PATH.write_text('{}')
            with self.assertRaises(ConfigError):
                t3_readback.read_event('event')

    def test_read_only_request_and_response_bounds(self):
        import stat
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from monarchy import t3_readback
        endpoint = MagicMock()
        endpoint.parent.lstat.return_value = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
        endpoint.lstat.return_value = SimpleNamespace(st_uid=0, st_mode=stat.S_IFSOCK)
        with patch.object(t3_readback, 'SOCKET_PATH', endpoint), patch.object(
                t3_readback.socket, 'socket') as connect:
            channel = connect.return_value.__enter__.return_value
            channel.recv.side_effect = [b'{"event":"sample"}', b'']
            self.assertEqual(t3_readback.read_event('sample'), {'event': 'sample'})
            self.assertEqual(json.loads(channel.sendall.call_args.args[0]),
                             {'version': 1, 'read_event': 'sample'})
            for chunks in ([b'x' * 4096] * 8 + [b'x'], [b'{"a":1,"a":2}', b''], [b'null', b'']):
                channel.recv.side_effect = chunks
                with self.assertRaises(ConfigError):
                    t3_readback.read_event('sample')
