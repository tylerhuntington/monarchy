"""Preview and project CI validation never create a royalty database."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]

class ConfigCLITests(unittest.TestCase):
    def run_cli(self,*args):
        return subprocess.run([sys.executable,'-m','monarchy',*args],cwd=ROOT,capture_output=True,text=True)

    def test_project_check_needs_no_state_and_hides_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'project.json'
            path.write_text('{"project.repository":"example/project"}')
            result=self.run_cli('config','check',str(path),'--layer','project')
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertTrue(json.loads(result.stdout)['valid'])
            path.write_text('{"voice.zone":"SENSITIVE_VALUE"}')
            result=self.run_cli('config','check',str(path),'--layer','project')
            self.assertNotEqual(result.returncode,0)
            self.assertNotIn('SENSITIVE_VALUE',result.stderr)
            self.assertEqual(list(Path(tmp).iterdir()),[path])

    def test_preview_shows_values_provenance_and_why_without_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            owner=Path(tmp)/'owner.json'
            owner.write_text('{"voice.zone":"UTC","_why":{"voice.zone":"Chosen zone"}}')
            result=self.run_cli('config','show','voice.zone','--owner',str(owner))
            self.assertEqual(result.returncode,0,result.stderr)
            row=json.loads(result.stdout)['config']['voice.zone']
            self.assertEqual(row['value'],'UTC')
            self.assertIn('owner',row['layers'])
            self.assertIn('Chosen zone',row['why'].values())

    def test_order_preview_and_unknown_commands_do_not_open_state(self):
        result=self.run_cli('orders','worker')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('<!-- rule:',json.loads(result.stdout)['text'])
        result=self.run_cli('status','task')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('--state',result.stderr)

    def test_native_defaults_example_and_schema_keys(self):
        from monarchy.config import KEYS, load, resolve
        schema = json.loads((ROOT / '.monarchy/preferences.schema.json').read_text())
        properties = schema['properties']['settings']['properties']
        owner_keys = {key for key, spec in KEYS.items() if 'owner' in spec['layers']}
        self.assertEqual(set(properties), owner_keys | {'_why', 'profiles.emissary', 'orders.notes.emissary'})
        empty = load('{"version":1,"settings":{}}', 'owner')
        self.assertEqual(resolve(owner=empty), resolve())
        preview = self.run_cli('config', 'show', 'voice.zone')
        self.assertEqual(json.loads(preview.stdout)['config']['voice.zone']['layers'], ['defaults'])
        example = ROOT / 'examples/preferences.json'
        key = 'policy.production.validity_minutes'
        explanation = self.run_cli('config', 'explain', key, '--owner', str(example))
        row = json.loads(explanation.stdout)['config'][key]
        self.assertEqual((row['value'], row['layers'][-1], row['why']['owner']),
                         (43, 'owner', 'explicit setting'))
        preview = self.run_cli('orders', 'worker', '--owner', str(example))
        self.assertIn('Include the unit beside each measurement.', json.loads(preview.stdout)['text'])

    def test_native_check_fails_closed_with_private_diagnostics(self):
        private = 'PRIVATE_FIXTURE'
        values = [{'version': version, 'settings': {}} for version in (True, 1.0, 2)]
        values += [{'settings': {}}, {'version': 1}, {'version': 1, private: True, 'settings': {}},
                   {'voice.zone': 'UTC'}]
        values += [{'version': 1, 'settings': settings} for settings in [
            {private: private}, {'orders.omit': ['invariant.owner-route']},
            {'royalty.paused': False}, {'project.repository': private},
            {'orders.notes.emissary': private, 'orders.notes.secretary': private},
            {'owner.slots': 1, 'owner.reserved_slots': 2}, {'voice.zone': private}]]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, private + '.json')
            for value in [*values, json.loads((ROOT / 'examples/preferences.json').read_text())]:
                with self.subTest(value=value):
                    path.write_text(json.dumps(value))
                    check = subprocess.run([sys.executable, str(ROOT / 'bin/monarchy.py'), 'check',
                                            '--preferences', str(path)], cwd=tmp, capture_output=True, text=True)
                    self.assertEqual(check.returncode == 0, value not in values)
                    self.assertNotIn(private, check.stdout + check.stderr)
