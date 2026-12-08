"""Optional draft risk preferences. All I/O and trust selection belong to native config custody."""

LAYERS = ('owner', 'project', 'overrides')
PRESET = 'policy.preset'
RELAXATIONS = 'policy.relaxations'
LOCKS = 'policy.locks'
RUN_LIMIT = 'policy.spending.synthetic_run'


def _setting(default, kind, merge, **bounds):
    return dict(default=default, kind=kind, merge=merge, home='project', layers=LAYERS, **bounds)


def _rank(*choices, default=None):
    return _setting(default or choices[0], 'choice', 'rank', choices=choices)


def _flag(default, strict):
    return _setting(default, 'boolean', 'rank', choices=(not strict, strict))


def _evidence(default, *choices):
    return _setting(default, 'enum-list', 'union', choices=choices)


SETTINGS = {
    'policy.production.approver_role': _rank('owner', 'owner-and-reviewer'),
    'policy.production.approver_seats': _setting(None, 'identifiers', 'intersection', nullable=True),
    'policy.production.release_bound_picker': _flag(True, True),
    'policy.production.validity_minutes': _setting(90, 'integer', 'min', minimum=1, maximum=1440),
    'policy.production.prerequisite_stage': _rank('build', 'test', 'staging', default='test'),
    'policy.production.target': _setting('production', 'identifier', 'exact'),
    'policy.production.allow_self_approval': _flag(False, False),
    'policy.production.allow_admin_bypass': _flag(False, False),
    'policy.production.audit_all_attempts': _flag(True, True),
    'policy.merge.approval': _rank('owner', 'owner-and-reviewer'),
    'policy.merge.required_evidence': _evidence(['tests'], 'tests', 'review', 'ci', 'recording',
                                            'owner-sheet-signoff-if-applicable'),
    'policy.outside_contact.mode': _rank('owner-approved', 'blocked'),
    'policy.spending.cap_usd_cents': _setting(0, 'integer', 'min', minimum=0, maximum=1000000),
    'policy.visual.required_evidence': _evidence(['screenshot'], 'screenshot', 'walkthrough',
                                             'annotated-before-after', 'essentials-view', 'headed-desktop'),
    'policy.operations.decision_cadence': _rank('per-batch', 'per-checkpoint', 'per-action', default='per-checkpoint'),
    'policy.routing.allowed_routes': _setting(None, 'identifiers', 'intersection', nullable=True),
    'policy.output.required_items': _evidence([], 'source-link', 'evidence-link', 'tested-revision',
                                              'check-result', 'decision-reference', 'summary'),
    'policy.placement.allowed_locations': _setting(None, 'identifiers', 'intersection', nullable=True),
    'policy.placement.allowed_heavy_locations': _setting(None, 'identifiers', 'intersection', nullable=True),
    'policy.publication.allowed_draft_stages': _setting(
        None, 'enum-list', 'intersection', nullable=True, choices=('working-fix', 'checks-complete', 'review-complete')),
    'policy.identity.allowed_principals': _setting(None, 'identifiers', 'intersection', nullable=True),
    'policy.delegation.autonomy': _rank('within-grant', 'prepare-only', 'observe-only', default='prepare-only'),
}

# Presets and pins that predate this opt-in key retain their original material.
PRESET_KEYS = tuple(SETTINGS)
SETTINGS[RUN_LIMIT] = _setting(None, 'run-limit', 'run-limit', nullable=True, maximum=1000000)

PRESETS = {
    'standard': {},
    'cautious': {
        'policy.production.prerequisite_stage': 'staging',
        'policy.production.validity_minutes': 20,
        'policy.merge.approval': 'owner-and-reviewer',
        'policy.merge.required_evidence': ['tests', 'review', 'ci'],
        'policy.outside_contact.mode': 'blocked',
        'policy.visual.required_evidence': ['screenshot', 'walkthrough'],
    },
    'ship-fast': {
        'policy.production.validity_minutes': 180,
        'policy.production.prerequisite_stage': 'build',
        'policy.visual.required_evidence': [],
    },
}

INPUTS = {
    PRESET: _setting('standard', 'choice', 'replace', choices=tuple(PRESETS)),
    LOCKS: dict(default=[], kind='enum-list', choices=tuple(SETTINGS), merge='union', home='owner', layers=('owner',)),
    RELAXATIONS: dict(default=[], kind='relaxations', merge='replace', home='owner', layers=('owner',)),
}


def expanded(layer):
    """Within a single layer an explicit key replaces that preset's suggestion."""
    values = {}
    if PRESET in layer:
        values = {k: SETTINGS[k]['default'] for k in PRESET_KEYS}
        values.update(PRESETS[layer[PRESET]])
    values.update((k, v) for k, v in layer.items() if k in SETTINGS)
    return values


def restrict(key, current, candidate):
    """Meet two validated requirements. Incomparable target names retain the established binding."""
    spec = SETTINGS[key]
    if key == RUN_LIMIT:
        if current is None or candidate is None:
            return None
        if (current['approver'], current['seat']) != (candidate['approver'], candidate['seat']):
            return None
        return min((current, candidate), key=lambda rule: rule['ceiling_usd_cents'])
    if spec['merge'] == 'rank':
        return max((current, candidate), key=spec['choices'].index)
    if spec['merge'] == 'min':
        return min(current, candidate)
    if spec['merge'] == 'union':
        return list(dict.fromkeys(current + candidate))
    if spec['merge'] == 'intersection':
        if current is None:
            return candidate
        if candidate is None:
            return current
        return [v for v in current if v in candidate]
    if spec['merge'] == 'exact':
        return current
    raise ValueError('unknown risk merge rule')
