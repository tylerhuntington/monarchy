"""Configuration custody survives restart and prevents source/default drift."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from monarchy.records import RoyaltyRecords, Conflict
from monarchy.preferences import Preferences, read_source


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'sources'
        self.repo.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('remote', 'add', 'origin', 'https://github.com/example/project.git')
        self.git('config', 'user.email', 'test' + '@' + 'example.invalid')
        (self.repo / 'owner.json').write_text('{"voice.zone":"America/Los_Angeles"}\n')
        (self.repo / 'project.json').write_text('{"project.repository":"example/project","project.required_checks":["unit"]}\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Synthetic sources')
        self.sha = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', self.sha)
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/main')
        self.db = self.root / 'royalty.db'
        self.records = RoyaltyRecords(self.db)
        self.prefs = Preferences(self.records)
        self.owner = read_source(self.repo, self.sha, 'owner.json', 'owner')
        self.project = read_source(self.repo, self.sha, 'project.json', 'project')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode().strip()

    def tearDown(self):
        self.records.close()
        self.tmp.cleanup()

    def approve(self):
        boxes = self.prefs.founding(self.owner, self.project)
        for box in boxes:
            self.records.answer_decision(box['decision_id'], {'accept': True},
                                         expected_revision=box['revision'], owner_message='trusted-owner-answer')

    def pin(self):
        self.approve()
        return self.prefs.pin(self.owner, self.project, owner_message='trusted-pin-answer', monarchy_revision='a' * 40)

    def test_founding_answers_are_required_and_reused(self):
        with self.assertRaises(ValueError):
            self.prefs.pin(self.owner, self.project, owner_message='not-a-founding-answer', monarchy_revision='a' * 40)
        first = self.prefs.founding(self.owner, self.project)
        self.assertEqual(len(first), 2)
        self.approve()
        pin = self.prefs.pin(self.owner, self.project, owner_message='trusted-pin-answer', monarchy_revision='a' * 40)
        self.assertEqual(self.prefs.founding(self.owner, self.project), [])
        self.assertEqual(pin['payload']['owner']['sha256'], self.owner['sha256'])

    def test_pin_exact_bytes_offline_and_restart(self):
        pin = self.pin()
        (self.repo / 'owner.json').write_text('invalid new working bytes')
        self.records.close()
        self.records = RoyaltyRecords(self.db)
        self.prefs = Preferences(self.records)
        view = self.prefs.show('example/project')
        self.assertFalse(view['held'])
        self.assertEqual(view['pin_id'], pin['pin_id'])
        self.assertEqual(view['config']['voice.zone']['value'], 'America/Los_Angeles')
        self.assertEqual(view['sources']['owner']['bytes'], '{"voice.zone":"America/Los_Angeles"}\n')

    def test_read_source_rejects_branch_partial_sha_and_unmerged_project(self):
        for rev in ('main', self.sha[:8]):
            with self.assertRaises(ValueError): read_source(self.repo, rev, 'owner.json', 'owner')
        self.git('checkout', '-b', 'candidate')
        (self.repo / 'project.json').write_text('{"project.repository":"example/other"}')
        self.git('commit', '-am', 'Unmerged project')
        with self.assertRaises(ValueError):
            read_source(self.repo, self.git('rev-parse', 'HEAD'), 'project.json', 'project')

    def test_missing_confirmation_and_false_answer_never_grant(self):
        boxes = self.prefs.founding(self.owner, self.project)
        for box in boxes:
            self.records.answer_decision(box['decision_id'], {'accept': False},
                                         expected_revision=box['revision'], owner_message='owner-no')
        with self.assertRaises(ValueError):
            self.prefs.pin(self.owner, self.project, owner_message='later-reference-only', monarchy_revision='a' * 40)

    def test_changed_defaults_hold_until_repin(self):
        from unittest.mock import patch
        self.pin()
        with patch('monarchy.preferences.defaults_digest', return_value='f' * 64):
            self.assertTrue(self.prefs.show('example/project')['held'])
            with self.assertRaises(ValueError): self.prefs.require_current('example/project')

    def test_pause_is_royalty_bound_and_persists(self):
        self.pin()
        self.prefs.override('royalty.paused', True, owner_message='owner-pause')
        self.records.close()
        self.records = RoyaltyRecords(self.db)
        self.prefs = Preferences(self.records)
        self.assertTrue(self.prefs.show('example/project')['config']['royalty.paused']['value'])
        with self.assertRaises(ValueError): self.prefs.override('royalty.paused', False, owner_message='unconfirmed-resume')
        with self.assertRaises(ValueError): self.prefs.require_current('example/project')

    def test_project_override_cannot_control_another_project_or_royalty(self):
        self.pin()
        with self.assertRaises(ValueError):
            self.prefs.override('royalty.paused', True, owner_message='project-input', project='example/project')

    def test_v1_migration_preserves_records_and_unknown_operations(self):
        task=self.records.create_task('t','example/project','worker',metadata={})
        self.records.prepare_operation('op','t','send_message',{'generation':1})
        # Preserve a genuine pre-custody unknown operation without admitting it
        # through the newer worker-mode gate to manufacture historical state.
        self.records._connection.execute("UPDATE operations SET state='unknown' WHERE operation_id='op'")
        self.records.close()
        con=sqlite3.connect(self.db)
        con.execute('DROP TABLE pins'); con.execute('DROP TABLE overrides')
        con.execute('PRAGMA user_version=1'); con.close()
        self.records=RoyaltyRecords(self.db)
        self.assertEqual(self.records.get_task('t'),task)
        self.assertEqual(self.records.get_operation('op')['state'],'unknown')
        self.assertEqual(self.records._connection.execute('PRAGMA user_version').fetchone()[0],10)

    def test_new_project_cannot_restore_older_royalty_owner_without_box(self):
        self.pin()
        (self.repo / 'owner.json').write_text('{"voice.zone":"America/Los_Angeles","owner.slots":8}')
        self.git('commit','-am','New owner profile')
        newer=read_source(self.repo,self.git('rev-parse','HEAD'),'owner.json','owner')
        for box in self.prefs.founding(newer,self.project):
            self.records.answer_decision(box['decision_id'],{'accept':True},expected_revision=box['revision'],owner_message='new-owner-answer')
        self.prefs.pin(newer,self.project,owner_message='new-owner-pin',monarchy_revision='a'*40)
        (self.repo / 'project.json').write_text('{"project.repository":"example/other"}')
        self.git('commit','-am','Another project')
        self.git('update-ref','refs/remotes/origin/main',self.git('rev-parse','HEAD'))
        self.git('remote','set-url','origin','https://github.com/example/other.git')
        other=read_source(self.repo,self.git('rev-parse','HEAD'),'project.json','project')
        self.assertTrue(self.prefs.founding(self.owner,other))
        with self.assertRaises(ValueError):
            self.prefs.pin(self.owner,other,owner_message='unconfirmed-rollback',monarchy_revision='a'*40)
        self.assertFalse(self.prefs.show('example/project')['held'])

    def test_numeric_acceptance_cannot_authorize_pin(self):
        for box in self.prefs.founding(self.owner,self.project):
            self.records.answer_decision(box['decision_id'],{'accept':1},expected_revision=box['revision'],owner_message='numeric-answer')
        with self.assertRaises(ValueError):
            self.prefs.pin(self.owner,self.project,owner_message='pin',monarchy_revision='a'*40)

    def test_restrictive_override_history_never_loses_restrictions(self):
        self.pin()
        self.prefs.override('backlog.builder_cap',2,owner_message='royalty-limit')
        self.prefs.override('backlog.builder_cap',5,owner_message='project-limit',project='example/project')
        self.prefs.override('archive.protected_workspaces',['scratch-a'],owner_message='protect-a')
        self.prefs.override('archive.protected_workspaces',['scratch-b'],owner_message='protect-b')
        config=self.prefs.show('example/project')['config']
        self.assertEqual(config['backlog.builder_cap']['value'],2)
        self.assertEqual(config['archive.protected_workspaces']['value'],['scratch-a','scratch-b'])

    def test_pinned_explain_replays_preset_and_explicit_history(self):
        project = 'example/project'
        ttl = 'policy.production.validity_minutes'
        visual = 'policy.visual.required_evidence'
        preset = {'layer': 'overrides', 'kind': 'preset', 'preset': 'cautious'}
        explicit = {'layer': 'overrides', 'kind': 'explicit'}
        self.pin()

        def explain(key, *files):
            args = [sys.executable, '-m', 'monarchy']
            if not files:
                args.extend(['--state', str(self.db)])
            args.extend(['config', 'explain', key])
            args.extend(files or ('--project', project))
            view = json.loads(subprocess.check_output(args))
            self.assertFalse(view['held'])
            if not files:
                self.assertEqual(view['effective_digest'], self.prefs.show(project)['effective_digest'])
            return view['config'][key]

        self.prefs.override('policy.preset', 'cautious', owner_message='sample-preset', project=project)
        preview = self.root / 'session.json'
        preview.write_text('{"policy.preset":"cautious"}')
        row = explain(ttl)
        self.assertEqual(row, explain(ttl, '--overrides', str(preview)))
        self.assertEqual(row['why']['overrides'], 'preset cautious')
        self.assertEqual(row['effective_sources'], [preset])
        for proposal, value, source in [(60, 20, preset), (20, 20, preset), (11, 11, explicit)]:
            self.prefs.override(ttl, proposal, owner_message='sample-' + str(proposal), project=project)
            row = explain(ttl)
            self.assertEqual((row['value'], row['effective_sources']), (value, [source]))
        self.prefs.override(visual, ['annotated-before-after'], owner_message='sample-evidence', project=project)
        row = explain(visual)
        self.assertEqual(row['value'], ['screenshot', 'walkthrough', 'annotated-before-after'])
        self.assertEqual(row['effective_sources'], [{'layer': 'defaults', 'kind': 'default'}, preset, explicit])

    def test_pinned_explain_minimum_in_both_directions(self):
        key = 'backlog.builder_cap'
        project = 'example/project'
        (self.repo / 'project.json').write_text(json.dumps({'project.repository': project, key: 4}))
        self.git('commit', '-am', 'Project limit')
        head = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', head)
        self.project = read_source(self.repo, head, 'project.json', 'project')
        self.pin()
        for proposal, value, layer in [(6, 4, 'project'), (4, 4, 'project'), (2, 2, 'overrides')]:
            self.prefs.override(key, proposal, owner_message='sample-' + str(proposal), project=project)
            result = subprocess.check_output([sys.executable, '-m', 'monarchy', '--state', str(self.db),
                                              'config', 'explain', key, '--project', project])
            row = json.loads(result)['config'][key]
            self.assertEqual(row['layers'], ['defaults', 'project', 'overrides'])
            self.assertEqual((row['value'], row['effective_sources']),
                             (value, [{'layer': layer, 'kind': 'explicit'}]))

    def test_project_source_repository_must_match_its_remote(self):
        self.git('remote','set-url','origin','https://github.com/example/wrong.git')
        with self.assertRaises(ValueError): read_source(self.repo,self.sha,'project.json','project')

    def configured_task(self):
        self.pin()
        data=self.prefs.bind({'task_id':'work','repository':'example/project',
                             'owner':'22222222-2222-4222-8222-222222222222',
                             'metadata':{'authority_ref':'owner-task','brief':'Original task',
                                         'execution_mode':'writer',
                                         'writer_branch':{'repository':'example/project','ref':'work/configured'},
                                         'binding':{'session_id':'22222222-2222-4222-8222-222222222222',
                                                    'workspace_id':'11111111-1111-4111-8111-111111111111',
                                                    'repo':'example/project'}}})
        return self.records.create_task(data['task_id'],data['repository'],data['owner'],metadata=data['metadata'])

    def test_bound_profile_and_orders_accompany_dispatch(self):
        from monarchy.supervision import Royalty
        task=self.configured_task()
        operation=Royalty(self.records).prepare_dispatch('work')
        self.assertEqual(task['metadata']['binding']['profile']['model'],'gpt-6-astra')
        self.assertIn('<!-- rule:',operation['request']['text'])
        self.assertTrue(operation['request']['text'].endswith('Original task'))

    def test_pause_between_preparation_and_admission_blocks_send_not_readback(self):
        from monarchy.supervision import Royalty
        self.configured_task()
        operation=Royalty(self.records).prepare_dispatch('work')
        self.prefs.override('royalty.paused',True,owner_message='pause-after-prepare')
        with self.assertRaises(ValueError):
            self.records.set_operation_state(operation['operation_id'],'in_flight',expected_state='prepared')
        self.assertEqual(self.records.get_operation(operation['operation_id'])['state'],'prepared')

    def test_changed_pin_requires_rebinding_even_when_worker_orders_are_unchanged(self):
        from monarchy.preferences import admission_check
        task=self.configured_task()
        (self.repo/'owner.json').write_text('{"voice.zone":"America/Los_Angeles","owner.slots":8}')
        self.git('commit','-am','Change capacity')
        newer=read_source(self.repo,self.git('rev-parse','HEAD'),'owner.json','owner')
        for box in self.prefs.founding(newer,self.project):
            self.records.answer_decision(box['decision_id'],{'accept':True},expected_revision=box['revision'],owner_message='approve-capacity')
        self.prefs.pin(newer,self.project,owner_message='pin-capacity',monarchy_revision='a'*40)
        with self.assertRaises(ValueError):admission_check(self.records,task)

    def test_widening_project_change_requires_its_exact_answered_box(self):
        self.pin()
        (self.repo/'project.json').write_text('{"project.repository":"example/project","project.required_checks":[]}')
        self.git('commit','-am','Change required checks')
        self.git('update-ref','refs/remotes/origin/main',self.git('rev-parse','HEAD'))
        project=read_source(self.repo,self.git('rev-parse','HEAD'),'project.json','project')
        boxes=self.prefs.founding(self.owner,project)
        self.assertEqual(len(boxes),1)
        self.assertIn('project.required_checks',boxes[0]['payload']['proposed']['project_widening'])
        with self.assertRaises(ValueError):
            self.prefs.pin(self.owner,project,owner_message='reference-without-answer',monarchy_revision='a'*40)

    def test_source_symlink_and_git_replacement_are_not_trusted(self):
        (self.repo/'alias.json').symlink_to('owner.json')
        self.git('add','alias.json');self.git('commit','-m','Add symbolic source')
        newer=self.git('rev-parse','HEAD')
        with self.assertRaises(ValueError):read_source(self.repo,newer,'alias.json','owner')
        (self.repo/'owner.json').write_text('{"voice.zone":"UTC"}')
        self.git('commit','-am','Replacement bytes')
        self.git('replace',self.sha,self.git('rev-parse','HEAD'))
        self.assertEqual(read_source(self.repo,self.sha,'owner.json','owner')['bytes'],self.owner['bytes'])

    def test_oversized_cumulative_override_is_rolled_back(self):
        self.pin()
        protected=['scratch-{}'.format(i) for i in range(64)]
        self.prefs.override('archive.protected_workspaces',protected,owner_message='protect-existing')
        with self.assertRaises(ValueError):
            self.prefs.override('archive.protected_workspaces',['extra-scratch'],owner_message='invalid-growth')
        self.assertEqual(self.prefs.show('example/project')['config']['archive.protected_workspaces']['value'],protected)

    def test_pause_before_adoption_blocks_legacy_admission(self):
        self.records.create_task('legacy','example/project','worker',metadata={})
        self.records.prepare_operation('legacy-op','legacy','send_message',{'generation':1})
        self.prefs.override('royalty.paused',True,owner_message='pause-before-adoption')
        with self.assertRaises(ValueError):
            self.records.set_operation_state('legacy-op','in_flight',expected_state='prepared')

    def test_oversized_orders_fail_before_founding(self):
        value=lambda prefix,count:[prefix+str(i).zfill(2)+'x'*253 for i in range(count)]
        data={'project.repository':'example/project','project.required_checks':value('c',64),
              'project.merge_labels':value('m',64),'project.priority_surfaces':value('p',40)}
        (self.repo/'project.json').write_text(json.dumps(data))
        self.git('commit','-am','Large project data')
        self.git('update-ref','refs/remotes/origin/main',self.git('rev-parse','HEAD'))
        project=read_source(self.repo,self.git('rev-parse','HEAD'),'project.json','project')
        with self.assertRaises(ValueError):self.prefs.founding(self.owner,project)
        self.assertFalse(self.records.has_pins())

    def test_combined_brief_and_orders_must_fit_before_registration(self):
        self.pin()
        data={'task_id':'large','repository':'example/project','owner':'worker',
              'metadata':{'brief':'x'*49152,'binding':{'session_id':'worker','repo':'example/project'}}}
        with self.assertRaises(ValueError):self.prefs.bind(data)

    def test_pin_checks_existing_overrides_together_with_candidate(self):
        self.prefs.override('voice.forbidden_characters',[chr(i) for i in range(0x500,0x540)],owner_message='restrict-characters')
        owner={'voice.zone':'UTC','voice.forbidden_characters':[chr(i) for i in range(0x400,0x440)]}
        (self.repo/'owner.json').write_text(json.dumps(owner))
        self.git('commit','-am','More owner restrictions')
        source=read_source(self.repo,self.git('rev-parse','HEAD'),'owner.json','owner')
        with self.assertRaises(ValueError):self.prefs.founding(source,self.project)
        self.assertFalse(self.records.has_pins())

    def test_owner_path_discovery_is_pinned_and_holds_on_invalid_native_candidate(self):
        from monarchy.config import PREFERENCES_PATH, ConfigError
        path = self.repo / PREFERENCES_PATH
        path.parent.mkdir()
        path.write_text('{"voice.zone":"UTC"}')  # Legacy shape in the native location.
        self.git('add', PREFERENCES_PATH)
        self.git('commit', '-m', 'Invalid native document alongside legacy source')
        head = self.git('rev-parse', 'HEAD')
        self.assertEqual(read_source(self.repo, self.sha, None, 'owner'), self.owner)
        with self.assertRaises(ConfigError):
            read_source(self.repo, head, None, 'owner')
        self.assertEqual(read_source(self.repo, head, 'owner.json', 'owner')['bytes'], self.owner['bytes'])

    def test_native_profile_through_founding_pin_register_and_dispatch(self):
        import shutil
        from uuid import UUID
        from monarchy.config import PREFERENCES_PATH
        root = Path(__file__).resolve().parents[1]
        # Pin requires a clean toolkit commit. Keep it separate from both the
        # owner checkout (modified after pin) and the journal used by the CLI.
        toolkit = self.root / 'toolkit'
        shutil.copytree(root / 'monarchy', toolkit / 'monarchy',
                        ignore=shutil.ignore_patterns('__pycache__'))
        for args in [('init', '-q'), ('add', 'monarchy'),
                     ('-c', 'user.name=Fixture', '-c', 'user.email=fixture' + '@' + 'example.invalid',
                      'commit', '-qm', 'Synthetic toolkit')]:
            subprocess.run(['git', *args], cwd=toolkit, check=True)

        def cli(*args):
            result = subprocess.run([sys.executable, '-B', '-m', 'monarchy',
                                     '--state', str(self.db), *map(str, args)],
                                    cwd=toolkit, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        from monarchy.preferences import read_policy
        ttl = 'policy.production.validity_minutes'
        evidence = 'policy.visual.required_evidence'
        profile = json.loads((root / 'examples/preferences.json').read_text())
        profile['settings'].update({'policy.preset': 'standard', ttl: 74})
        project = {'project.repository': 'example/project', ttl: 52, evidence: ['walkthrough']}
        (self.repo / 'project.json').write_text(json.dumps(project))
        notes = {'queen': 'Summarize in two paragraphs.', 'emissary': 'Quote the reference.',
                 'worker': profile['settings']['orders.notes.worker']}
        for role, note in notes.items():
            profile['settings']['orders.notes.' + role] = note
        path = self.repo / PREFERENCES_PATH
        path.parent.mkdir()
        path.write_text(json.dumps(profile))
        self.git('add', PREFERENCES_PATH, 'project.json')
        self.git('commit', '-m', 'Native owner preferences')
        head = self.git('rev-parse', 'HEAD')
        self.git('update-ref', 'refs/remotes/origin/main', head)
        sources = ('--owner-repo', self.repo, '--owner-commit', head,
                   '--project-repo', self.repo, '--project-commit', head, '--project-file', 'project.json')
        boxes = cli('config', 'founding', *sources)['decisions']
        self.assertEqual(len(boxes), 2)
        answer = self.root / 'answer.json'
        answer.write_text('{"accept": true}')
        for box in boxes:
            cli('answer', box['decision_id'], answer, '--revision', box['revision'], '--owner-message', 'fixture-answer')
        pin = cli('config', 'pin', *sources, '--owner-message', 'fixture-pin')
        path.unlink()
        self.prefs.override(ttl, 38, owner_message='sample-limit', project='example/project')
        self.prefs.override(evidence, [], owner_message='sample-visual', project='example/project')
        values = read_policy(self.records, 'example/project')
        self.assertEqual(values[ttl], 38)
        self.assertEqual(values[evidence], ['screenshot', 'walkthrough'])
        row = cli('config', 'explain', ttl, '--project', 'example/project')['config'][ttl]
        self.assertEqual(row['layers'], ['defaults', 'owner', 'project', 'overrides'])
        signed_row = cli('config', 'show', ttl, '--project', 'example/project')['config'][ttl]
        self.assertEqual(row['effective_sources'], [{'layer': 'overrides', 'kind': 'explicit'}])
        pinned = self.records.latest_pin('example/project')['payload']['owner']
        self.assertEqual((pinned['path'], pinned['commit'], pinned['bytes']),
                         (PREFERENCES_PATH, head, json.dumps(profile)))
        zone = cli('config', 'show', 'voice.zone', '--project', 'example/project')['config']['voice.zone']
        self.assertEqual((zone['value'], zone['layers']), ('Asia/Tokyo', ['owner']))
        for index, (role, note) in enumerate(notes.items(), 1):
            orders = cli('orders', role, '--project', 'example/project')
            session = str(UUID(int=index, version=4))
            meta = {'binding': {'session_id': session, 'repo': 'example/project',
                                'workspace_id': str(UUID(int=10, version=4))},
                    'brief': 'Read the sample.', 'execution_mode': 'read-only', 'authority_ref': 'fixture-task'}
            if role != 'worker':
                meta['profile_role'] = role
            task = self.root / 'task.json'
            task.write_text(json.dumps({'task_id': role, 'repository': 'example/project',
                                        'owner': session, 'metadata': meta}))
            bound = cli('register', task)['metadata']
            self.assertEqual(bound['config_pin'], pin['pin_id'])
            self.assertEqual(bound['orders_sha256'], orders['sha256'])
            self.assertEqual(bound['standing_orders'], orders['text'])
            settings = json.loads(orders['text'].split('<!-- rule:invariant.effective-settings -->')[1]
                                  .split('```json\n')[1].split('\n```')[0])
            self.assertEqual(settings[ttl], signed_row)
            self.assertEqual(settings[evidence]['value'], values[evidence])
            self.assertIn(note, orders['text'])
            for other in set(notes.values()) - {note}:
                self.assertNotIn(other, orders['text'])
            if role == 'worker':
                sent = cli('prepare-dispatch', role)['request']
                self.assertEqual(sent['text'], orders['text'] + '\n\n' + meta['brief'])
