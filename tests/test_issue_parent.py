"""Exercise public command paths with a synthetic independently held host read model."""
import contextlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from monarchy import supervision
from monarchy.__main__ import main
from monarchy.backlog import Backlog
from monarchy.config import ConfigError
from monarchy.delivery import Delivery
from monarchy.orders import OrdersError, render
from monarchy.preferences import Preferences, digest
from monarchy.records import Conflict, RoyaltyRecords
from monarchy.variants import ROOT
from test_approval import source
import test_conductor_transport as conductor
import test_delivery as delivery

PROJECT = delivery.PROJECT
ASTRA = ('gpt', 'codex', 'gpt-6.2-astra', {'reasoningEffort': 'ultra', 'serviceTier': 'priority'})
OPUS = ('claude', 'claude', 'claude-opus-5-5', {'effort': 'high'})
CONTROL = dict(kind='authentication-credentials', changed_control='credential redaction',
               consequence='a stored log could expose a token', escalation_ref='supervised-change')


def launch_route(provider, launch, family='gpt'):
    route = dict(provider=provider, family=family, launch=launch, verified=True, account='included-account',
                 receipt='checked-plan-' + launch, capacity=True, included=True, overage=False, paid_fallback=False)
    if provider == 'claude':
        route['weekly'] = dict(scope='account-wide-weekly', account=route['account'],
                               fresh_for_launch=True, percent=94.9)
    return route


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
                for instruction in ('one fresh adversarial nonauthor leaf', 'claude-opus-5-5',
                                    'gpt-6.2-astra', 'reasoningEffort ultra and serviceTier priority',
                                    'Tier 1', 'Tier 2', 'Tier 3', 'below 95%', '2027-01-25', 'explicit operator request'):
                    self.assertIn(instruction, text)
                self.assertNotIn(displaced, text)
                self.assertNotIn('Match the actual writer family', text)
                self.assertNotIn('with the Manager', text)
                self.assertEqual(len(orders['rule_ids']), len(set(orders['rule_ids'])))

        secretary = ' '.join(self.cli('orders', 'secretary', '--project', PROJECT)['text'].split())
        self.assertIn('Classify a PR-only item before reserving an issue parent', secretary)
        self.assertIn('Give the Queen a decision only when the operator must change authority', secretary)
        self.assertIn("the Queen's declaration of the step and its existing grant", secretary)
        self.assertNotIn('Select open PRs', secretary)
        self.assertNotIn('sources in an owner review box', secretary)

    def test_selected_orders_delegate_down_and_bubble_up(self):
        self.pin(profile='t3')
        self.pin(self.project)
        routes = {
            'queen': ('including one addressed directly to you', 'Delegate operational work by default through the Emissary',
                      'bring the question to the operator', 'no eligible agent can act'),
            'secretary': ('owning coordinator to the lowest capable, authorized seat',
                          'return it through the coordinator', 'take the question to the Queen'),
            'worker': ('Stage children are leaves', 'A leaf asks its parent to route work',
                       'return the question to the parent', 'The parent reports to the coordinator'),
        }
        for scope in ([], ['--project', PROJECT]):
            for role, instructions in routes.items():
                with self.subTest(scope=scope, role=role):
                    result = self.cli('orders', role, *scope)
                    text = ' '.join(result['text'].split()).lower()
                    for rule in (*instructions, 'routine work pushed up', 'assumes an operator-only decision, flag it',
                                 'until the proper owner confirms acceptance', 'lowest capable, authorized',
                                 'routine progress and evidence with the working owner', 'operator needs',
                                 'credential', 'spending', 'merge or release approval', 'outside contact'):
                        self.assertIn(rule.lower(), text)
                    if role == 'secretary':
                        self.assertEqual(result, self.cli('orders', 'emissary', *scope))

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

        self.native['launch_route'] = launch_route('codex', self.parent['request_id'])

    def lane(self):
        return self.board.state(PROJECT)['lanes'][0]

    def bind(self):
        self.call('bind-parent', self.request('bind-parent', self.native, number=1))

    def stage(self, stage, /, action='admit', observation=None, *, attempt='', continued_run=None, **overrides):
        ids = dict(thread='child-' + stage, task='task-' + stage, run='run-' + stage, stage=stage)
        if stage == 'review':
            ids['thread'] = 'independent'
        for key in ('thread', 'task', 'run'):
            ids[key] += attempt
        if continued_run:
            ids['run'] = continued_run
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
        native['launch_route'] = launch_route('codex', ids['run'])
        if stage in {'implement', 'review'}:
            family, provider, model, settings = (
                getattr(self, 'builder_profile', ('gpt', 'codex', 'gpt-6.2-astra', {})) if stage == 'implement'
                else getattr(self, 'review_profile', ASTRA))
            native['launch_route'] = launch_route(provider, ids['run'], family)
            native['execution_verified'] = True
            native['execution'] = dict(family=family, provider=provider, model=model, settings=settings,
                                       actor=ids['thread'], **{k: ids[k] for k in ('thread', 'task', 'run')})
        if stage == 'implement' and observation:
            native['produced_candidate'] = {k: observation.get(k) for k in ('pr', 'head', 'base')}
            previous = self.lane().get('implementation', {}).get('authorship')
            authors = previous['authors'] if previous else []
            native['source_authorship'] = dict(candidate=native['produced_candidate'], complete=True,
                  source_ref='source-' + ids['run'], previous_digest=digest(previous) if previous else None,
                  authors=[*authors, *getattr(self, 'coauthors', []), native['execution']])
        if stage == 'review':
            lane = self.lane()
            manifest = lane.get('implementation', {}).get('authorship', {})
            target = lane.get('local_candidate') or lane
            native['requested_review_route'] = {k: native['execution'][k] for k in ('provider', 'model', 'settings')}
            native.update(review_target=dict(repository=PROJECT, pr=None if lane.get('local_candidate') else lane['pr'],
                               head=target['head'], base=target['base'], merge_base=target['base'],
                               authors=manifest.get('authors', []), authorship_digest=digest(manifest)),
                          review_access_verified_before_checkout=True, review_checkout_verified=True,
                          independent_leaf_brief_verified=True, review_route_authorized=True,
                          supervision_ref='case-referred')
            control, request = getattr(self, 'control', None), getattr(self, 'owner_request', None)
            tier = 2 if control or request else 1
            native['review_classification'] = dict(target_digest=digest(native['review_target']), diff_ref='diff-checked',
                                                    material_control=control, owner_request=request)
            qualification = dict(target=native['review_target'], execution=native['execution'], tier=tier,
                                 classification=native['review_classification'], launch_route=native['launch_route'])
            families = {author['family'] for author in manifest.get('authors', [])}
            if tier == 2 and families not in ({'gpt'}, {'claude'}):
                qualification['supervision_ref'] = native['supervision_ref']
            gate = dict(issuer='gate-agent', contract='project-policy', transport='designated-check')
            native['review_result'] = dict(
                qualification_digest=digest(qualification),
                required_gate=gate, gate=dict(gate, qualification_digest=digest(qualification), review_ref='review/1'),
                independent_first_pass_verified=True, scope_verified=True, first_observations_ref='independent-notes',
                review_ref='review/1', gate_required=True, gate_policy_verified=True,
                designated_issuer_verified=True, gate_receipt='repo-gate')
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
        proof = dict(pr=12, execution_mode='read-only')
        self.call('admit', self.stage('verify', **proof))
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', endpoint='other', **proof))
        self.call('return', self.stage('verify', 'return', **proof))
        self.assertEqual(self.lane()['issue_parent']['verified_endpoint'], 'native-result')

    def scan_merged_pr(self, branch='work/item-1'):
        inventory = delivery.DeliveryTests.native_input(self, 12, 'PullRequest', headRefOid=delivery.HEAD,
                        baseRefOid=delivery.BASE, headRefName=branch, state='MERGED', merged=True)
        self.call('refill', self.request('refill', **inventory))

    def verify_external_merge(self, *, scans):
        self.publish_for_review()
        decision = self.qualified_round()
        merge = dict(pr=12, head=delivery.HEAD, base=delivery.BASE, merge_commit='c'*40)
        for _ in range(scans):
            self.scan_merged_pr()
            self.assertIn('unapproved_merge_seen', self.lane())
        self.legacy_observe('external-merge', **merge, merge_ref='observed-merge')
        before = self.lane()
        self.assertEqual(before['state'], 'externally-merged')
        self.assertEqual(before['approval'], 'no-matching-owner-approval')
        superseded = self.records.get_decision(decision['decision_id'])
        self.assertEqual(superseded['state'], 'superseded')
        answer = self.root / 'late-answer.json'
        answer.write_text('{"accept":true}')
        with self.assertRaises(SystemExit):
            self.cli('answer', decision['decision_id'], str(answer), '--revision', '1', '--owner-message', 'late')
        with self.assertRaises(SystemExit):
            self.legacy_observe('endpoint-settled', **merge, endpoint='staging', evidence='claim')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('ship'))
        proof = dict(pr=12, execution_mode='read-only')
        for action in ('admit', 'return'):
            for change in (dict(endpoint='production'), dict(merge_commit='f'*40), dict(head='e'*40),
                           dict(base='e'*40), dict(pr=13), dict(execution_mode='writer'), dict(parent='sibling')):
                with self.subTest(action=action, change=change), self.assertRaises(SystemExit):
                    self.call(action, self.stage('verify', action, **{**proof, **change}))
            request = self.stage('verify', action, **proof)
            self.call(action, request)
            self.assertTrue(self.call(action, request)['replayed'])
        after = self.lane()
        self.assertEqual(after['issue_parent']['verified_endpoint'], 'native-result')
        self.assertEqual(after['issue_parent']['verified_candidate'],
                         {k: merge[k] for k in ('head', 'base', 'merge_commit')})
        for key in ('state', 'approval', 'merge_ref', 'merge_commit', 'unapproved_merge_seen'):
            self.assertEqual(after.get(key), before.get(key))
        self.assertEqual(after.get('prior_decision_id'), before.get('prior_decision_id'))
        self.assertEqual(self.records.get_decision(decision['decision_id']), superseded)
        self.assertEqual(after['pr'], merge['pr'])
        self.assertNotIn('decision_id', after)
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('verify', attempt='-again', **proof))

    def test_parent_verifies_external_merge_without_approving_it(self):
        self.verify_external_merge(scans=0)

    def test_parent_verifies_external_merge_after_inventory_reconciliation(self):
        self.verify_external_merge(scans=1)

    def test_external_merge_after_repeated_human_review_inventory(self):
        self.verify_external_merge(scans=2)

    def external_merge_from_reserved_review(self, scans):
        self.publish_for_review()
        self.assertEqual(self.lane()['state'], 'review-reserved')
        for _ in range(scans):
            self.scan_merged_pr()
        self.legacy_observe('external-merge', pr=12, head=delivery.HEAD, base=delivery.BASE,
                            merge_commit='c'*40, merge_ref='external-receipt', stopped_ref='review-not-started')
        return dict(pr=12, execution_mode='read-only')

    def test_external_endpoint_after_repeated_merged_inventory(self):
        proof = self.external_merge_from_reserved_review(2)
        self.call('refill', self.request('refill', **self.inputs([1])))
        before = self.lane()
        self.assertIn('source-ineligible', before['eligibility_holds'])
        self.assertIn('reconcile-observed-external-merge', before['eligibility_holds'])
        self.cli('control', 'pause', '--owner-message', 'pause')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('verify', **proof))
        self.resume_delivery('resume-admission')
        busy = self.stage('verify', **proof)
        self.events[busy['event']]['occupied'].append('occupied-worker')
        with self.assertRaises(SystemExit):
            self.call('admit', busy)
        self.call('admit', self.stage('verify', **proof))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('verify', attempt='-second', **proof))
        self.scan_merged_pr('work/other-item')
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', **proof))
        self.scan_merged_pr()
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', parent='sibling', **proof))
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', authority_verified=False, **proof))
        self.cli('control', 'pause', '--owner-message', 'pause-return')
        req = self.stage('verify', 'return', **proof)
        with self.assertRaises(SystemExit):
            self.call('return', req)
        self.resume_delivery('resume-return')
        self.call('return', req)
        after = self.lane()
        for key in ('state', 'approval', 'merge_ref', 'merge_commit', 'unapproved_merge_seen', 'eligibility_holds'):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after['issue_parent']['verified_endpoint'], 'native-result')
        for stage in ('ship', 'implement'):
            with self.assertRaises(SystemExit):
                self.call('admit', self.stage(stage))

    def renew_scope(self, numbers, cap):
        file = self.root / 'grant.json'
        proposal = dict(project=PROJECT, builder_cap=cap)
        if numbers is not None:
            proposal['references'] = [dict(kind='issue', number=n) for n in numbers]
        file.write_text(json.dumps(proposal))
        box = self.cli('backlog', 'propose', str(file), '--owner-message', 'renew-scope')
        file.write_text('{"accept":true}')
        self.cli('answer', box['decision_id'], str(file), '--revision', str(box['revision']),
                 '--owner-message', 'owner-grant')
        return self.cli('backlog', 'apply', box['decision_id'])['grant_id']

    def test_external_endpoint_checks_current_grant_at_admission_and_return(self):
        self.external_merge_from_reserved_review(0)
        self.check_post_merge_endpoint_authority()

    def test_approved_endpoint_checks_current_grant_at_admission_and_return(self):
        self.publish_for_review()
        decision = self.qualified_round()
        answer = self.root / 'merge-answer.json'
        answer.write_text('{"accept":true}')
        approved = self.cli('answer', decision['decision_id'], str(answer), '--revision', '1',
                            '--owner-message', 'approve-exact-pair')
        self.call('admit', self.stage('ship'))
        merge = dict(kind='merged', approved_head=delivery.HEAD, approved_base=delivery.BASE, pr=12,
                     merge_commit='c'*40, merge_ref='owner-approved-merge')
        self.call('return', self.stage('ship', 'return', merge))
        self.check_post_merge_endpoint_authority()
        self.assertEqual(self.lane()['decision_id'], approved['decision_id'])
        self.assertEqual(self.records.get_decision(approved['decision_id']), approved)

    def check_post_merge_endpoint_authority(self):
        proof = dict(pr=12, execution_mode='read-only')
        before = self.lane()
        previous = before['grant']
        self.assert_endpoint_policy_hold('admit', proof, 6)
        self.renew_scope([2], 2)
        self.call('refill', self.request('refill', **self.inputs([2])))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('verify', **proof))
        self.cli('backlog', 'revoke', PROJECT, '--owner-message', 'withdraw')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('verify', **proof))
        admitted_grant = self.renew_scope([1], 2)
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.assert_endpoint_readback_required('admit', proof)
        busy = self.stage('verify', **proof)
        self.events[busy['event']]['occupied'].extend(['busy-1', 'busy-2'])
        with self.assertRaises(SystemExit):
            self.call('admit', busy)
        self.cli('control', 'pause', '--owner-message', 'pause-admission')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('verify', **proof))
        self.resume_delivery('resume-admission')
        admitted = self.call('admit', self.stage('verify', **proof))
        reopened = json.loads(subprocess.check_output(
            [sys.executable, '-m', 'monarchy', '--state', str(self.db), 'delivery', 'state', PROJECT]))
        self.assertEqual(reopened['lanes'][0]['stage_assignment'], admitted['assignment'])
        self.assertEqual(reopened['lanes'][0]['endpoint_admission_grant'], admitted_grant)
        self.assert_endpoint_policy_hold('return', proof, 5)
        self.cli('backlog', 'revoke', PROJECT, '--owner-message', 'withdraw-before-return')
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', **proof))
        self.renew_scope([2], 3)
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', **proof))
        verified_grant = self.renew_scope(None, 3)
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.assert_endpoint_readback_required('return', proof)
        self.cli('control', 'pause', '--owner-message', 'hold-verification')
        with self.assertRaises(SystemExit):
            self.call('return', self.stage('verify', 'return', **proof))
        self.resume_delivery()
        result = self.stage('verify', 'return', **proof)
        self.call('return', result)
        self.assertTrue(self.call('return', result)['replayed'])
        lane = self.lane()
        receipt = self.cli('delivery', 'state', PROJECT)['stage_returns'][-1]
        self.assertEqual((receipt['original_grant'], receipt['admission_grant'], receipt['verification_grant']),
                         (previous, admitted_grant, verified_grant))
        self.assertEqual(lane['grant'], previous)
        for key in ('state', 'approval', 'pr', 'head', 'base', 'merge_ref', 'merge_commit', 'decision_id'):
            self.assertEqual(lane.get(key), before.get(key))
        self.assertEqual(lane['issue_parent']['verified_endpoint'], 'native-result')
        self.assertEqual(lane['issue_parent']['verified_candidate'],
                         {k: before[k] for k in ('head', 'base', 'merge_commit')})

    def assert_endpoint_policy_hold(self, action, proof, cap):
        policy = self.root / 'project-cap.json'
        policy.write_text(json.dumps({'backlog.builder_cap': cap}))
        self.cli('config', 'override', 'backlog.builder_cap', str(policy),
                 '--project', PROJECT, '--owner-message', 'policy-change-' + action)
        self.assertIn('grant-configuration-changed', self.cli('backlog', 'state', PROJECT)['held_reasons'])
        self.native['orders_sha256'] = self.cli('orders', 'worker', '--project', PROJECT)['sha256']
        with self.assertRaises(SystemExit):
            self.call(action, self.stage('verify', action, **proof))

    def assert_endpoint_readback_required(self, action, proof):
        before = self.cli('delivery', 'state', PROJECT)
        for change in (dict(parent='sibling'), dict(repository='example/other'), dict(issue=2), dict(pr=13),
                       dict(endpoint='production'), dict(head='e'*40), dict(base='f'*40), dict(merge_commit='d'*40),
                       dict(execution_mode='writer'), dict(authority_verified=False), dict(authority_verified=None)):
            with self.subTest(action=action, change=change), self.assertRaises(SystemExit):
                self.call(action, self.stage('verify', action, **{**proof, **change}))
        self.assertEqual(self.cli('delivery', 'state', PROJECT), before)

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

    def publish_for_review(self):
        self.activate()
        self.bind()
        self.call('admit', self.stage('implement'))
        publication = dict(kind='published', pr=12, head=delivery.HEAD, base=delivery.BASE,
                           stopped_ref='writer-stopped', watch_ref='watch', head_repository=PROJECT,
                           head_branch='work/item-1')
        self.call('return', self.stage('implement', 'return', publication))
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        return publication

    def qualified_round(self):
        self.call('admit', self.stage('review'))
        packet = dict(kind='review-ready', packet=self.review(), stopped_ref='reviewer-stopped')
        self.call('return', self.stage('review', 'return', packet))
        decision = self.records.get_decision(self.lane()['decision_id'])
        self.assertEqual(decision['payload']['review_digest'], digest(self.lane()['qualified_review']))
        self.assertEqual(decision['payload']['merge_base'], self.lane()['qualified_review']['qualification']['target']['merge_base'])
        return decision

    def test_claude_builder_requires_astra_ultra_priority(self):
        self.builder_profile = ('claude', 'claude', 'claude-sonnet-4-5', {'effort': 'high'})
        self.publish_for_review()
        for route in [('claude', 'claude', 'claude-opus-5-5', {'effort': 'high'}),
                      ('gpt', 'codex', 'gpt-6.2-astra', {'reasoningEffort': 'ultra'}),
                      ('gpt', 'codex', 'gpt-6.2-astra', {'reasoningEffort': 'high', 'serviceTier': 'priority'}),
                      ('gpt', 'codex', 'gpt-6.2-sol', {'reasoningEffort': 'ultra', 'serviceTier': 'priority'})]:
            self.review_profile = route
            with self.subTest(route=route), self.assertRaises(SystemExit):
                self.call('admit', self.stage('review'))
        self.review_profile = ('gpt', 'codex', 'gpt-6.2-astra', {'reasoningEffort': 'ultra', 'serviceTier': 'priority'})
        self.qualified_round()

    def test_other_family_needs_supervision_and_mixed_or_unknown_holds(self):
        self.activate()
        self.bind()
        for family in ('unknown', 'mixed', 'other'):
            self.builder_profile = (family, 'fixture', 'example-model', {})
            with self.assertRaises(SystemExit):
                self.call('admit', self.stage('implement'))
        self.control = CONTROL
        self.builder_profile = ('gemini', 'example-provider', 'gemini-example', {})
        self.call('admit', self.stage('implement'))
        pub = dict(kind='published', pr=12, head=delivery.HEAD, base=delivery.BASE,
                   stopped_ref='writer-stopped', watch_ref='watch', head_repository=PROJECT, head_branch='work/item-1')
        self.call('return', self.stage('implement', 'return', pub))
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review', supervision_ref=None))
        self.qualified_round()

    def test_tier1_needs_included_codex_and_exact_diff_classification(self):
        self.publish_for_review()
        self.review_profile = OPUS
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review'))
        self.review_profile = ASTRA
        req = self.stage('review')
        native = self.events[req['event']]['native']
        route, facts = native['launch_route'], native['review_classification']
        for change in ({'launch_route': None}, {'launch_route': dict(route, included=False)},
                       {'launch_route': dict(route, launch='previous-run')},
                       {'review_classification': None},
                       {'review_classification': dict(facts, target_digest='another-pair')},
                       {'review_classification': dict(facts, material_control=dict(CONTROL, kind='tracker'))},
                       {'review_classification': dict(facts, material_control=dict(CONTROL, consequence=''))},
                       {'review_classification': dict(facts, material_control=dict(CONTROL, escalation_ref=''))}):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.call('admit', self.stage('review', **change))
        self.qualified_round()
        self.assertEqual(self.lane()['qualified_review']['qualification']['tier'], 1)

    def test_material_tier2_requires_cross_family_and_prelaunch_claude_account(self):
        self.control = CONTROL
        self.publish_for_review()
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review'))
        self.review_profile = OPUS
        for action in ('admit', 'return'):
            result = None if action == 'admit' else dict(kind='review-ready', packet=self.review(), stopped_ref='done')
            req = self.stage('review', action, result)
            native = self.events[req['event']]['native']
            route = native['launch_route']
            weekly = route['weekly']
            bad = [dict(route, **change) for change in (
                {'verified': False}, {'account': ''}, {'included': False}, {'receipt': ''}, {'capacity': False},
                {'paid_fallback': True}, {'overage': True}, {'launch': 'old-run'}, {'weekly': None})]
            bad += [dict(route, weekly=dict(weekly, **change)) for change in (
                {'percent': 95}, {'percent': 100}, {'percent': True}, {'percent': -1}, {'percent': '50'},
                {'fresh_for_launch': False}, {'account': 'other-account'}, {'scope': 'per-project'})]
            for invalid in bad:
                native['launch_route'] = invalid
                with self.subTest(action=action, invalid=invalid), self.assertRaises(SystemExit):
                    self.call(action, req)
            native['launch_route'] = route
            self.call(action, req)
        qualification = self.lane()['qualified_review']['qualification']
        self.assertEqual((qualification['tier'], qualification['classification']['material_control']), (2, CONTROL))

    def test_named_escalation_and_council_authority(self):
        self.builder_profile = OPUS
        self.publish_for_review()
        request = dict(kind='cross-family', repository=PROJECT, pr=12, owner_verified=True, ref='owner-request')
        for invalid in (dict(request, kind='council'), dict(request, owner_verified=False),
                        dict(request, pr=42), dict(request, issue=1), dict(request, kind='high-stakes')):
            self.owner_request = invalid
            with self.subTest(request=invalid), self.assertRaises(SystemExit):
                self.call('admit', self.stage('review'))
        self.owner_request = request
        self.qualified_round()
        self.assertEqual(self.lane()['qualified_review']['qualification']['tier'], 2)

    def test_mixed_source_authors_need_distinct_authorized_tier2_route(self):
        self.coauthors = [dict(actor='prior-author', task='prior-task', run='prior-run', thread='prior-thread',
                               family='claude', provider='claude', model='claude-opus-5-5', settings={'effort': 'high'})]
        self.publish_for_review()
        self.control = CONTROL
        for route in (ASTRA, OPUS):
            self.review_profile = route
            with self.assertRaises(SystemExit):
                self.call('admit', self.stage('review'))
        self.review_profile = ('example', 'example', 'example-review', {'effort': 'high'})
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review', supervision_ref=None))
        self.qualified_round()

    def test_claude_parent_and_nonreview_child_need_launch_account_readback(self):
        self.activate()
        parent_route = launch_route('claude', self.parent['request_id'], 'claude')
        self.native['launch_route'] = dict(parent_route, capacity=False)
        with self.assertRaises(SystemExit):
            self.bind()
        self.native['launch_route'] = parent_route
        self.bind()
        route = launch_route('claude', 'run-plan', 'claude')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('plan', launch_route=dict(route, weekly=None)))
        self.call('admit', self.stage('plan', launch_route=route))

    def test_review_credit_requires_native_provenance_first_observations_and_issuer(self):
        self.publish_for_review()
        for action in ('admit', 'return'):
            result = dict(kind='review-ready', packet=self.review(), stopped_ref='reviewer-stopped')
            req = self.stage('review', action, result if action == 'return' else None)
            native = self.events[req['event']]['native']
            actual = native['execution']
            target = native['review_target']
            wrong = [
                {'execution': None}, {'execution_verified': False},
                {'execution': dict(actual, actor='child-implement')},
                {'execution': dict(actual, provider='wrong-provider')},
                {'execution': dict(actual, family='gpt', model='gpt-6.2-sol', provider='codex')},
                {'execution': dict(actual, settings={'effort': 'medium'})},
                {'execution': dict(actual, model='claude-sonnet-4-5')},
                {'execution': dict(actual, run='another-run')}, {'requested_review_route': {}},
                {'review_target': dict(target, authors=target['authors']+[actual])},
                {'review_target': dict(target, authors=[dict(target['authors'][0], run='old-build')])},
                {'review_target': dict(target, pr=13)}, {'review_target': dict(target, base='f'*40)},
                {'review_target': dict(target, head='f'*40)}, {'review_target': dict(target, merge_base='short')},
                {'review_access_verified_before_checkout': False}, {'review_checkout_verified': False},
                {'independent_leaf_brief_verified': False}, {'review_route_authorized': False}]
            if action == 'return':
                completed = native['review_result']
                wrong += [{'review_target': dict(target, merge_base='f'*40)}]
                wrong += [{'review_result': dict(completed, **delta)} for delta in (
                    {'qualification_digest': 'stale'}, {'independent_first_pass_verified': False},
                    {'scope_verified': False}, {'first_observations_ref': ''}, {'review_ref': 'old'},
                    {'gate_required': None}, {'designated_issuer_verified': False}, {'gate_receipt': ''},
                    {'gate': dict(completed['gate'], transport='comment')},
                    {'gate': dict(completed['gate'], issuer='child-implement')})]
            for change in wrong:
                with self.subTest(action=action, change=change), self.assertRaises(SystemExit):
                    self.call(action, self.stage('review', action, result if action == 'return' else None, **change))
            self.assertNotIn('decision_id', self.lane())
            self.call(action, req)
        lane = self.lane()
        decision = self.records.get_decision(lane['decision_id'])
        self.assertEqual(decision['payload']['review_digest'], digest(lane['qualified_review']))
        self.call('observe', self.request('observe', number=1, observation=dict(
            kind='changed-base', previous={'head': delivery.HEAD, 'base': delivery.BASE},
            head=delivery.HEAD, base='f'*40, reason='base advanced', evidence='new-base')))
        answer = self.root / 'answer.json'
        answer.write_text('{"accept":true}')
        with self.assertRaises(SystemExit):
            self.cli('answer', decision['decision_id'], str(answer), '--revision', '1', '--owner-message', 'human')

    def test_legacy_unqualified_packet_cannot_be_approved_or_shipped(self):
        self.publish_for_review()
        decision = self.qualified_round()
        # A pre-protocol decision has no qualification digest.
        payload = decision['payload'].copy()
        del payload['review_digest']
        self.records._connection.execute('UPDATE decisions SET payload=? WHERE decision_id=?',
                                        (json.dumps(payload), decision['decision_id']))
        answer = self.root / 'approval.json'
        answer.write_text('{"accept":true}')
        with self.assertRaises(SystemExit):
            self.cli('answer', decision['decision_id'], str(answer), '--revision', '1', '--owner-message', 'human')
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('ship'))

    def test_finding_repair_resumes_original_writer_with_new_run(self):
        publication = self.publish_for_review()
        self.call('admit', self.stage('review'))
        self.call('return', self.stage('review', 'return', dict(kind='findings', head=delivery.HEAD,
                  base=delivery.BASE, reason='archived records included', evidence='case', stopped_ref='stopped')))
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('implement', attempt='-replacement'))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('implement'))
        self.builder_profile = ('gpt', 'codex', 'gpt-6.2-sol', {})
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('implement', continued_run='fresh-writer-run'))
        del self.builder_profile
        self.call('admit', self.stage('implement', continued_run='fresh-writer-run'))
        new_head = 'e' * 40
        repair = self.stage('implement', 'return', dict(publication, head=new_head), continued_run='fresh-writer-run')
        proof = self.events[repair['event']]['native']
        original = proof['source_authorship']
        for invalid in (None, dict(original, authors=original['authors'][1:]), dict(original, complete=False),
                        dict(original, previous_digest='stale-chain'), dict(original, source_ref=''),
                        dict(original, candidate=dict(original['candidate'], head=delivery.HEAD))):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                proof['source_authorship'] = invalid
                self.call('return', repair)
        proof['source_authorship'] = original
        self.call('return', repair)
        self.assertEqual([a['run'] for a in self.lane()['implementation']['authorship']['authors']],
                         ['run-implement', 'fresh-writer-run'])
        self.call('refill', self.request('refill', **self.inputs([1, 2])))
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review', head=new_head))
        self.control = CONTROL
        with self.assertRaises(SystemExit):
            self.call('admit', self.stage('review', attempt='-next', head=new_head))
        self.review_profile = OPUS

        def check_complete(action, observation=None):
            req = self.stage('review', action, observation, attempt='-next', head=new_head)
            native = self.events[req['event']]['native']
            target = native['review_target']
            for change in (dict(authors=target['authors'][1:]), dict(authorship_digest='stale')):
                native['review_target'] = dict(target, **change)
                with self.assertRaises(SystemExit):
                    self.call(action, req)
            native['review_target'] = target
            self.call(action, req)
        check_complete('admit')
        packet = self.review()
        packet.update(reviewer='independent-next', published_head=new_head, review_head=new_head)
        packet['checks'][0]['source_revision'] = new_head
        packet['visuals']['candidate']['revision'] = new_head
        check_complete('return', dict(kind='review-ready', packet=packet, stopped_ref='stopped'))
        approved = self.records.get_decision(self.lane()['decision_id'])['payload']
        qualification = self.lane()['qualified_review']['qualification']
        self.assertEqual(qualification['tier'], 2)
        self.assertNotIn('supervision_ref', qualification)
        receipts = [r for r in self.cli('delivery', 'state', PROJECT)['stage_returns'] if 'source_authorship' in r]
        self.assertEqual(len(receipts), 2)
        self.assertEqual(receipts[1]['source_authorship']['previous_digest'], receipts[0]['authorship_digest'])
        self.assertEqual(qualification['target']['authorship_digest'], receipts[1]['authorship_digest'])
        self.assertEqual(approved['head'], new_head)
        self.assertEqual(approved['review_event'], self.lane()['qualified_review']['event'])
        self.assertEqual(approved['review_digest'], digest(self.lane()['qualified_review']))
        # Recover an inconsistent historical journal; the public decision path must hold.
        lane = self.lane()
        lane['implementation']['authorship']['authors'].pop(0)
        self.board._save(PROJECT, lane)
        answer = self.root / 'approval.json'
        answer.write_text('{"accept":true}')
        with self.assertRaises(SystemExit):
            self.cli('answer', lane['decision_id'], str(answer), '--revision', '1', '--owner-message', 'human')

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

    def resume_delivery(self, ref='resume'):
        box = self.cli('control', 'resume', '--owner-message', ref)
        answer = self.root / 'answer.json'
        answer.write_text('{"accept":true}')
        self.cli('answer', box['decision_id'], str(answer), '--revision', str(box['revision']),
                 '--owner-message', ref + '-confirmed')
        self.cli('control', 'apply', box['decision_id'])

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
        self.resume_delivery()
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

    def legacy_observe(self, kind, **data):
        lane = self.lane()
        if lane.get('assignment'):
            data['assignment'] = lane['assignment']
        if lane.get('cycle'):
            data['cycle'] = lane['cycle']
        return self.call('observe', self.request('observe', number=1, observation=dict(kind=kind, **data)))

    def legacy_publish(self, pr=12):
        self.call('refill', self.request('refill', **self.inputs([1])))
        self.legacy_observe('started', session='legacy-writer', native_ref='work', grant=self.grant['grant_id'])
        self.legacy_observe('published', pr=pr, head=delivery.HEAD, base=delivery.BASE,
                            stopped_ref='writer-stopped', watch_ref='watch', head_branch='work/item-1',
                            head_repository=PROJECT)

    @contextlib.contextmanager
    def legacy_transition(self):
        delivery.DeliveryTests.activate(self)
        args = ['--owner-repo', str(self.root), '--owner-commit', 'a'*40, '--runtime-profile', 't3']
        with patch('monarchy.__main__.sources', return_value=(self.owner, None)), patch(
                'monarchy.__main__._git', side_effect=lambda root, *args: b'' if 'status' in args else b'a'*40):
            for box in self.cli('config', 'founding', *args)['decisions']:
                self.records.answer_decision(box['decision_id'], {'accept': True}, expected_revision=1,
                                             owner_message='approved-proposal')
            yield ['config', 'pin', *args, '--owner-message', 'approved-selection']

    def test_profile_switch_preserves_published_review_human_and_endpoint_recovery(self):
        with self.legacy_transition() as pin:
            def held(state):
                self.assertEqual(self.lane()['state'], state)
                with self.assertRaises(SystemExit):
                    self.cli(*pin)
                self.assertIsNone(self.prefs.installation_profile())

            self.legacy_publish()
            held('awaiting-review')
            self.call('refill', self.request('refill', **self.inputs([1])))
            held('review-reserved')
            self.legacy_observe('started', session='independent', native_ref='review-work')
            self.legacy_observe('review-ready', packet=self.review(), stopped_ref='review-stopped')
            held('human-review')
            approval = self.root / 'answer.json'
            approval.write_text('{"accept":true}')
            self.cli('answer', self.lane()['decision_id'], str(approval), '--revision', '1', '--owner-message', 'human')
            self.legacy_observe('merged', pr=12, approved_head=delivery.HEAD, approved_base=delivery.BASE,
                                merge_commit='c'*40, merge_ref='merge-readback')
            held('merged')
            endpoint = dict(pr=12, head=delivery.HEAD, base=delivery.BASE, merge_commit='c'*40,
                            endpoint='requested-staging', evidence='observed-release')
            with self.assertRaises(SystemExit):
                self.legacy_observe('endpoint-settled', **dict(endpoint, merge_commit='e'*40))
            self.legacy_observe('endpoint-settled', **endpoint)
            self.cli(*pin)
            self.assertEqual(self.prefs.installation_profile()['id'], 't3')

    def register_conductor_reader(self):
        reader = dict(session_id=conductor.SOURCE, workspace_id=conductor.SOURCE_WORKSPACE, repo=PROJECT)
        emissary = dict(session_id=conductor.SESSION, workspace_id=conductor.WORKSPACE, repo=PROJECT)
        path = self.root / 'reader.json'
        path.write_text(json.dumps(dict(task_id='reader', owner=conductor.SOURCE, repository=PROJECT,
            metadata=dict(execution_mode='read-only', authority_ref='grant', brief='Inspect source',
                          binding=reader, royalty_id='project-team', emissary_binding=emissary))))
        return self.cli('register', str(path))

    def reader_binding_reads(self, task):
        profile = task['metadata']['binding']['profile']
        return [conductor.workspace(conductor.SOURCE_WORKSPACE),
                       conductor.status(conductor.SOURCE, conductor.SOURCE_WORKSPACE),
                       dict(conductor.session(conductor.SOURCE), model=profile['model'],
                            effort=profile['effort'], fastMode=profile['fast_mode'])]

    def receive_reader(self, task, report, report_id=conductor.MESSAGE):
        source_read = self.reader_binding_reads(task)
        envelope = dict(version=1, kind='monarchy.report', royalty_id='project-team', task_id='reader',
                        attempt_id='1', report_id=report_id, sender_session_id=conductor.SOURCE,
                        recipient_session_id=conductor.SESSION, report=report)
        read = conductor.Runner([conductor.workspace(), conductor.status(), conductor.session(),
                                 conductor.event(text=conductor.report_text(envelope)), *source_read])
        with patch('monarchy.__main__.ConductorTransport', return_value=conductor.ConductorTransport(read)):
            return self.cli('ingest', 'reader', 'native-event')

    def test_profile_selection_waits_for_worker_question_and_exact_answer_delivery(self):
        with self.legacy_transition() as pin:
            task = self.register_conductor_reader()
            path = self.root / 'answer.json'
            source_read = self.reader_binding_reads(task)
            self.receive_reader(task, dict(status='decision', summary='Decision needed',
                question='Continue with the revised scope?', evidence=[], next_action='Wait for answer'))
            self.assertEqual(self.cli('tick', 'reader')['consumed'], 1)
            decision = self.records.list_decisions(task_id='reader')[0]['decision_id']
            for state in ('owner_decision', 'deliver_answer', 'deliver_prepared_operation'):
                self.assertEqual(self.cli('status', 'reader')['next_action'], state)
                with self.subTest(state=state), self.assertRaises(SystemExit):
                    self.cli(*pin)
                self.assertIsNone(self.prefs.installation_profile())
                if state == 'owner_decision':
                    path.write_text('{"accept":true}')
                    self.cli('answer', decision, str(path), '--revision', '1', '--owner-message', 'owner-answer')
                if state == 'deliver_answer':
                    op = self.cli('prepare-answer', decision)['operation_id']
            request = self.records.get_operation(op)['request']
            observed = conductor.event(text=request['text'], request_id=request['message_id'],
                                       sender=None, destination=conductor.SOURCE)
            send = conductor.Runner([*source_read, {}, conductor.page(), *source_read, conductor.page([observed])])
            with patch('monarchy.__main__.ConductorTransport', return_value=conductor.ConductorTransport(send)):
                self.assertEqual(self.cli('deliver', op)['state'], 'unknown')
                with self.assertRaises(SystemExit):
                    self.cli(*pin)
                self.assertEqual(self.cli('deliver', op)['state'], 'confirmed')
                self.assertEqual(self.cli('prepare-answer', decision)['operation_id'], op)
                self.assertEqual(self.cli('deliver', op)['state'], 'confirmed')
                writes = [args for args, _ in send.calls if args[2:4] == ['message', 'create']]
                self.assertEqual(len(writes), 1)
            self.cli(*pin)
            self.assertEqual(self.prefs.installation_profile()['id'], 't3')

    def test_conductor_receive_and_profile_selection_serialize_across_restarts(self):
        with self.legacy_transition() as pin:
            self.register_conductor_reader()
            payload = dict(status='progress', summary='Inspected source', routine=True,
                           evidence=[], next_action='Finish the inspection')
            receipt = dict(envelope=dict(report_id='native-progress', report=payload))
            connect = sqlite3.connect

            def competing_cli(*args):
                # Zero busy timeout makes lock contention deterministic.
                def no_wait(path, **kwargs):
                    return connect(path, **{**kwargs, 'timeout': 0})
                with patch('sqlite3.connect', side_effect=no_wait), self.assertRaises(SystemExit):
                    self.cli(*args)

            def receive(*args):
                competing_cli(*pin)
                return receipt

            with patch.object(conductor.ConductorTransport, 'accept_report',
                              side_effect=conductor.TransportError('native read timed out')):
                with self.assertRaises(SystemExit):
                    self.cli('ingest', 'reader', 'native-event')
            with patch.object(conductor.ConductorTransport, 'accept_report', side_effect=receive):
                accepted = self.cli('ingest', 'reader', 'native-event')
            self.assertIsNone(self.prefs.installation_profile())
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            with patch.object(conductor.ConductorTransport, 'accept_report', return_value=receipt):
                self.assertEqual(self.cli('ingest', 'reader', 'native-event'), accepted)

            # Consume the durable report in a new process. Replays keep its receipt.
            tick = subprocess.run([sys.executable, '-m', 'monarchy', '--state', str(self.db),
                                   'tick', 'reader'], check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(tick.stdout)['consumed'], 1)
            with patch.object(conductor.ConductorTransport, 'accept_report', return_value=receipt):
                replay = self.cli('ingest', 'reader', 'native-event')
            self.assertEqual(replay['sequence'], accepted['sequence'])
            self.assertTrue(replay['processed_at'])
            self.assertEqual(self.cli('tick', 'reader')['consumed'], 0)

            check_answers = supervision.has_outstanding_worker_work

            def check_during_pin(db):
                competing_cli('ingest', 'reader', 'later-event')
                return check_answers(db)

            with patch.object(conductor.ConductorTransport, 'accept_report') as read:
                with patch.object(supervision, 'has_outstanding_worker_work', side_effect=check_during_pin) as check:
                    self.cli(*pin)
                    check.assert_called_once()
                with self.assertRaises(SystemExit):
                    self.cli('ingest', 'reader', 'later-event')
                read.assert_not_called()
            events = self.records._connection.execute(
                'SELECT event_id FROM events WHERE task_id=?', ('reader',)).fetchall()
            self.assertEqual([event['event_id'] for event in events], ['native-progress'])

    def test_confirmed_read_only_dispatch_and_blocker_retain_original_route(self):
        with self.legacy_transition() as pin:
            task = self.register_conductor_reader()
            op = self.cli('prepare-dispatch', 'reader')
            request = op['request']
            observed = conductor.event(text=request['text'], request_id=request['message_id'],
                                       sender=None, destination=conductor.SOURCE)
            send = conductor.Runner([*self.reader_binding_reads(task), {}, conductor.page([observed])])
            with patch('monarchy.__main__.ConductorTransport', return_value=conductor.ConductorTransport(send)):
                self.assertEqual(self.cli('deliver', op['operation_id'])['state'], 'confirmed')
            self.assertEqual(self.cli('status', 'reader')['next_action'], 'continue_assignment')
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            self.receive_reader(task, dict(status='blocked', summary='Waiting for source', evidence=[],
                                           next_action='Recover source'), report_id=conductor.SOURCE)
            self.cli('tick', 'reader')
            self.assertEqual(self.cli('status', 'reader')['next_action'], 'resolve_blocker')
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            self.settle_reader_and_select(task, pin)

    def test_conductor_completion_settles_before_profile_selection(self):
        with self.legacy_transition() as pin:
            task = self.register_conductor_reader()
            self.settle_reader_and_select(task, pin)

    def settle_reader_and_select(self, task, pin):
        receipt = dict(status='complete', source_revision=delivery.HEAD, summary='Inspection complete',
                       evidence=[], next_action='Verify source')
        self.receive_reader(task, receipt)
        self.assertEqual(self.cli('tick', 'reader')['consumed'], 1)
        self.assertEqual(self.cli('status', 'reader')['next_action'], 'verify_result')
        with self.assertRaises(SystemExit):
            self.cli(*pin)
        proof = self.root / 'verification.json'
        proof.write_text(json.dumps(dict(source_revision=delivery.HEAD, observed_revision=delivery.HEAD,
                                         reviewer='independent', evidence={'checks': ['unit']})))
        self.cli('verify', 'reader', str(proof))
        with self.assertRaises(SystemExit):
            self.cli('verify', 'reader', str(proof))
        self.receive_reader(task, receipt)
        self.assertEqual(self.cli('tick', 'reader')['consumed'], 0)
        self.assertTrue(self.cli('status', 'reader')['complete'])
        kinds = [o['payload']['kind'] for o in self.records.list_outcomes(task_id='reader')]
        self.assertEqual(kinds.count('completed'), 1)
        self.assertEqual(kinds.count('verified'), 1)
        self.cli(*pin)
        self.assertEqual(self.prefs.installation_profile()['id'], 't3')

    def test_closed_cycle_archives_release_switch_but_pending_reports_hold(self):
        with self.legacy_transition() as pin:
            self.legacy_publish()
            self.legacy_observe('closed-without-merge', pr=12, head=delivery.HEAD,
                                base=delivery.BASE, closed_ref='closed')
            self.legacy_observe('reopen-issue', pr=12, grant=self.grant['grant_id'],
                                closed_ref='closed', issue_ref='reopened', authorization_ref='continue')
            archive = self.records.get_event(self.lane()['prior_cycle'])
            self.assertTrue(archive['processed_at'])
            self.legacy_publish(pr=13)
            self.legacy_observe('closed-without-merge', pr=13, head=delivery.HEAD,
                                base=delivery.BASE, closed_ref='closed-again')
            # Historical archive rows predate the processed timestamp.
            self.records._connection.execute('UPDATE events SET processed_at=NULL WHERE event_id=?',
                                             (archive['event_id'],))
            self.records.create_task('other-task', PROJECT, 'worker')
            self.records.record_event('pending-report', 'other-task', 1, 'worker', 'report', {'summary': 'done'})
            with self.assertRaises(SystemExit):
                self.cli(*pin)
            claim = self.records.claim_events('worker', 'other-task')
            self.records.ack_events(claim['claim_id'], 'worker', ['pending-report'])
            self.cli(*pin)
            self.assertEqual(self.prefs.installation_profile()['id'], 't3')
            self.assertEqual(self.records.get_event(archive['event_id'])['payload']['pr'], 12)

    def test_unavailable_readback_rolls_back_board_and_custody(self):
        self.activate()
        self.bind()
        req = self.stage('implement')
        before = self.cli('delivery', 'state', PROJECT)
        with patch('monarchy.t3_readback.read_event', side_effect=ConfigError('readback timed out')):
            with self.assertRaises(SystemExit):
                self.call('admit', req)
        self.assertEqual(self.cli('delivery', 'state', PROJECT), before)
        self.call('admit', req)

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
            channel.recv.side_effect = TimeoutError()
            with self.assertRaises(ConfigError):
                t3_readback.read_event('event-timeout')
            for chunks in ([b'x' * 4096] * 8 + [b'x'], [b'{"a":1,"a":2}', b''], [b'null', b'']):
                channel.recv.side_effect = chunks
                with self.assertRaises(ConfigError):
                    t3_readback.read_event('sample')
