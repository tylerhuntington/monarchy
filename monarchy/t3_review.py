"""Validate review evidence obtained from the selected host's read-only bridge."""
import re

from .delivery import _fields, _number, _sha, _text
from .preferences import digest
from .records import Conflict

OPUS = ('claude', 'claude', 'claude-opus-5-5', {'effort': 'high'})
ASTRA = ('gpt', 'codex', 'gpt-6.2-astra', {'reasoningEffort': 'ultra', 'serviceTier': 'priority'})
UNRESOLVED = {'unknown', 'mixed', 'other', 'unresolved', 'unavailable'}


def _family(value):
    if not isinstance(value, str) or value in UNRESOLVED or not re.fullmatch(r'[a-z][a-z0-9-]*', value):
        raise Conflict('host must identify the actual execution family')
    return value


def execution(native):
    value = native.get('execution')
    if not isinstance(value, dict) or native.get('execution_verified') is not True:
        raise Conflict('host must verify actual execution identity, model family and effective settings')
    _execution_fields(value)
    if any(value[k] != native[k] for k in ('thread', 'task', 'run')):
        raise Conflict('execution belongs to another native assignment')
    return value


def _execution_fields(value):
    _fields(value, ['task', 'run', 'thread', 'actor', 'provider', 'family', 'model', 'settings'])
    for key in ('task', 'run', 'thread', 'actor', 'provider', 'model', 'family'):
        _text(value[key], key)
    _family(value['family'])
    if (not isinstance(value['settings'], dict)
            or any(value[k].lower() in UNRESOLVED for k in ('model', 'provider', 'actor'))):
        raise Conflict('execution lacks a verified provider, model, identity or effective settings')
    for prefix, provider, family in [('gpt-', 'codex', 'gpt'), ('claude-', 'claude', 'claude')]:
        if (value['model'].lower().startswith(prefix) or value['provider'] == provider) and value['family'] != family:
            raise Conflict('execution route conflicts with attributed family')


def implementation(previous, produced, native, actual):
    """Keep all contributing runs, including each accepted repair by the same writer."""
    manifest = native.get('source_authorship')
    _fields(manifest, ['candidate', 'complete', 'source_ref', 'authors', 'previous_digest'])
    _text(manifest['source_ref'], 'source-backed candidate attribution')
    authors = manifest['authors']
    if (digest(manifest['candidate']) != digest(produced) or manifest['complete'] is not True
            or not isinstance(authors, list)):
        raise Conflict('return needs complete source attribution for the produced candidate')
    for author in authors:
        _execution_fields(author)
    runs = {author['run']: digest(author) for author in authors}
    if len(runs) != len(authors) or runs.get(actual['run']) != digest(actual):
        raise Conflict('candidate attribution must identify each material native execution exactly once')
    prior = previous.get('authorship') if previous else None
    if previous and (not prior or any(runs.get(a['run']) != digest(a) for a in prior['authors'])):
        raise Conflict('repair omitted or changed previous material execution evidence')
    if manifest['previous_digest'] != (digest(prior) if prior else None):
        raise Conflict('candidate attribution does not continue the checked source history')
    return dict(execution=actual, authorship=manifest, **produced)


def launch_route(native, launch, *, included=False):
    """Read back the admission-time account receipt, bound to this launch."""
    proof = native.get('launch_route')
    if not isinstance(proof, dict) or proof.get('launch') != launch or proof.get('verified') is not True:
        raise Conflict('missing verified native launch route')
    provider = _text(proof.get('provider'), 'executed provider')
    family = _family(proof.get('family'))
    if provider.lower() in UNRESOLVED or provider != provider.lower():
        raise Conflict('host must resolve the native provider for this launch')
    if (family == 'claude') != (provider == 'claude'):
        raise Conflict('Claude admissions require the verified subscription route')
    actual = native.get('execution', {})
    if actual and (not isinstance(actual, dict) or actual.get('provider') != provider or actual.get('family') != family):
        raise Conflict('account route differs from the executed provider')
    if provider == 'claude' or included:
        _text(proof.get('account'), 'actual subscription account')
        _text(proof.get('receipt'), 'prelaunch included entitlement and capacity evidence')
        if (proof.get('included') is not True or proof.get('capacity') is not True
                or proof.get('overage') is not False or proof.get('paid_fallback') is not False):
            raise Conflict('confirmed included capacity without overage or paid fallback required')
    if provider == 'claude':
        weekly = proof.get('weekly')
        if (not isinstance(weekly, dict) or weekly.get('account') != proof['account']
                or weekly.get('scope') != 'account-wide-weekly' or weekly.get('fresh_for_launch') is not True
                or type(weekly.get('percent')) not in (int, float) or not 0 <= weekly['percent'] < 95):
            raise Conflict('Claude needs fresh account-wide weekly usage below 95 percent')
    return proof


CONTROLS = {'security-privacy', 'authentication-credentials', 'destructive-shared-data',
            'production-infrastructure', 'financial-transactions', 'irreversible-public-action'}


def review_tier(native, target):
    facts = native.get('review_classification')
    _fields(facts, ['target_digest', 'diff_ref', 'material_control', 'owner_request'])
    if facts['target_digest'] != digest(target):
        raise Conflict('review classification belongs to another candidate')
    _text(facts['diff_ref'], 'verified classification of the actual diff')
    request = facts['owner_request']
    if request is not None:
        _fields(request, ['kind', 'repository', 'owner_verified', 'ref'], ['issue', 'pr'])
        item = 'pr' if 'pr' in request else 'issue'
        number = target['pr'] if item == 'pr' else native['issue']
        _text(request['ref'], 'named operator request')
        if (request['repository'] != target['repository'] or ('pr' in request and 'issue' in request)
                or type(request.get(item)) is not int or request[item] != number or request['owner_verified'] is not True
                or request['kind'] not in ('cross-family', 'council')):
            raise Conflict('review escalation needs a verified request for this item')
        if request['kind'] == 'council':
            raise Conflict('use the separately authorized council procedure for this named item')
    control = facts['material_control']
    if control is not None:
        _fields(control, ['kind', 'changed_control', 'consequence'], ['escalation_ref'])
        if _text(control['kind'], 'material control category') not in CONTROLS:
            raise Conflict('material change must affect a listed control')
        _text(control['changed_control'], 'specific control changed')
        _text(control['consequence'], 'credible consequence')
        if request is None:
            _text(control.get('escalation_ref'), 'agent escalation recorded with supervision')
    return 2 if request or control else 1


def review(lane, native):
    reviewer = execution(native)
    writer = lane.get('implementation') or {}
    manifest = writer.get('authorship')
    target = native.get('review_target')
    if not manifest or not isinstance(target, dict):
        raise Conflict('review requires verified complete implementation and checkout provenance')
    pair = lane.get('local_candidate') or lane
    pr = None if lane.get('local_candidate') else _number(lane.get('pr'))
    authors = manifest['authors']
    expected = dict(repository=native['repository'], pr=pr, head=_sha(pair['head']), base=_sha(pair['base']),
                    merge_base=_sha(target.get('merge_base')), authors=authors, authorship_digest=digest(manifest))
    shares_identity = any(author[key] == reviewer[key] for author in authors
                          for key in ('actor', 'thread', 'task', 'run'))
    if (digest(target) != digest(expected) or writer['head'] != pair['head']
            or writer['pr'] not in (None, pr) or shares_identity
            or native.get('review_access_verified_before_checkout') is not True
            or native.get('review_checkout_verified') is not True
            or native.get('independent_leaf_brief_verified') is not True
            or native.get('review_route_authorized') is not True):
        raise Conflict('review needs verified authorship, independent leaf and authorized checkout')
    requested = {k: reviewer[k] for k in ('provider', 'model', 'settings')}
    if native.get('requested_review_route') != requested:
        raise Conflict('observed reviewer differs from its authorized native dispatch request')
    tier = review_tier(native, target)
    account = launch_route(native, reviewer['run'], included=reviewer['provider'] == 'codex')
    qualification = dict(target=target, execution=reviewer, tier=tier, classification=native['review_classification'],
                         launch_route=account)
    families = {author['family'] for author in authors}
    actual = tuple(reviewer[k] for k in ('family', 'provider', 'model', 'settings'))
    if tier == 1:
        eligible = actual == ASTRA
    elif families == {'gpt'}:
        eligible = actual == OPUS
    elif families == {'claude'}:
        eligible = actual == ASTRA
    else:
        eligible = reviewer['family'] not in families
        qualification['supervision_ref'] = _text(native.get('supervision_ref'), 'qualified route authorization')
    if not eligible:
        raise Conflict('review route does not qualify at this tier; hold with the recorded Emissary')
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
                    or any(required['issuer'] == a['actor'] for a in qualification['target']['authors'])
                    or gate != {**required, 'qualification_digest': digest(qualification),
                                'review_ref': packet['review_ref']}):
                raise Conflict('required gate needs a designated independent issuer')
            _text(result.get('gate_receipt'), 'canonical gate receipt')
    return result


def decision_digest(lane, packet):
    receipt = lane.get('qualified_review')
    if not receipt or not lane.get('implementation'):
        raise Conflict('this issue parent has no qualified review for a merge decision')
    manifest = lane['implementation'].get('authorship')
    qualification = receipt['qualification']
    target = qualification['target']
    if (receipt['packet_digest'] != digest(packet) or target['pr'] != lane['pr']
            or target['repository'] != lane['issue_parent']['repository']
            or target['head'] != lane['head'] or target['base'] != lane['base']
            or not manifest or qualification.get('tier') not in (1, 2)
            or target.get('authorship_digest') != digest(manifest) or target['authors'] != manifest['authors']):
        raise Conflict('qualified review belongs to a different merge candidate')
    return digest(receipt)
