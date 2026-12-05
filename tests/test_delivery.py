"""Release slots, reconcile provisioning, recover exact-head human review and custody."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from monarchy.backlog import Backlog
from monarchy.backlog_selection import GitHubBacklog
from monarchy.delivery import Delivery
from monarchy.preferences import Preferences
from monarchy.records import Conflict, RoyaltyRecords, RecordError
from monarchy.supervision import Royalty
from test_approval import source
from test_backlog_selection import connection, native, NativeReads

PROJECT = 'example/project'
HEAD = 'a' * 40
BASE = 'b' * 40
WAKE = {'kind': 'reconciliation', 'ref': 'native-monitor/job-1'}
SESSION = '22222222-2222-4222-8222-222222222222'


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'royalty.sqlite3'
        self.records = RoyaltyRecords(self.db)
        self.addCleanup(lambda: self.records.close())
        self.board = Delivery(self.records)
        self.host = 'native-project-host'
        self.sequence = 0

    def activate(self, cap=1, required_checks=('unit',)):
        p = Preferences(self.records)
        owner = source({'voice.zone': 'UTC'}, 'owner')
        proj = source(
            {'project.repository': PROJECT, 'project.required_checks': list(required_checks)}, 'project'
        )
        for box in p.founding(owner, proj):
            self.records.answer_decision(
                box['decision_id'],
                {'accept': True},
                expected_revision=box['revision'],
                owner_message='founder',
            )
        p.pin(owner, proj, owner_message='approved-source', monarchy_revision='a' * 40)

        backlog = Backlog(self.records)
        proposal = backlog.propose(PROJECT, owner_message='scope', builder_cap=cap)
        self.records.answer_decision(
            proposal['decision_id'], {'accept': True}, expected_revision=1, owner_message='scope-answer'
        )
        self.grant = backlog.apply(proposal['decision_id'])

    def params(self, **values):
        self.sequence += 1
        return dict(
            project=PROJECT,
            host=self.host,
            revision=self.board.state(PROJECT)['revision'],
            event='native-return-' + str(self.sequence),
            wake=WAKE,
            **values
        )

    def inputs(self, numbers, **changes):
        reader = GitHubBacklog(runner=NativeReads({n: native(n, 'Issue') for n in numbers}))
        snapshot = reader.read(PROJECT, [{'kind': 'issue', 'number': n} for n in numbers])
        classifications = [
            dict(
                reference={'kind': 'issue', 'number': i['number']},
                source_digest=i['source_digest'],
                bucket='other-bugs',
                priority=i['number'],
                size=1,
                wanted=True,
                dependencies=[],
                dependencies_complete=True,
                ownership='clear',
                planned_branch='work/item-' + str(i['number']),
                priority_surface=None,
                evidence_ref='classification-01',
            )
            for i in snapshot['items']
        ]
        data = dict(
            snapshot=snapshot, classifications=classifications, occupied=[], capability='workspace-a'
        )
        data.update(changes)
        return data

    def refill(self, numbers, **changes):
        return self.board.record('refill', self.params(**self.inputs(numbers, **changes)))

    def observe(self, number, kind, **facts):
        lane = next(r for r in self.state()['lanes'] if r['number'] == number)
        if kind == 'published':
            facts.setdefault('head_repository', PROJECT)
            facts.setdefault('head_branch', lane['branch'])
        if kind == 'changed-head':
            facts.setdefault('base', lane.get('base'))
        if lane.get('assignment'):
            facts.setdefault('assignment', lane['assignment'])
        if kind in {'changed-head', 'changed-base'}:
            facts.setdefault('previous', {'base': lane.get('base'), 'head': lane.get('head')})
        return self.board.record(
            'observe', self.params(number=number, observation=dict(kind=kind, **facts))
        )

    def state(self):
        return self.board.state(PROJECT)

    def reopen(self):
        self.records.close()
        self.records = RoyaltyRecords(self.db)
        self.board = Delivery(self.records)

    def review(self):
        return dict(
            why='Readers need a working link.',
            change='Corrected the destination.',
            impact='Navigation reaches the requested page.',
            inspect='Follow the link on the Help page.',
            risk='The old route must still redirect.',
            decision='Approve merging the published change?',
            pull_request=12,
            head_repository=PROJECT,
            head_branch='work/item-1',
            published_head=HEAD,
            base_head=BASE,
            review_head=HEAD,
            reviewer='independent',
            review_ref='review/1',
            unresolved_findings=[],
            mergeable=True,
            draft=False,
            checks=[
                dict(
                    name='unit',
                    repository=PROJECT,
                    source_revision=HEAD,
                    status='completed',
                    conclusion='success',
                )
            ],
            visuals={
                'base': {'label': 'Before: help', 'ref': 'safe/base.png', 'revision': BASE},
                'candidate': {'label': 'After: help', 'ref': 'safe/after.png', 'revision': HEAD},
                'privacy_checked': True,
            },
            host_ref='pull/12/watch/event-1',
        )

    def to_review(self, *, required_checks=('unit',)):
        self.activate(required_checks=required_checks)
        self.assertEqual(self.refill([1, 2])['selected'], [1])
        self.observe(1, 'started', session=SESSION, native_ref='native/work/11')
        self.reopen()
        self.assertEqual(self.state()['lanes'][0]['session'], SESSION)
        self.observe(
            1, 'published', pr=12, head=HEAD, base=BASE, stopped_ref='stopped:11', watch_ref='pr-watch:12'
        )
        self.reopen()
        self.assertEqual(self.state()['lanes'][0]['watch_ref'], 'pr-watch:12')
        self.assertEqual(self.refill([1, 2])['selected'], [1])
        with self.assertRaises(Conflict):
            self.observe(1, 'started', session=SESSION, native_ref='wrong-review')
        self.observe(1, 'started', session='independent', native_ref='native/review/1')
        self.assertEqual(self.refill([1, 2])['selected'], [])

    def test_review_packet_reserves_human_decision_and_recovers_after_restart(self):
        self.to_review()
        packet = self.review()
        for key, value in [
            ('checks', []),
            ('review_head', BASE),
            ('reviewer', SESSION),
            ('mergeable', False),
            ('draft', True),
            ('visuals', {}),
            ('visuals', {'no_visible_change': ''}),
            ('risk', ''),
        ]:
            with self.subTest(key=key), self.assertRaises(RecordError):
                self.observe(
                    1, 'review-ready', packet={**packet, key: value}, stopped_ref='review-return'
                )
        self.observe(1, 'review-ready', packet=packet, stopped_ref='review-return')
        self.reopen()
        lane = self.state()['lanes'][0]
        self.assertEqual(lane['packet'], packet)
        self.assertEqual(lane['state'], 'human-review')
        self.assertEqual(self.refill([1, 2])['selected'], [2])
        merge = dict(
            pr=12,
            approved_head=HEAD,
            approved_base=BASE,
            merge_commit='c' * 40,
            merge_ref='host/merge/12',
        )
        with self.assertRaises(Conflict):
            self.observe(1, 'merged', **merge)
        self.records.answer_decision(
            lane['decision_id'], {'accept': True}, expected_revision=1, owner_message='owner-merge-12'
        )
        self.observe(1, 'merged', **merge)
        self.assertEqual(self.state()['lanes'][0]['state'], 'merged')

    def test_changed_head_invalidates_pending_packet_and_new_reviewer_is_required(self):
        self.to_review()
        self.observe(
            1,
            'review-ready',
            packet={**self.review(), 'visuals': {'no_visible_change': 'Internal indexing only.'}},
            stopped_ref='review-return',
        )
        old = self.state()['lanes'][0]['decision_id']
        self.observe(1, 'changed-head', head='e' * 40, reason='Updated PR head', evidence='host/new-head')
        self.assertNotIn('packet', self.state()['lanes'][0])
        self.assertEqual(self.records.get_decision(old)['state'], 'superseded')
        with self.assertRaises(Conflict):
            self.observe(
                1,
                'merged',
                pr=12,
                approved_head=HEAD,
                approved_base=BASE,
                merge_commit=HEAD,
                merge_ref='old',
            )

    def test_two_slots_block_once_on_capability_other_capability_remains_eligible(self):
        self.activate(2)
        data = self.inputs([1, 2, 3], capabilities={'3': 'workspace-b'})
        first = self.params(**data)
        self.assertEqual(self.board.record('refill', first)['selected'], [1, 2])
        self.assertTrue(self.board.record('refill', first)['replayed'])
        self.assertEqual(self.state()['charged'], 2)
        observation = dict(
            capability='workspace-a',
            evidence='host/unsupported',
            setup_ref='guide/supported-checkout',
            not_started_ref='native/neither-worker-launched',
        )
        with self.assertRaises(Conflict):
            self.observe(
                1,
                'provisioning-blocked',
                **observation,
                siblings=[{'number': 3, 'not_started_ref': 'wrong-reservation'}]
            )
        self.assertIn(
            'new_prerequisite',
            self.observe(
                1,
                'provisioning-blocked',
                **observation,
                siblings=[{'number': 2, 'not_started_ref': 'native/nonlaunch-2'}]
            ),
        )
        self.assertEqual(self.state()['lanes'][1]['not_started_ref'], 'native/nonlaunch-2')
        self.assertEqual(len(self.state()['prerequisites']), 1)
        self.reopen()
        self.assertEqual(self.state()['charged'], 0)
        self.assertEqual(self.board.record('refill', self.params(**data))['selected'], [3])
        self.assertEqual(
            self.board.record('refill', self.params(**data))['disposition'], 'waiting-for-wake'
        )
        with self.assertRaises(Conflict):
            self.board.record(
                'capability',
                self.params(
                    capability='workspace-a',
                    evidence='host/unsupported',
                    previous_evidence='host/unsupported',
                ),
            )
        self.board.record(
            'capability',
            self.params(
                capability='workspace-a',
                evidence='host/provisioned',
                previous_evidence='host/unsupported',
            ),
        )
        self.assertEqual(self.board.record('refill', self.params(**data))['selected'], [1])

    def test_superseded_host_cannot_dispatch_and_uncertain_attempt_retains_custody(self):
        self.activate(2)
        self.refill([1, 2])
        self.observe(1, 'uncertain', operation='operation:original')
        self.observe(2, 'started', session='active-2', native_ref='native/active-2')
        self.reopen()
        transfer = dict(
            successor='new-host',
            authority_ref='authorised-succession',
            predecessor_settled_ref='host/stopped',
            acceptance_ref='new-host/accept',
            verified_lane_events={str(r['number']): r['event'] for r in self.state()['lanes']},
        )
        with self.assertRaises(Conflict):
            self.board.record('transfer', self.params(**transfer))
        with self.assertRaises(Conflict):
            self.observe(
                1, 'reconciled', operation='different', readback='read', disposition='not-started'
            )
        self.observe(
            1,
            'reconciled',
            operation='operation:original',
            readback='native/not-started',
            disposition='not-started',
        )
        transfer['verified_lane_events'] = {str(r['number']): r['event'] for r in self.state()['lanes']}
        self.board.record('transfer', self.params(**transfer))
        with self.assertRaises(Conflict):
            self.refill([1, 2])
        self.host = 'new-host'
        self.reopen()
        self.assertEqual(self.state()['lanes'][1]['session'], 'active-2')
        self.assertEqual(self.state()['host'], self.host)
        self.assertEqual(self.refill([1, 2])['selected'], [])

    def test_eligibility_and_zero_inventory_recovery_on_cli(self):
        data = self.inputs([1, 2, 3])
        data['classifications'][0]['wanted'] = False
        data['classifications'][1]['ownership'] = 'owned'
        data['classifications'][2]['dependencies_complete'] = False
        with self.assertRaises(Conflict):
            self.board.record('refill', self.params(**data))
        self.activate(2)
        result = self.board.record('refill', self.params(**data))
        self.assertEqual(result['selected'], [])
        self.assertEqual(len(result['held']), 3)
        file = self.db.parent / 'empty-window.json'
        file.write_text(
            json.dumps(self.params(snapshot=None, classifications=[], occupied=[], capability='host'))
        )
        cli = [sys.executable, '-B', '-m', 'monarchy', '--state', str(self.db), 'delivery']
        self.assertEqual(json.loads(subprocess.check_output(cli + ['refill', str(file)]))['selected'], [])
        recovered = json.loads(subprocess.check_output(cli + ['state', PROJECT]))
        self.assertEqual(recovered['scan']['wake'], WAKE)
        self.assertEqual(recovered['scan']['owner'], self.host)

    def register_task(self, name, session, metadata):
        b = {
            'repo': PROJECT,
            'session_id': session,
            'workspace_id': '11111111-1111-4111-8111-111111111111',
        }
        data = Preferences(self.records).bind(
            dict(
                task_id=name,
                repository=PROJECT,
                owner=session,
                metadata=dict(
                    binding=b,
                    authority_ref='direct-assignment',
                    brief='One bounded assignment.',
                    **metadata
                ),
            )
        )
        self.records.create_task(name, PROJECT, session, metadata=data['metadata'])

    def test_normal_prepare_and_admission_honor_combined_capacity(self):
        self.activate()
        self.refill([1])
        self.observe(1, 'started', session=SESSION, native_ref='work/1')
        self.observe(1, 'published', pr=10, head=HEAD, stopped_ref='stopped/1', watch_ref='pr/10')
        self.refill([1, 2])
        self.register_task(
            'ordinary',
            SESSION,
            dict(
                execution_mode='writer', writer_branch={'repository': PROJECT, 'ref': 'feature/unrelated'}
            ),
        )
        with self.assertRaises(Conflict):
            Royalty(self.records).prepare_dispatch('ordinary')
        reviewer = '00000003-2222-4222-8222-222222222222'
        self.register_task('review', reviewer, dict(execution_mode='read-only', delivery_lane=1))
        operation = Royalty(self.records).prepare_dispatch('review')
        self.assertEqual(self.state()['charged'], 1)
        with self.assertRaises(Conflict):
            self.observe(1, 'started', session='forged', native_ref='wrong')
        with self.assertRaises(Conflict):
            self.observe(1, 'started', session=reviewer, native_ref='unconfirmed')
        self.assertEqual(self.state()['lanes'][0]['dispatch_operation'], operation['operation_id'])
        with self.assertRaisesRegex(Conflict, 'unresolved external effects'):
            self.board.record(
                'transfer',
                self.params(
                    successor='successor',
                    authority_ref='owner/transfer',
                    predecessor_settled_ref='host/stopped',
                    acceptance_ref='successor/accept',
                    verified_lane_events={'1': self.state()['lanes'][0]['event']},
                ),
            )

    def test_linked_identities_survive_repeated_and_narrower_windows(self):
        self.activate(2)
        raw = {2: native(2, 'Issue'), 22: native(22)}
        issue = raw[2]['data']['repository']['issueOrPullRequest'].copy()
        issue['repository'] = {'nameWithOwner': PROJECT}
        raw[22]['data']['repository']['issueOrPullRequest']['closingIssuesReferences'] = connection(
            [issue]
        )
        reader = GitHubBacklog(runner=NativeReads(raw))
        data = self.inputs([2])

        def reconcile(refs):
            snapshot = reader.read(PROJECT, refs)
            facts = []
            for item in snapshot['items']:
                fact = dict(
                    data['classifications'][0],
                    reference={'kind': item['kind'], 'number': item['number']},
                    source_digest=item['source_digest'],
                )
                if item['kind'] == 'pull-request':
                    fact.update(bucket='open-prs', planned_branch=None)
                facts.append(fact)
            return self.board.record(
                'refill', self.params(**{**data, 'snapshot': snapshot, 'classifications': facts})
            )

        issue_ref = {'kind': 'issue', 'number': 2}
        both = [issue_ref, {'kind': 'pull-request', 'number': 22}]
        self.assertEqual(reconcile(both)['selected'], [22])
        self.reopen()
        self.assertEqual(reconcile(both)['selected'], [])
        self.assertEqual(reconcile([issue_ref])['selected'], [])
        self.assertEqual(self.state()['lanes'][0]['aliases'], [2])

    def test_hold_and_missing_inventory_guard_existing_review_or_rework(self):
        self.activate()
        self.refill([1])
        self.observe(1, 'started', session=SESSION, native_ref='native/build')
        self.observe(1, 'published', pr=12, head=HEAD, base=BASE, stopped_ref='end', watch_ref='pr-watch')
        for kind in ['awaiting-review', 'rework']:
            if kind == 'rework':
                self.observe(1, 'findings', head=HEAD, reason='Update needed', evidence='review/12')
            data = self.inputs([1])
            data['classifications'][0].update(wanted=False, dependencies_complete=False)
            result = self.board.record('refill', self.params(**data))
            self.assertEqual(result['selected'], [])
            self.assertTrue(
                {'dependencies-unresolved', 'not-wanted'} <= set(result['held'][0]['reasons'])
            )
            self.assertEqual(self.refill([2], occupied=['occupied'])['selected'], [])
            self.assertEqual(self.state()['lanes'][0]['state'], kind)

    def test_prepublication_review_and_generation_fence(self):
        self.activate()
        self.refill([1])
        self.observe(1, 'started', session=SESSION, native_ref='worker/first-run')
        first = self.state()['lanes'][0]['assignment']
        self.observe(
            1,
            'local-candidate',
            head=HEAD,
            base=BASE,
            candidate_ref='safe/diff',
            stopped_ref='worker/first-return',
        )
        self.refill([1])
        self.observe(1, 'started', session='independent', native_ref='review/second-run')
        self.reopen()
        current = self.state()['lanes'][0]['assignment']
        self.assertEqual(
            current, {'session': 'independent', 'generation': 2, 'native_ref': 'review/second-run'}
        )
        with self.assertRaises(Conflict):
            self.observe(
                1,
                'parked',
                assignment=first,
                reason='old return',
                next_owner=self.host,
                settled_ref='old',
            )
        with self.assertRaises(Conflict):
            self.observe(1, 'review-ready', packet=self.review(), stopped_ref='review/return')
        self.observe(
            1,
            'prepublication-reviewed',
            head=HEAD,
            base=BASE,
            reviewer='independent',
            review_ref='review/local',
            stopped_ref='review/return',
        )
        with self.assertRaises(Conflict):
            self.observe(
                1, 'published', pr=12, head='f' * 40, base=BASE, stopped_ref='end', watch_ref='watch'
            )
        self.observe(1, 'published', pr=12, head=HEAD, base=BASE, stopped_ref='end', watch_ref='watch')
        self.assertEqual(self.state()['lanes'][0]['state'], 'awaiting-review')

    def test_base_change_invalidates_decision_and_stale_watch_is_refused(self):
        self.to_review()
        self.observe(1, 'review-ready', packet=self.review(), stopped_ref='review/return')
        old = self.state()['lanes'][0]['decision_id']
        self.observe(
            1, 'changed-base', head=HEAD, base='d' * 40, reason='Base advanced', evidence='watch/base'
        )
        self.assertEqual(self.records.get_decision(old)['state'], 'superseded')
        with self.assertRaises(Conflict):
            self.observe(
                1,
                'changed-base',
                head=HEAD,
                base=BASE,
                reason='Delayed return',
                evidence='watch/old',
                previous={'head': HEAD, 'base': BASE},
            )
        self.assertEqual(self.state()['lanes'][0]['base'], 'd' * 40)

    def test_owner_send_back_and_pr_closure_with_no_fictitious_findings(self):
        self.to_review()
        self.observe(1, 'review-ready', packet=self.review(), stopped_ref='review/return')
        decision = self.state()['lanes'][0]['decision_id']
        self.records.answer_decision(
            decision,
            {'accept': False, 'disposition': 'rework'},
            expected_revision=1,
            owner_message='owner-send-back',
        )
        self.observe(1, 'owner-return', head=HEAD, base=BASE, disposition='rework')
        self.assertEqual(self.state()['lanes'][0]['owner_return'], decision)
        self.observe(1, 'closed-without-merge', pr=12, head=HEAD, base=BASE, closed_ref='pr/closed')
        self.reopen()
        self.assertEqual(self.state()['lanes'][0]['state'], 'closed')

    def test_observed_hold_fences_an_already_reserved_start(self):
        self.activate()
        self.refill([1])
        data = self.inputs([1])
        data['classifications'][0]['wanted'] = False
        self.board.record('refill', self.params(**data))
        with self.assertRaises(Conflict):
            self.observe(1, 'started', session=SESSION, native_ref='stale-assignment')
        self.assertEqual(self.state()['charged'], 1)
        self.refill([1])
        self.observe(1, 'started', session=SESSION, native_ref='eligible-assignment')

    def native_input(self, number, kind, **fields):
        raw = native(number, kind)
        raw['data']['repository']['issueOrPullRequest'].update(fields)
        label = 'issue' if kind == 'Issue' else 'pull-request'
        ref = {'kind': label, 'number': number}
        snapshot = GitHubBacklog(runner=NativeReads({number: raw})).read(PROJECT, [ref])
        data = self.inputs([number])
        fact = data['classifications'][0]
        fact.update(reference=ref, source_digest=snapshot['items'][0]['source_digest'])
        if label == 'pull-request':
            fact.update(planned_branch=None, bucket='open-prs')
        return {**data, 'snapshot': snapshot}

    def test_uncertain_nonlaunch_keeps_live_hold(self):
        self.activate()
        self.refill([1])
        self.observe(1, 'uncertain', operation='task/dispatch/1')
        data = self.inputs([1])
        data['classifications'][0]['wanted'] = False
        self.board.record('refill', self.params(**data))
        self.observe(
            1, 'reconciled', operation='task/dispatch/1', disposition='not-started', readback='no/worker'
        )
        self.reopen()
        with self.assertRaises(Conflict):
            self.observe(1, 'started', session=SESSION, native_ref='stale')
        self.assertEqual(self.state()['lanes'][0]['eligibility_holds'], ['not-wanted'])

    def test_reserved_unadmitted_writer_refreshes_only_after_fresh_evidence(self):
        self.activate()
        self.refill([1])
        before = self.board.candidate(PROJECT, 1)
        data = self.native_input(1, 'Issue', title='Corrected description')
        self.board.record('refill', self.params(**data))
        self.reopen()
        after = self.board.candidate(PROJECT, 1)
        from monarchy.backlog_selection import validate_candidate

        self.assertNotEqual(before['candidate_id'], after['candidate_id'])
        self.assertEqual(validate_candidate(after, data['snapshot']), after)
        binding = {
            'repo': PROJECT,
            'session_id': SESSION,
            'workspace_id': '11111111-1111-4111-8111-111111111111',
        }
        task = {
            'task_id': 'refreshed',
            'repository': PROJECT,
            'owner': SESSION,
            'metadata': {'brief': 'Address the tracked issue.', 'binding': binding},
        }
        backlog = Backlog(self.records)
        bound = backlog.bind(task, after, self.grant['grant_id'])
        self.records.create_task('refreshed', PROJECT, SESSION, metadata=bound['metadata'])
        operation = backlog.prepare('refreshed', after, data['snapshot'])
        drift = self.native_input(1, 'Issue', title='Another update')
        self.board.record('refill', self.params(**drift))
        self.assertEqual(self.board.candidate(PROJECT, 1)['candidate_id'], after['candidate_id'])
        with self.assertRaises(Conflict):
            self.records.set_operation_state(
                operation['operation_id'],
                'in_flight',
                expected_state='prepared',
                backlog_snapshot=drift['snapshot'],
            )

    def test_existing_pr_local_and_published_revisions_remain_independent(self):
        self.activate()
        data = self.native_input(12, 'PullRequest', headRefOid=HEAD, baseRefOid=BASE)
        self.board.record('refill', self.params(**data))
        self.observe(12, 'started', session=SESSION, native_ref='local/work')
        new_head, new_base = 'c' * 40, 'd' * 40
        self.observe(
            12,
            'local-candidate',
            head=new_head,
            base=new_base,
            candidate_ref='local/diff',
            stopped_ref='worker/end',
        )
        self.board.record('refill', self.params(**data))
        self.reopen()
        lane = self.state()['lanes'][0]
        self.assertEqual((lane['head'], lane['base']), (HEAD, BASE))
        self.assertEqual(
            (lane['local_candidate']['head'], lane['local_candidate']['base']), (new_head, new_base)
        )
        self.observe(12, 'started', session='independent', native_ref='review/local')
        self.observe(
            12,
            'prepublication-reviewed',
            head=new_head,
            base=new_base,
            reviewer='independent',
            review_ref='local/pass',
            stopped_ref='review/end',
        )
        self.board.record('refill', self.params(**data))
        self.observe(
            12,
            'published',
            pr=12,
            head=new_head,
            base=new_base,
            watch_ref='pr/watch',
            stopped_ref='local/end',
        )
        self.assertEqual(self.state()['lanes'][0]['head'], new_head)

    def test_changed_head_and_base_are_atomic(self):
        self.to_review()
        self.observe(1, 'review-ready', packet=self.review(), stopped_ref='review/done')
        decision = self.state()['lanes'][0]['decision_id']
        self.observe(
            1,
            'changed-head',
            head='c' * 40,
            base='d' * 40,
            reason='PR advanced',
            evidence='PR/fresh-read',
        )
        lane = self.state()['lanes'][0]
        self.assertEqual((lane['head'], lane['base']), ('c' * 40, 'd' * 40))
        self.assertEqual(self.records.get_decision(decision)['state'], 'superseded')

    def test_zero_hosted_requires_known_complete_policy_and_independent_green_local_runs(self):
        self.to_review(required_checks=[])
        packet = self.review()
        green = {**packet['checks'][0], 'verifier': 'independent', 'ref': 'local/unit-result'}
        evidence = dict(
            repository=PROJECT,
            pull_request=12,
            head=HEAD,
            base=BASE,
            complete=True,
            hosted_required=[],
            hosted_policy_ref='host/combined-branch-rules',
            local_policy_ref='source/requirements',
            local_required=['unit'],
            local_runs=[green],
        )
        packet['checks'] = []
        for delta in (
            {'complete': False},
            {'hosted_required': ['hosted-unit']},
            {'local_runs': []},
            {'base': HEAD},
            {'local_runs': [{**green, 'source_revision': BASE}]},
            {'local_runs': [{**green, 'verifier': SESSION}]},
        ):
            with self.subTest(delta=delta), self.assertRaises(RecordError):
                self.observe(
                    1,
                    'review-ready',
                    packet={**packet, 'check_policy': {**evidence, **delta}},
                    stopped_ref='review/return',
                )
        with self.assertRaises(RecordError):
            self.observe(1, 'review-ready', packet=packet, stopped_ref='review/return')
        self.observe(
            1, 'review-ready', packet={**packet, 'check_policy': evidence}, stopped_ref='review/return'
        )
        self.assertEqual(self.state()['lanes'][0]['state'], 'human-review')

    def test_conflicting_native_branch_persists_against_narrower_windows_and_packets(self):
        self.to_review()
        data = self.native_input(
            12, 'PullRequest', headRefOid=HEAD, baseRefOid=BASE, headRefName='unrelated/branch'
        )
        self.board.record('refill', self.params(**data))
        self.refill([1])
        self.reopen()
        self.assertEqual(self.state()['lanes'][0]['identity_conflict']['branch'], 'unrelated/branch')
        with self.assertRaises(Conflict):
            self.observe(1, 'review-ready', packet=self.review(), stopped_ref='review/return')
        data = self.native_input(
            12, 'PullRequest', headRefOid=HEAD, baseRefOid=BASE, headRefName='work/item-1'
        )
        self.board.record('refill', self.params(**data))
        with self.assertRaises(Conflict):
            self.observe(
                1,
                'review-ready',
                packet={**self.review(), 'head_repository': 'unrelated/repo'},
                stopped_ref='review/return',
            )
        self.observe(1, 'review-ready', packet=self.review(), stopped_ref='review/return')
        self.assertEqual(self.state()['lanes'][0]['state'], 'human-review')

    def test_nonlaunch_clears_failed_preparation_and_succession_fences_old_task(self):
        self.activate()
        self.refill([1])
        self.observe(1, 'started', session=SESSION, native_ref='worker/assignment')
        self.observe(
            1, 'published', pr=12, head=HEAD, base=BASE, watch_ref='watch', stopped_ref='worker/end'
        )
        self.refill([1])
        reviewer = '00000003-2222-4222-8222-222222222222'
        metadata = dict(execution_mode='read-only', delivery_lane=1)
        self.register_task('review-one', reviewer, metadata)
        first = Royalty(self.records).prepare_dispatch('review-one')
        self.observe(1, 'uncertain', operation=first['operation_id'])
        with self.assertRaises(Conflict):
            self.observe(
                1,
                'reconciled',
                operation=first['operation_id'],
                disposition='not-started',
                readback='unresolved',
            )
        self.records.set_operation_state(first['operation_id'], 'failed', expected_state='prepared')
        self.observe(
            1,
            'reconciled',
            operation=first['operation_id'],
            disposition='not-started',
            readback='native/nonlaunch',
        )
        self.reopen()
        self.assertNotIn('dispatch_operation', self.state()['lanes'][0])
        self.register_task('stale-review', reviewer, metadata)
        transfer = self.params(
            successor='successor',
            authority_ref='transfer',
            predecessor_settled_ref='stopped',
            acceptance_ref='acceptance',
            verified_lane_events={'1': self.state()['lanes'][0]['event']},
        )
        self.board.record('transfer', transfer)
        self.host = 'successor'
        self.refill([1])
        with self.assertRaises(Conflict):
            Royalty(self.records).prepare_dispatch('stale-review')
        custody = {'host': self.host, 'epoch': transfer['event']}
        self.register_task('successor-review', reviewer, dict(metadata, delivery_custody=custody))
        valid = Royalty(self.records).prepare_dispatch('successor-review')
        self.records.set_operation_state(valid['operation_id'], 'in_flight', expected_state='prepared')
        self.assertEqual(self.state()['lanes'][0]['dispatch_operation'], valid['operation_id'])
