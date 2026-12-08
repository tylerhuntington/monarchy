"""Synthetic offline risk policy examples using the native profile and resolver."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from monarchy.config import ConfigError, Explanation, defaults_digest, load, policy_values, resolve
from monarchy.orders import render
from monarchy.preferences import digest
from monarchy.records import RoyaltyRecords
from monarchy.preferences import Preferences

ROOT = Path(__file__).resolve().parents[1]
TTL = 'policy.production.validity_minutes'
CAP = 'policy.spending.cap_usd_cents'
VISUAL = 'policy.visual.required_evidence'
CONTACT = 'policy.outside_contact.mode'
STAGE = 'policy.production.prerequisite_stage'
TARGET = 'policy.production.target'
REPO = 'example/greenhouse'


class RiskTests(unittest.TestCase):
    def test_no_profile_keeps_previous_digests(self):
        config = resolve()
        self.assertEqual(policy_values(config), {})
        self.assertEqual(defaults_digest(config), '67d8b5831245448d371984d8a1f75d71127a3da5a512b6c2772be86e78972c5a')
        self.assertEqual(digest(config), '68e826be4f265c05abad33beed341acf30b6fc27f56546c3a936257c9e099f92')
        self.assertEqual(render('worker', config)['sha256'],
                         '41013635657b6d31a0291f5f2a6698005a3bddbbcc458a719e01f3d88a2e5eca')

    def test_owner_presets_and_explicit_keys(self):
        for preset, ttl in [('standard', 90), ('cautious', 20), ('ship-fast', 180)]:
            config = resolve(owner={'policy.preset': preset, TARGET: 'orchard'})
            values = policy_values(config)
            self.assertEqual(values[TTL], ttl)
            self.assertEqual(values[TARGET], 'orchard')
            self.assertIn(preset, config[TTL]['why']['owner'])
            self.assertNotIn('policy.preset', values)
            values[VISUAL].append('fixture')
            self.assertNotIn('fixture', config[VISUAL]['value'])

    def test_untrusted_layers_only_tighten(self):
        owner = {'policy.preset': 'cautious', TTL: 34, CAP: 375, TARGET: 'sample'}
        project = {'policy.preset': 'ship-fast', CAP: 150, VISUAL: [], TARGET: 'different'}
        session = {TTL: 11, CAP: 900, STAGE: 'build', CONTACT: 'owner-approved'}
        values = policy_values(resolve(owner=owner, project=project, overrides=session))
        self.assertEqual((values[TTL], values[CAP], values[CONTACT]), (11, 150, 'blocked'))
        self.assertEqual(values[VISUAL], ['screenshot', 'walkthrough'])
        self.assertEqual((values[STAGE], values[TARGET]), ('staging', 'sample'))

    def test_exception_requires_owner_source_and_exact_change(self):
        change = {'layer': 'overrides', 'repository': REPO, 'key': TTL, 'from': 25, 'to': 37}
        owner = {TTL: 41, 'policy.relaxations': [change]}
        project = {'project.repository': REPO, TTL: 25}
        config = resolve(owner=owner, project=project, overrides={TTL: 37})
        self.assertEqual(config[TTL]['value'], 37)
        self.assertIn('owner exception', config[TTL]['why']['overrides'])
        for field, wrong in [('layer', 'project'), ('repository', 'example/elsewhere'),
                             ('key', CAP), ('from', 24), ('to', 38)]:
            other = {**owner, 'policy.relaxations': [{**change, field: wrong}]}
            self.assertEqual(resolve(owner=other, project=project, overrides={TTL: 37})[TTL]['value'], 25)
        for layer in ('project', 'overrides'):
            with self.assertRaises(ConfigError):
                resolve(**{layer: {'policy.relaxations': [change]}})
        with self.assertRaises(ConfigError):
            resolve(owner={**owner, 'policy.locks': [TTL]})
        locked = resolve(owner={TTL: 41, 'policy.locks': [TTL]}, overrides={TTL: 99})
        self.assertEqual(locked[TTL]['value'], 41)

    def test_explain_intersection_and_authorized_replacement(self):
        routes = 'policy.routing.allowed_routes'
        project = {'project.repository': REPO, routes: ['b', 'c']}
        change = {'layer': 'overrides', 'repository': REPO, 'key': routes, 'from': ['b'], 'to': ['c', 'd']}
        owner = {routes: ['a', 'b'], 'policy.relaxations': [change]}
        for settings, value, layers in [(None, ['b'], ['owner', 'project']),
                                       ([], [], ['overrides']),
                                       (['c', 'd'], ['c', 'd'], ['overrides'])]:
            trace = Explanation(routes)
            config = resolve(owner=owner, project=project, overrides={routes: settings}, explanation=trace)
            row = trace.row(config[routes])
            self.assertEqual(row['value'], value)
            self.assertEqual(row['effective_sources'], [{'layer': layer, 'kind': 'explicit'} for layer in layers])

    def test_all_layers_validate_even_ineffective_values(self):
        for key, value in [(TTL, True), (CAP, -1), (TARGET, 'bad/target'),
                           (VISUAL, ['invented']), (STAGE, 'maybe'),
                           ('policy.production.allow_admin_bypass', 1),
                           ('policy.production.approver_role', 'worker')]:
            for layer in ('owner', 'project', 'overrides'):
                with self.subTest(key=key, layer=layer), self.assertRaises(ConfigError):
                    resolve(**{layer: {key: value}})
            with self.assertRaises(ConfigError):
                resolve(owner={'policy.relaxations': [
                    {'layer': 'project', 'repository': REPO, 'key': key, 'from': value, 'to': value}]})
        with self.assertRaises(ConfigError):
            load('{"version":1,"settings":{"policy.preset":"unknown"}}', 'owner', native=True)

    def test_private_selectors_intersect_and_obligations_accumulate(self):
        selectors = ['policy.routing.allowed_routes', 'policy.placement.allowed_locations',
                     'policy.identity.allowed_principals', 'policy.production.approver_seats']
        owner = {k: ['sample-a', 'sample-b'] for k in selectors}
        project = {k: ['sample-b', 'sample-c'] for k in selectors}
        overrides = {k: None for k in selectors}
        project['policy.delegation.autonomy'] = 'observe-only'
        overrides['policy.delegation.autonomy'] = 'within-grant'
        owner['policy.output.required_items'] = ['tested-revision']
        project['policy.output.required_items'] = ['summary']
        project['policy.operations.decision_cadence'] = 'per-action'
        overrides['policy.operations.decision_cadence'] = 'per-batch'
        config = policy_values(resolve(owner=owner, project=project, overrides=overrides))
        self.assertTrue(all(config[k] == ['sample-b'] for k in selectors))
        self.assertEqual(config['policy.delegation.autonomy'], 'observe-only')
        self.assertEqual(config['policy.operations.decision_cadence'], 'per-action')
        self.assertEqual(config['policy.output.required_items'], ['tested-revision', 'summary'])
        for k in selectors:
            self.assertEqual(resolve(owner=owner, overrides={k: []})[k]['value'], [])
            with self.assertRaises(ConfigError):
                resolve(project={k: ['bad/identifier']})

    def test_optional_evidence_vocabulary_and_schema(self):
        schema = json.loads((ROOT / '.monarchy/preferences.schema.json').read_text())
        properties = schema['properties']['settings']['properties']
        evidence = {VISUAL: ['annotated-before-after', 'essentials-view', 'headed-desktop'],
                    'policy.merge.required_evidence': ['owner-sheet-signoff-if-applicable']}
        for key, tokens in evidence.items():
            default = resolve(owner={'policy.preset': 'standard'})[key]['value']
            self.assertFalse(set(tokens) & set(default))
            self.assertTrue(set(tokens) <= set(properties[key]['items']['enum']))
            for token in tokens:
                native = load(json.dumps({'version': 1, 'settings': {key: [token]}}), 'owner', native=True)
                self.assertEqual(resolve(owner=native, overrides={key: []})[key]['value'], [token])

    def test_publication_and_heavy_placement_are_scoped_allowlists(self):
        stages = 'policy.publication.allowed_draft_stages'
        locations = 'policy.placement.allowed_heavy_locations'
        owner = {stages: ['working-fix', 'review-complete'], locations: ['fixture-a', 'fixture-b']}
        project = {stages: ['checks-complete', 'working-fix'], locations: ['fixture-b', 'fixture-c']}
        values = policy_values(resolve(owner=owner, project=project, overrides={locations: None}))
        self.assertEqual(values[stages], ['working-fix'])
        self.assertEqual(values[locations], ['fixture-b'])
        self.assertIsNone(values['policy.placement.allowed_locations'])
        for key, invalid in [(stages, ['other-stage']), (locations, ['invalid/identifier'])]:
            with self.assertRaises(ConfigError):
                resolve(owner=owner, overrides={key: invalid})
            self.assertEqual(resolve(owner=owner, project={key: []})[key]['value'], [])

    def test_history_keeps_restrictions_across_scopes_and_presets(self):
        with tempfile.TemporaryDirectory() as temp, RoyaltyRecords(Path(temp) / 'sample.db') as records:
            prefs = Preferences(records)
            prefs.override('policy.preset', 'cautious', owner_message='fixture-wide')
            prefs.override(CONTACT, 'owner-approved', project=REPO, owner_message='fixture-contact')
            prefs.override(TTL, 7, project=REPO, owner_message='fixture-limit')
            prefs.override('policy.preset', 'ship-fast', project=REPO, owner_message='fixture-project')
            current = policy_values(resolve(overrides=records.config_overrides(REPO)))
            self.assertEqual((current[TTL], current[CONTACT]), (7, 'blocked'))
            self.assertEqual(records.config_overrides('example/another')[TTL], 20)

    def test_native_check_and_explain_through_preview_files(self):
        with tempfile.TemporaryDirectory() as temp:
            owner, project, session = (Path(temp) / name for name in ('owner', 'project', 'session'))
            owner.write_text(json.dumps({'version': 1, 'settings': {'policy.preset': 'standard', TTL: 47}}))
            project.write_text(json.dumps({TTL: 39}))
            session.write_text(json.dumps({TTL: 53}))
            command = [sys.executable, str(ROOT / 'bin/monarchy.py'), 'check', '--preferences', str(owner)]
            self.assertTrue(json.loads(subprocess.check_output(command))['valid'])
            cmd = [sys.executable, '-m', 'monarchy', 'config', 'explain', TTL,
                   '--owner', str(owner), '--project', str(project), '--overrides', str(session)]
            result = json.loads(subprocess.check_output(cmd, cwd=ROOT))
            self.assertEqual(list(result['config']), [TTL])
            row = result['config'][TTL]
            self.assertEqual(row['value'], 39)
            self.assertEqual(row['layers'], ['defaults', 'owner', 'project', 'overrides'])
            self.assertIn('restriction retained', row['why']['overrides'])
            self.assertEqual(row['effective_sources'], [{'layer': 'project', 'kind': 'explicit'}])
            owner.write_text(json.dumps({'version': 1, 'settings': {TTL: 0}}))
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
