"""Validate review evidence obtained from the selected host's read-only bridge."""
import re

from .delivery import _fields, _number, _sha, _text
from .preferences import digest
from .records import Conflict

OPUS = ('claude', 'claude', 'claude-opus-5-5', {'effort': 'high'})
ASTRA = ('gpt', 'codex', 'gpt-6.2-astra', {'reasoningEffort': 'ultra', 'serviceTier': 'priority'})


def execution(native):
    value = native.get('execution')
    if not isinstance(value, dict) or native.get('execution_verified') is not True:
        raise Conflict('host must verify actual execution identity, model family and effective settings')
    _fields(value, ['task', 'run', 'thread', 'actor', 'provider', 'family', 'model', 'settings'])
    for key in ('actor', 'provider', 'model', 'family'):
        _text(value[key], key)
    if (any(value[k] != native[k] for k in ('thread', 'task', 'run'))
            or not isinstance(value['settings'], dict)
            or not re.fullmatch(r'[a-z][a-z0-9-]*', value['family'])
            or value['family'] in {'unknown', 'mixed', 'other', 'unresolved', 'unavailable'}):
        raise Conflict('execution belongs to another run or lacks a resolved family')
    for prefix, family in [('gpt-', 'gpt'), ('claude-', 'claude')]:
        if value['model'].lower().startswith(prefix) and value['family'] != family:
            raise Conflict('model and attributed family conflict')
    return value


def review(lane, native):
    """Same verified review target and execution must return from the admitted run."""
    reviewer = execution(native)
    writer = lane.get('implementation')
    target = native.get('review_target')
    if not writer or not isinstance(target, dict):
        raise Conflict('review requires verified implementation and checkout provenance')
    pair = lane.get('local_candidate') or lane
    pr = None if lane.get('local_candidate') else _number(lane.get('pr'))
    expected = dict(repository=native['repository'], pr=pr, head=_sha(pair['head']), base=_sha(pair['base']),
                    merge_base=_sha(target.get('merge_base')), authors=[writer['execution']])
    if (type(target.get('pr')) is not type(pr) or target != expected or writer['head'] != pair['head']
            or writer['execution']['actor'] == reviewer['actor']
            or native.get('review_access_verified_before_checkout') is not True
            or native.get('review_checkout_verified') is not True
            or native.get('independent_leaf_brief_verified') is not True
            or native.get('review_route_authorized') is not True):
        raise Conflict('review needs single verified authorship, independent leaf and authorized checkout')
    requested = {k: reviewer[k] for k in ('provider', 'model', 'settings')}
    if native.get('requested_review_route') != requested:
        raise Conflict('observed reviewer differs from its authorized native dispatch request')
    family = writer['execution']['family']
    route = ASTRA if family == 'claude' else OPUS
    if (tuple(reviewer[k] for k in ('family', 'provider', 'model', 'settings')) != route
            or family == reviewer['family']):
        raise Conflict('qualified cross-family adversarial reviewer unavailable; hold for supervision')
    qualification = {'target': target, 'execution': reviewer}
    if family not in {'gpt', 'claude'}:
        qualification['supervision_ref'] = _text(native.get('supervision_ref'), 'other-family supervision receipt')
    return qualification


def completed_review(qualification, native, observation):
    result = native.get('review_result')
    if not isinstance(result, dict) or result.get('qualification_digest') != digest(qualification):
        raise Conflict('review return lacks readback of the admitted reviewer and checked revisions')
    if (result.get('independent_first_pass_verified') is not True
            or result.get('scope_verified') is not True):
        raise Conflict('confirm first observations before claims and repository-required review scope')
    _text(result.get('first_observations_ref'), 'first observations')
    if observation.get('kind') == 'review-ready':
        packet = observation.get('packet')
        if (not isinstance(packet, dict) or result.get('review_ref') != packet.get('review_ref')
                or result.get('gate_policy_verified') is not True):
            raise Conflict('packet lacks the review returned under the repository gate policy')
        _text(packet.get('review_ref'), 'review reference')
        # The bridge resolves whether a separate gate exists from repository policy.
        # When it does, it verifies issuer, canonical contract, transport and exact pair.
        if type(result.get('gate_required')) is not bool:
            raise Conflict('repository gate requirements are unknown')
        if result['gate_required']:
            gate = result.get('gate')
            required = result.get('required_gate')
            if not isinstance(required, dict) or not isinstance(gate, dict):
                raise Conflict('missing repository gate contract or observed issuance')
            _fields(required, ['issuer', 'contract', 'transport'])
            for key in required:
                _text(required[key], key)
            if (result.get('designated_issuer_verified') is not True
                    or required['issuer'] == qualification['target']['authors'][0]['actor']
                    or gate != {**required, 'qualification_digest': digest(qualification),
                                'review_ref': packet['review_ref']}):
                raise Conflict('required gate needs a designated independent issuer')
            _text(result.get('gate_receipt'), 'canonical gate receipt')
    return result


def decision_digest(lane, packet):
    receipt = lane.get('qualified_review')
    if not receipt or not lane.get('implementation'):
        raise Conflict('this issue parent has no qualified review for a merge decision')
    target = receipt['qualification']['target']
    if (receipt['packet_digest'] != digest(packet) or target['pr'] != lane['pr']
            or target['repository'] != lane['issue_parent']['repository']
            or target['head'] != lane['head'] or target['base'] != lane['base']
            or target['authors'] != [lane['implementation']['execution']]):
        raise Conflict('qualified review belongs to a different merge candidate')
    return digest(receipt)
