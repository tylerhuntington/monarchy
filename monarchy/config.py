"""Strict preference data, not authority grants or external side effects.

Defaults recommend behavior. The royalty confirm profiles/timezone and
record authority. A validated file is not permission to dispatch or delegate.
"""
import copy
import hashlib
import json
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import risk


PREFERENCES_PATH = '.monarchy/preferences.json'
MAX_BYTES = 65536
MAX_NODES = 4096
MAX_DEPTH = 8
LAYERS = ('project', 'owner', 'overrides')
NEVER_DELEGABLE = (
    'production-approval-or-rollout', 'terraform-apply', 'iam', 'secrets',
    'spending', 'contacting-or-naming-people', 'legal',
)
INVARIANTS = {
    'never-delegable': NEVER_DELEGABLE,
    'trusted-owner-route': True,
    'one-writer': True,
    'no-model-substitution': True,
    'no-metered-fallback': True,
    'agent-prefix': '00-',
    'secretary-header': '[secretary]',
    'unknown-prompt-holds': True,
    'verb-classification': {
        'restrictive': ('bearings', 'decisions', 'away', 'pause', 'stop'),
        'confirmation-required': ('resume', 'model', 'handoff'),
    },
}


class ConfigError(ValueError):
    """Safe error: only schema-owned setting names may appear in diagnostics."""


def _spec(default, kind, *, home='owner', merge='replace', layers=None, **bounds):
    return dict(default=default, kind=kind, home=home, merge=merge,
                layers=layers if layers is not None else (home,), **bounds)


def _limit(default, minimum, maximum, *, layers=('owner',), home='owner'):
    return _spec(default, 'integer', minimum=minimum, maximum=maximum,
                 home=home, layers=layers, merge='min')


def _minutes(default):
    return _spec(default, 'integer', minimum=1, maximum=1440)


def _project(default, kind='strings', **bounds):
    return _spec(default, kind, home='project', **bounds)


# Each replace key has exactly one writable home. Project-scoped safety limits
# may have several restrictive contributors without an override precedence order.
# Private owner facts have no populated public default.
KEYS = {
    'voice.max_lines': _limit(5, 1, 20),
    'voice.zone': _spec(None, 'zone', nullable=True),
    'voice.forbidden_characters': _spec(['\u2014'], 'characters', merge='union',
                                      layers=('owner', 'overrides')),
    'forwards.max_lines': _limit(3, 1, 20),
    'forwards.max_chars': _limit(900, 1, 10000),
    'reports.max_lines': _limit(5, 1, 20),
    'reports.max_chars': _limit(1200, 1, 10000),
    'failures.identical_limit': _limit(2, 1, 10),
    'failures.no_progress_limit': _limit(2, 1, 10),
    'prompts.abandoned_minutes': _minutes(60),
    'profiles.queen': _spec({'agent': 'claude', 'model': 'opus-5-5-1m',
                             'effort': 'xhigh', 'fast_mode': False}, 'profile'),
    'profiles.secretary': _spec({'agent': 'claude', 'model': 'opus-5-5-1m',
                                 'effort': 'xhigh', 'fast_mode': False}, 'profile'),
    'profiles.worker': _spec({'agent': 'codex', 'model': 'gpt-6-astra',
                              'effort': 'ultra', 'fast_mode': True}, 'profile'),
    'orders.omit': _spec([], 'strings'),
    'orders.notes.queen': _spec('', 'text', maximum=2000, multiline=True),
    'orders.notes.secretary': _spec('', 'text', maximum=2000, multiline=True),
    'orders.notes.worker': _spec('', 'text', maximum=2000, multiline=True),
    'cadence.sweep_minutes': _minutes(30),
    'cadence.report_overdue_minutes': _minutes(20),
    'cadence.status_minutes': _minutes(30),
    'cadence.stale_minutes': _minutes(60),
    'cadence.reminder_minutes': _minutes(120),
    'cadence.reminder_start': _spec('08:00', 'clock'),
    'cadence.reminder_end': _spec('20:00', 'clock'),
    'cadence.digest_time': _spec('06:57', 'clock'),
    'backlog.builder_cap': _limit(8, 1, 8, home='project',
                                  layers=('project', 'owner', 'overrides')),
    'backlog.idle_minutes': _project(20, 'integer', minimum=1, maximum=1440),
    'backlog.review_hours': _project(48, 'integer', minimum=1, maximum=168),
    'backlog.selection_order': _project([
        'open-prs', 'wanted-parked-prs', 'priority-epics', 'user-reported-bugs',
        'other-bugs', 'remaining-priority-smallest-first'], 'selection'),
    'priority.check_minutes': _project(15, 'integer', minimum=1, maximum=1440),
    'priority.incident_minutes': _project(30, 'integer', minimum=1, maximum=1440),
    'priority.proof_minutes': _project(60, 'integer', minimum=1, maximum=1440),
    'rotation.time': _spec('04:00', 'clock'),
    'rotation.name': _spec('Queen · YYYY-MM-DD', 'text', maximum=128),
    'rotation.retired_name': _spec('retired (old Queen <date>)', 'text', maximum=128),
    'archive.hold_hours': _spec(24, 'integer', minimum=24, maximum=8760),
    'archive.protected_workspaces': _spec([], 'strings', merge='union',
                                        layers=('owner', 'overrides')),
    'owner.slots': _spec(None, 'integer', nullable=True, minimum=1, maximum=64),
    'owner.reserved_slots': _spec(None, 'integer', nullable=True, minimum=0, maximum=64),
    'owner.account_facts': _spec([], 'strings'),
    'owner.local_bridge_policy': _spec('read-only', 'choice', choices=('disabled', 'read-only')),
    'project.repository': _project(None, 'repository', nullable=True),
    'project.required_checks': _project([], merge='union'),
    'project.merge_labels': _project([]),
    'project.priority_surfaces': _project([]),
    'project.priority_feed': _project('', 'text', maximum=2048),
    'project.priority_milestones': _project([]),
    'project.evidence_capture_command': _project('', 'text', maximum=2048),
    'project.ledger_location': _project('', 'text', maximum=2048),
    'project.production_approval_template': _project('', 'text', maximum=2048),
    'publish.brand_terms': _project([], merge='union'),
    'delegation.never': _project(list(NEVER_DELEGABLE), merge='union'),
    'delegation.categories': _project([], merge='union'),
    'royalty.paused': _spec(False, 'restriction', home='overrides'),
    'royalty.stopped': _spec(False, 'restriction', home='overrides'),
    'royalty.away': _spec(False, 'restriction', home='overrides'),
}

KEYS.update(risk.SETTINGS)
KEYS.update(risk.INPUTS)


# Optional project settings have no effect on previously pinned defaults.
OPTIONAL = {
    'ranking.home': _project(None, 'text', maximum=1024, nullable=True),
    'ranking.queue_hold.mode': _project('classify', 'choice', choices=('classify','gate','hold')),
}
KEYS.update(OPTIONAL)


def canonical_key(key):
    """Normalize public aliases to the stable keys used by existing pins."""
    return {'court.paused': 'royalty.paused', 'court.stopped': 'royalty.stopped',
            'court.away': 'royalty.away', 'profiles.emissary': 'profiles.secretary',
            'orders.notes.emissary': 'orders.notes.secretary'}.get(key, key)


def _fail(key=None, reason='invalid configuration'):
    # An arbitrary input key is just as private as an arbitrary input value.
    label = key if type(key) is str and key in KEYS else 'configuration'
    raise ConfigError(label + ': ' + reason) from None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail(reason='duplicate JSON member')
        result[key] = value
    return result


def _integer_token(raw):
    if len(raw.lstrip('-')) > 19:
        _fail(reason='integer exceeds supported bounds')
    return int(raw)


def _constant(_):
    _fail(reason='nonfinite JSON value')


def _bounded_tree(value):
    nodes = 0

    def visit(item, depth):
        nonlocal nodes
        nodes += 1
        if nodes > MAX_NODES or depth > MAX_DEPTH:
            _fail(reason='document exceeds structural bounds')
        kind = type(item)
        if item is None or kind is bool:
            return
        if kind is int:
            if not -(2**63) <= item < 2**63:
                _fail(reason='integer exceeds supported bounds')
            return
        if kind is float:
            if not math.isfinite(item):
                _fail(reason='nonfinite JSON value')
            return
        if kind is str:
            try:
                encoded = item.encode('utf-8')
            except UnicodeError:
                _fail(reason='invalid text encoding')
            if len(encoded) > MAX_BYTES:
                _fail(reason='text exceeds supported bounds')
            return
        if kind is list:
            for child in item:
                visit(child, depth + 1)
            return
        if kind is dict:
            for key, child in item.items():
                if type(key) is not str:
                    _fail(reason='setting names must be text')
                visit(key, depth + 1)
                visit(child, depth + 1)
            return
        _fail(reason='document contains a non-JSON value')

    visit(value, 0)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, UnicodeError, RecursionError):
        _fail(reason='invalid JSON document')
    if len(encoded) > MAX_BYTES:
        _fail(reason='document exceeds 64 KiB')


def _text(value, maximum, *, multiline=False, nonempty=False):
    return (type(value) is str and len(value) <= maximum and
            (not nonempty or bool(value.strip())) and
            all(ord(c) >= 32 and ord(c) != 127 or multiline and c in '\n\t' for c in value))


def _validate_value(key, value):
    spec = KEYS[key]
    if value is None and spec.get('nullable'):
        return None
    kind = spec['kind']
    valid = False
    if kind == 'integer':
        valid = type(value) is int and spec['minimum'] <= value <= spec['maximum']
    elif kind == 'run-limit':
        valid = (type(value) is dict and set(value) == {'ceiling_usd_cents', 'approver', 'seat'}
                 and type(value['ceiling_usd_cents']) is int
                 and 0 <= value['ceiling_usd_cents'] <= spec['maximum']
                 and all(type(value[k]) is str and re.fullmatch(r'[a-z][a-z0-9-]{0,63}', value[k])
                         for k in ('approver', 'seat')))
    elif kind == 'boolean':
        valid = type(value) is bool and value in spec['choices']
    elif kind == 'identifier':
        valid = type(value) is str and re.fullmatch(r'[a-z][a-z0-9-]{0,63}', value) is not None
    elif kind == 'identifiers':
        valid = (type(value) is list and len(value) <= 32
                 and all(type(v) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', v) for v in value)
                 and len(set(value)) == len(value))
    elif kind == 'enum-list':
        valid = (type(value) is list and len(value) <= len(spec['choices'])
                 and all(type(v) is str and v in spec['choices'] for v in value)
                 and len(set(value)) == len(value))
    elif kind == 'relaxations':
        if type(value) is not list or len(value) > 32:
            _fail(key, 'expected bounded owner exceptions')
        for change in value:
            if (type(change) is not dict or set(change) != {'key', 'layer', 'repository', 'from', 'to'}
                    or type(change['key']) is not str or change['key'] not in risk.SETTINGS
                    or change['layer'] not in ('project', 'overrides')):
                _fail(key, 'invalid scoped change')
            _validate_value('project.repository', change['repository'])
            if not change['repository']:
                _fail(key, 'repository is required')
            for field in ('from', 'to'):
                _validate_value(change['key'], change[field])
        valid = True
    elif kind == 'restriction':
        valid = value is True  # Releasing a restriction belongs to the approved verb path.
    elif kind == 'text':
        valid = _text(value, spec['maximum'], multiline=spec.get('multiline', False))
    elif kind == 'choice':
        valid = type(value) is str and value in spec['choices']
    elif kind == 'clock':
        valid = type(value) is str and re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value) is not None
    elif kind == 'repository':
        valid = (type(value) is str and len(value) <= 201 and
                 re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,99}/[A-Za-z0-9_.-]{1,100}', value) is not None
                 and value.split('/')[1] not in ('.', '..'))
    elif kind == 'zone':
        if _text(value, 128, nonempty=True):
            try:
                ZoneInfo(value)
                valid = True
            except (ZoneInfoNotFoundError, ValueError):
                pass
    elif kind in ('strings', 'characters', 'selection'):
        maximum = 1 if kind == 'characters' else 256
        valid = (type(value) is list and len(value) <= 64 and
                 all(_text(item, maximum, nonempty=True) for item in value))
        if valid and kind == 'selection':
            valid = len(value) == len(set(value)) and set(value) == set(spec['default'])
        if valid:
            return list(dict.fromkeys(value))
    elif kind == 'profile':
        valid = (type(value) is dict and set(value) == {'agent', 'model', 'effort', 'fast_mode'}
                 and type(value['fast_mode']) is bool
                 and all(_text(value[field], 128, nonempty=True) and not value[field].startswith('-')
                         for field in ('agent', 'model', 'effort')))
    if not valid:
        _fail(key, 'invalid value or bounds')
    return copy.deepcopy(value)


def _validate(value, layer):
    if type(layer) is not str or layer not in LAYERS:
        _fail(reason='unsupported layer')
    if type(value) is not dict:
        _fail(reason='expected an object of dotted settings')
    _bounded_tree(value)
    result = {}
    for key, item in value.items():
        if key == '_why':
            continue
        key = canonical_key(key)
        if key in result:
            _fail(reason='duplicate setting alias')
        if key not in KEYS:
            _fail(reason='unknown setting')
        if layer not in KEYS[key]['layers']:
            _fail(key, 'setting is not allowed in this layer')
        result[key] = _validate_value(key, item)
        if key == 'orders.omit' and result[key]:
            if any(rule.startswith('invariant.') for rule in result[key]):
                _fail(key, 'invariant rules cannot be omitted')
            # Imported only for explicit omissions. Orders has no config import,
            # and missing/corrupt definitions hold instead of accepting a typo.
            try:
                from .orders import INVARIANT_RULE_IDS, rule_ids
                available = rule_ids()
            except (ImportError, ValueError):
                _fail(key, 'standing order definitions are unavailable')
            if any(rule in INVARIANT_RULE_IDS or rule not in available for rule in result[key]):
                _fail(key, 'unknown or invariant omission')
    why = value.get('_why', {})
    if type(why) is not dict:
        _fail(reason='_why must map configured settings to explanations')
    normalized_why = {}
    for key, item in why.items():
        key = canonical_key(key)
        if key in normalized_why:
            _fail(reason='duplicate _why setting alias')
        normalized_why[key] = item
        if key not in result or not _text(item, 2000, multiline=True, nonempty=True):
            _fail(key, 'invalid _why explanation')
    if '_why' in value:
        result['_why'] = copy.deepcopy(normalized_why)
    if layer == 'owner':
        locks = result.get(risk.LOCKS, [])
        if any(change['key'] in locks for change in result.get(risk.RELAXATIONS, [])):
            _fail(risk.RELAXATIONS, 'locked setting cannot have an exception')
        start = result.get('cadence.reminder_start', KEYS['cadence.reminder_start']['default'])
        end = result.get('cadence.reminder_end', KEYS['cadence.reminder_end']['default'])
        if start >= end:
            _fail('cadence.reminder_end', 'reminder window must end after it starts')
    return result


def _check_slots(slots, reserved):
    if slots is not None and reserved is not None and reserved > slots:
        _fail('owner.reserved_slots', 'reserved slots exceed total slots')


def load(raw, layer, *, native=False):
    """Parse one UTF-8 JSON document; filenames and file I/O belong to callers."""
    if type(raw) not in (bytes, str):
        _fail(reason='expected UTF-8 JSON text')
    try:
        encoded = raw if type(raw) is bytes else raw.encode('utf-8')
        if len(encoded) > MAX_BYTES:
            _fail(reason='document exceeds 64 KiB')
        text = encoded.decode('utf-8')
        data = json.loads(text, object_pairs_hook=_unique_object,
                          parse_constant=_constant, parse_int=_integer_token)
        envelope = layer == 'owner' and isinstance(data, dict) and ('version' in data or 'settings' in data)
        if native or envelope:
            if (layer != 'owner' or type(data) is not dict or set(data) != {'version', 'settings'}
                    or type(data['version']) is not int or data['version'] != 1):
                _fail(reason='expected version 1 and settings')
            data = data['settings']
            values = _validate(data, layer)
            _check_slots(values.get('owner.slots'), values.get('owner.reserved_slots'))
            return values
        return _validate(data, layer)
    except ConfigError:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        _fail(reason='invalid JSON document')


def load_file(path, layer, *, native=False):
    """Bound local preview/check reads and keep filenames out of diagnostics."""
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    return load(raw, layer, native=native or (layer == 'owner' and path.match(PREFERENCES_PATH)))


class Explanation:
    """Trace one requested key alongside resolution, outside signed configuration."""
    def __init__(self, key):
        self.key = key
        self.override_inputs = []
        self.sources = [{'layer': 'defaults', 'kind': 'default'}]
        self.override_reason = None

    def merge(self, layer, current, proposed, effective, *, replace=False, preset=None):
        source = ({'layer': layer, 'kind': 'preset', 'preset': preset} if preset else
                  {'layer': layer, 'kind': 'explicit'})
        if replace:
            self.sources = [source]
        elif effective != current:
            rule = KEYS[self.key]['merge']
            # Union keeps the original suppliers of existing members. A narrower
            # allowlist can stand alone when it supplied the entire intersection.
            joint = ((rule == 'union' and bool(current)) or
                     (rule == 'intersection' and set(effective) != set(proposed)))
            if joint:
                if source not in self.sources:
                    self.sources.append(source)
            else:
                self.sources = [source]

    def risk_layer(self, layer, current, proposed, effective, replace, preset, suffix):
        if layer != 'overrides' or not self.override_inputs:
            self.merge(layer, current, proposed, effective, replace=replace, preset=preset)
            return
        # Authorization applies once to the folded proposal. Replay its original
        # inputs only to attribute that result, including mixed set contributions.
        kinds = []
        for value, preset in self.override_inputs:
            origin = 'preset ' + preset if preset else 'explicit setting'
            if origin not in kinds:
                kinds.append(origin)
            merged = value if replace else risk.restrict(self.key, current, value)
            self.merge(layer, current, value, merged, replace=replace, preset=preset)
            current, replace = merged, False
        summary = kinds[0] if len(kinds) == 1 else 'Recorded proposals included ' + ' and '.join(kinds)
        self.override_reason = summary + suffix

    def row(self, entry):
        sources = self.sources
        if len(entry['layers']) == 1:
            layer = entry['layers'][0]
            sources = [{'layer': layer, 'kind': 'default' if layer == 'defaults' else 'explicit'}]
        result = dict(entry, effective_sources=sources)
        if self.override_reason:
            result['why'] = dict(entry['why'], overrides=self.override_reason)
        return result


def _resolve_risk(checked, explanation):
    if not any(key in risk.SETTINGS or key in risk.INPUTS for layer in checked.values() for key in layer):
        return {}
    repository = checked['project'].get('project.repository')
    allowed = checked['owner'].get(risk.RELAXATIONS, [])
    keys = list(risk.PRESET_KEYS)
    if (any(risk.RUN_LIMIT in source for source in checked.values())
            or risk.RUN_LIMIT in checked['owner'].get(risk.LOCKS, [])
            or any(change['key'] == risk.RUN_LIMIT for change in allowed)):
        keys.append(risk.RUN_LIMIT)
    result = {k: {'value': _validate_value(k, risk.SETTINGS[k]['default']), 'layers': ['defaults'], 'why': {}}
              for k in keys}
    for layer in risk.LAYERS:
        source = checked[layer]
        for key, proposed in risk.expanded(source).items():
            proposed = _validate_value(key, proposed)
            entry = result[key]
            current = entry['value']
            change = {'key': key, 'layer': layer, 'repository': repository, 'from': current, 'to': proposed}
            authorized = change in allowed
            if layer == 'owner' or authorized:
                effective = proposed
            else:
                effective = risk.restrict(key, current, proposed)
            entry['value'] = _validate_value(key, effective)
            entry['layers'].append(layer)
            origin = 'explicit setting' if key in source else 'preset ' + source[risk.PRESET]
            suffix = ''
            if authorized:
                suffix = ' (owner exception)'
            elif effective != proposed:
                suffix = ' (restriction retained)'
            origin += suffix
            reason = source.get('_why', {}).get(key if key in source else risk.PRESET)
            entry['why'][layer] = origin + ('. ' + reason if reason else '')
            if explanation is not None and key == explanation.key:
                preset = None if key in source else source[risk.PRESET]
                explanation.risk_layer(layer, current, proposed, effective, layer == 'owner' or authorized,
                                       preset, suffix)
        for key in risk.INPUTS:
            if key in source:
                result[key] = {'value': copy.deepcopy(source[key]), 'layers': [layer],
                               'why': {layer: source['_why'][key]} if key in source.get('_why', {}) else {}}
    return result


def policy_values(config):
    """Copy the effective values from resolve() or a current pin. Empty means unconfigured."""
    if not any(key in config for key in risk.SETTINGS):
        return {}
    if not set(risk.PRESET_KEYS) <= config.keys():
        raise ConfigError('incomplete resolved policy')
    return {key: _validate_value(key, config[key]['value']) for key in risk.SETTINGS if key in config}


def resolve(project=None, owner=None, overrides=None, *, explanation=None):
    """Resolve one project's preferences without competing replace homes.

    layers lists the effective home for replace, or every evaluated layer for min
    and union. why preserves each supplied explanation with its layer identity.
    Nothing in this result authenticates the caller or activates a grant.
    """
    inputs = {'project': project, 'owner': owner, 'overrides': overrides}
    checked = {layer: _validate({} if value is None else value, layer)
               for layer, value in inputs.items()}
    result = _resolve_risk(checked, explanation)
    for key, spec in KEYS.items():
        if key in risk.SETTINGS or key in risk.INPUTS:
            continue
        if key in OPTIONAL and key not in checked['project']:
            continue
        entry = {'value': copy.deepcopy(spec['default']), 'layers': ['defaults'], 'why': {}}
        for layer in LAYERS:
            source = checked[layer]
            if key not in source:
                continue
            value = source[key]
            current = entry['value']
            if spec['merge'] == 'replace':
                entry['value'] = copy.deepcopy(value)
                entry['layers'] = [layer]
            elif spec['merge'] == 'min':
                entry['value'] = min(entry['value'], value)
                entry['layers'].append(layer)
            elif spec['merge'] == 'union':
                entry['value'] = list(dict.fromkeys(entry['value'] + value))
                entry['layers'].append(layer)
            else:
                _fail(key, 'unsupported schema merge rule')
            if explanation is not None and key == explanation.key and spec['merge'] != 'replace':
                explanation.merge(layer, current, value, entry['value'])
            if key in source.get('_why', {}):
                entry['why'][layer] = source['_why'][key]
        result[key] = entry
    _check_slots(result['owner.slots']['value'], result['owner.reserved_slots']['value'])
    return result


def defaults_digest(config=None):
    """Pin both default values and validation policy, including invariant floors."""
    material = {'keys': {k: v for k, v in KEYS.items() if k not in risk.SETTINGS and k not in risk.INPUTS},
                'invariants': INVARIANTS}
    if config is not None and any(key in config for key in risk.SETTINGS):
        keys = KEYS
        if risk.RUN_LIMIT not in config:
            keys = {k: v for k, v in KEYS.items() if k != risk.RUN_LIMIT}
            keys[risk.LOCKS] = dict(keys[risk.LOCKS], choices=risk.PRESET_KEYS)
        material.update(keys=keys, presets=risk.PRESETS)
    material['keys'] = {k: v for k, v in material['keys'].items()
                        if k not in OPTIONAL or k in (config or {})}
    data = json.dumps(material, sort_keys=True,
                      separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def widening(before, after, layer='project'):
    """Known setting names whose change needs an owner review before pinning.

    Removing a restriction or increasing a cap widens policy. A changed replace
    fact is conservatively reviewed, even if the caller believes it harmless.
    This comparison produces no answer or grant and does not read current pins.
    """
    previous, candidate = _validate(before, layer), _validate(after, layer)
    changes = []
    old_policy, new_policy = risk.expanded(previous), risk.expanded(candidate)
    if risk.RUN_LIMIT not in old_policy and new_policy.get(risk.RUN_LIMIT) is not None:
        changes.append(risk.RUN_LIMIT)
    for key, old in old_policy.items():
        # A removed contributor may have constrained a more permissive owner profile.
        if key not in new_policy or risk.restrict(key, old, new_policy[key]) != new_policy[key]:
            changes.append(key)
    for key, spec in KEYS.items():
        if key in risk.SETTINGS:
            continue
        if layer not in spec['layers']:
            continue
        old = previous.get(key, spec['default'])
        new = candidate.get(key, spec['default'])
        if old == new:
            continue
        if spec['merge'] == 'min':
            changed = min(spec['default'], new) > min(spec['default'], old)
        elif spec['merge'] == 'union':
            floor = set(spec['default'])
            changed = not (floor | set(old)) <= (floor | set(new))
        elif spec['kind'] == 'restriction':
            changed = old is True and new is False
        else:
            changed = True
        if changed:
            changes.append(key)
    return sorted(changes)
