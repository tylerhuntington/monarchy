"""Record authenticated T3 coordinator events inside the delivery board transaction."""
from .delivery import _fields, _number, _text
from .orders import render
from .preferences import Preferences, accepted, digest
from .records import Conflict, _payload, owner_answered
from . import t3_readback, t3_review

# The existing delivery lane owns capacity, source, PR, grant and decision.
# Native stage receipts supply immutable ancestry alongside that evolving state.
ENDPOINT_STATES = {'human-review', 'merged'}
MERGED_STATES = {'merged', 'externally-merged'}
STATES = {
    'reproduce': {'selected'}, 'diagnose': {'selected'}, 'plan': {'selected'},
    'implement': {'selected'}, 'test': {'selected', 'awaiting-review'}, 'review': {'review-reserved'},
    'ship': {'publication', 'human-review'}, 'verify': ENDPOINT_STATES | {'externally-merged'},
}
RETURNS = {
    'implement': {'local-candidate', 'published'},
    'review': {'prepublication-reviewed', 'review-ready', 'findings'},
    'ship': {'published', 'merged'},
}


def selected(records):
    return Preferences(records).installation_profile() is not None


def require_portable_transport(records):
    if selected(records):
        raise Conflict('the selected runtime requires direct stage admission and return on the delivery board')


def readback(records, action, request):
    project = request['project'].lower()
    Preferences(records).require_current(project)
    evidence = t3_readback.read_event(request['event'])
    expected = {'action': action, 'repository': project, 'event': request['event'],
                'coordinator': request['host'], 'request_digest': digest(request)}
    if any(evidence.get(k) != v for k, v in expected.items()):
        raise Conflict('host did not verify this coordinator action')
    for key in ('environment', 'project_id'):
        _text(evidence.get(key), key)
    return evidence


def reservation(project, number, evidence):
    return {'request_id': 'monarchy.issue.' + digest([project, number]),
            'reserved_event': evidence['event'], 'repository': project, 'issue': number,
            'environment': evidence['environment'],
            'project_id': evidence['project_id'], 'thread': None}


def check_scope(binding, evidence):
    if any(evidence.get(k) != binding[k] for k in ('repository', 'environment', 'project_id')):
        raise Conflict('native project or environment differs from the reservation')


def _native(binding, evidence, coordinator):
    native = evidence.get('native')
    if type(native) is not dict:
        raise Conflict('missing native thread readback')
    check_scope(binding, native)
    if (type(native.get('issue')) is not int or native['issue'] != binding['issue']
            or native.get('request_id') != binding['request_id']
            or native.get('reserved_event') != binding['reserved_event']
            or _text(native.get('thread'), 'native thread') == coordinator):
        raise Conflict('native identity differs from the reserved issue')
    return native


def bind(board, project, req, lane, binding, evidence):
    native = _native(binding, evidence, req['host'])
    if ('parent' not in native or native['parent'] is not None
            or native.get('relationship') != 'top-level' or native.get('launch_authorized') is not True
            or binding['thread'] not in (None, native['thread'])):
        raise Conflict('parent requires an authorized matching top-level launch')
    if board.db.execute(
        "SELECT 1 FROM delivery_lanes WHERE json_extract(data,'$.issue_parent.thread')=? "
        "AND json_extract(data,'$.issue_parent.environment')=? AND (project<>? OR number<>?) LIMIT 1",
        (native['thread'], binding['environment'], project, lane['number']),
    ).fetchone():
        raise Conflict('native parent already belongs to another issue')
    t3_review.launch_route(native, binding['request_id'])
    endpoint = _text(native.get('endpoint'), 'requested endpoint')
    endpoint_state = native.get('endpoint_state')
    if (endpoint_state not in ENDPOINT_STATES or binding.get('endpoint_state', endpoint_state) != endpoint_state
            or binding.get('endpoint', endpoint) != endpoint):
        raise Conflict('requested endpoint changed')
    _orders(board, project, native)
    binding.update(thread=native['thread'], endpoint=endpoint, endpoint_state=endpoint_state)
    return {'parent': binding}


def _orders(board, project, native):
    view = Preferences(board.records).require_current(project)
    orders = render('worker', view['config'], view['runtime_profile'])
    if native.get('config_pin') != view['pin_id'] or native.get('orders_sha256') != orders['sha256']:
        raise Conflict('native assignment did not load the current pinned worker brief')


def _assignment(lane, req, evidence, binding):
    native = _native(binding, evidence, req['host'])
    stage = req['stage']
    if stage not in STATES or not binding['thread']:
        raise Conflict('stage needs a bound issue parent')
    keys = ('thread', 'task', 'run', 'stage')
    assignment = {k: _text(req[k], k) for k in keys}
    if (any(native.get(k) != v for k, v in assignment.items())
            or native.get('parent') != binding['thread'] or native['thread'] == binding['thread']
            or native.get('relationship') != 'subagent' or native.get('candidate') != lane['candidate_id']
            or native.get('branch') != lane['branch']):
        raise Conflict('stage requires the exact direct delegated task and run')
    return native, assignment


def _verify_candidate(lane, native):
    pair = lane if lane['state'] in MERGED_STATES else lane.get('local_candidate') or lane
    if not pair.get('head') or not pair.get('base') or any(
            native.get(k) != pair[k] for k in ('head', 'base')):
        raise Conflict('native stage differs from the current head and base')


def _check_endpoint(lane, binding, native):
    post_merge = lane['state'] in MERGED_STATES
    required_state = 'merged' if post_merge else lane['state']
    if (binding['endpoint_state'] != required_state or native.get('endpoint') != binding['endpoint']
            or native.get('merge_commit') != lane.get('merge_commit')):
        raise Conflict('verification requires the requested endpoint and actual merge revision')
    if post_merge and (native.get('execution_mode') != 'read-only' or _number(native.get('pr')) != lane['pr']):
        raise Conflict('post-merge verification requires read-only custody of the recorded PR')


def _check_stage_custody(board, project, lane, native):
    if (lane.get('identity_conflict') or lane.get('dispatch_operation') or lane.get('session')
            or lane['capability'] in board._prerequisites(project) or native.get('authority_verified') is not True):
        raise Conflict('stage requires available custody, capability and verified native authority')
    if board.db.execute(
        "SELECT 1 FROM dispatch_reservations WHERE state='held' AND "
        "(session_id=? OR (writer_repository=? AND branch_ref=?)) LIMIT 1",
        (native['thread'], project, lane['branch'])
    ).fetchone():
        raise Conflict('stage overlaps existing dispatch custody')


def _post_merge_endpoint_grant(lane, grant):
    # The recorded merge ends source selection. The bound issue still needs
    # current authority for its requested endpoint. Preserve the original grant.
    scope = grant['payload']['references']
    if (scope is not None and {'kind': 'issue', 'number': lane['number']} not in scope
            or (lane['state'] == 'externally-merged' and lane.get('approval') != 'no-matching-owner-approval')
            or not lane.get('merge_ref')
            or lane.get('dispatch_session')):
        raise Conflict('post-merge endpoint requires current issue authority and settled custody')
    return grant['grant_id']


def _admit(board, project, req, lane, evidence, binding):
    native, assignment = _assignment(lane, req, evidence, binding)
    _orders(board, project, native)
    session, stage = assignment['thread'], assignment['stage']
    grant = board._grant(project)
    if stage == 'verify' and lane['state'] in MERGED_STATES:
        lane['endpoint_admission_grant'] = _post_merge_endpoint_grant(lane, grant)
    elif (lane['grant'] != grant['grant_id'] or lane.get('grant_hold')
          or lane.get('eligibility_holds') or lane.get('unapproved_merge_seen')):
        raise Conflict('stage requires an eligible source under the current grant')
    if lane.get('stage_assignment') or lane['state'] not in STATES[stage] or native.get('status') != 'running':
        raise Conflict('stage requires an available lane and a running child')
    _check_stage_custody(board, project, lane, native)
    if stage in {'review', 'ship', 'verify'}:
        _verify_candidate(lane, native)
        assignment.update(head=native['head'], base=native['base'])
    if stage == 'review' and (native.get('fresh_review') is not True or session in lane['builders']):
        raise Conflict('review needs a fresh independent child')
    if stage != 'review':
        t3_review.launch_route(native, assignment['run'])
    writer = lane.get('implementation', {}).get('execution')
    if stage == 'implement':
        actual = t3_review.execution(native)
        writer_fields = ('thread', 'task', 'actor', 'family', 'provider', 'model', 'settings')
        if writer and any(writer[k] != actual[k] for k in writer_fields):
            raise Conflict('return fixes and disputes to the original implementation writer')
        lane['stage_provenance'] = actual
    if stage == 'review':
        lane['stage_provenance'] = t3_review.review(lane, native)
    if stage in {'implement', 'ship'} and native.get('isolated_writer') is not True:
        raise Conflict('writing stages require verified isolated writer custody')
    if stage == 'ship' and lane['state'] == 'human-review':
        decision = board.records.get_decision(lane['decision_id'])
        expected = {'head': lane['head'], 'base': lane['base'], 'pr': lane['pr'],
                    'project': project, 'packet_digest': digest(lane['packet']), 'kind': 'delivery.human-merge'}
        expected['review_digest'] = t3_review.decision_digest(lane, lane['packet'])
        if (not owner_answered(decision) or not accepted(decision['answer'])
                or any(decision['payload'].get(k) != v for k, v in expected.items())):
            raise Conflict('shipping the merge needs exact-candidate owner approval')
    if stage == 'verify':
        current = {k: lane.get(k) for k in ('head', 'base', 'merge_commit')}
        _check_endpoint(lane, binding, native)
        if binding.get('verified_candidate') == current:
            raise Conflict('verification requires the outstanding endpoint and candidate')
    # Every run is unique. Only the accepted writer can continue its original task.
    prior = board.db.execute(
        'SELECT run,thread,task,stage,project,number,returned FROM t3_stages '
        'WHERE environment=? AND (task=? OR run=? OR thread=?)',
        (binding['environment'], assignment['task'], assignment['run'], session))
    for row in prior:
        if (stage != 'implement' or not writer or not row['returned'] or row['run'] == assignment['run']
                or (row['stage'], row['task'], row['thread'], row['project'], row['number'])
                != (stage, assignment['task'], session, project, lane['number'])):
            raise Conflict('only the original writer may resume its settled task in a fresh run')
    board.db.execute('INSERT INTO t3_stages(environment,task,run,thread,project,number,stage,admitted) '
                     'VALUES(?,?,?,?,?,?,?,?)',
                     (binding['environment'], assignment['task'], assignment['run'], session,
                      project, lane['number'], stage, req['event']))
    if stage in {'implement', 'review'}:
        board._start(project, lane, req, {'session': session, 'native_ref': req['event']})
    elif stage not in {'verify', 'ship'}:
        lane['builders'].append(session)
    lane.update(stage_assignment=assignment, event=req['event'], wake=req['wake'])
    occupied = evidence.get('occupied')
    if (not isinstance(occupied, list) or len(occupied) > 100
            or len({_text(v, 'occupied worker') for v in occupied}) != len(occupied)
            or session not in occupied):
        raise Conflict('admission requires a complete native census including the child')
    lanes = [lane if other['number'] == lane['number'] else other for other in board._lanes(project)]
    if board._capacity(project, lanes, occupied) > grant['payload']['builder_cap']:
        raise Conflict('stage exceeds the project budget')
    return {'assignment': assignment}


def _check_return_receipts(project, lane, binding, assignment, observation, evidence, native):
    # The reviewer supplies verified facts. The parent can assemble the decision
    # text afterwards without requiring the child to predict the final packet.
    kind = observation.get('kind')
    result = observation.copy()
    receipt = {'actor': binding['thread'], 'task': assignment['task'], 'run': assignment['run']}
    if kind == 'review-ready':
        packet = observation.get('packet')
        if not isinstance(packet, dict):
            raise Conflict('review return requires a parent packet')
        presentation = {'why', 'change', 'impact', 'inspect', 'risk', 'decision'}
        result['packet'] = {k: v for k, v in packet.items() if k not in presentation}
        receipt['assembled_packet_digest'] = digest(packet)
    if kind in {'published', 'review-ready'}:
        ref = result.pop('watch_ref') if kind == 'published' else lane['watch_ref']
        pr = observation['pr'] if kind == 'published' else lane['pr']
        expected = {'repository': project, 'pr': pr, 'complete': True,
                    'active': [{'owner': binding['thread'], 'ref': ref}]}
        watches = evidence.get('pr_watches')
        if (not isinstance(watches, dict) or watches.get('complete') is not True
                or type(watches.get('pr')) is not int or watches != expected):
            raise Conflict('the issue parent needs sole verified watch coverage for this PR')
    receipt['result_digest'] = digest(result)
    if native.get('result_digest') != receipt['result_digest'] or evidence.get('parent_receipt') != receipt:
        raise Conflict('native stage result or parent receipt differs from the return')


def _settle_terminal(board, project, req, lane, assignment, observation, native):
    _fields(observation, ['kind', 'reason', 'stopped_ref'])
    kind = observation['kind']
    reason = _text(observation['reason'], 'terminal stage reason')
    stopped = _text(observation['stopped_ref'], 'terminal custody evidence')
    if (native.get('status') not in {'completed', 'cancelled', 'blocked'}
            or native.get('quiescent') is not True or native.get('stopped_ref') != stopped
            or (kind == 'cancelled' and native['status'] != 'cancelled')):
        raise Conflict('terminal return needs verified quiescence of the admitted run and its effects')
    board._settled(project, lane, stopped)
    if kind == 'superseded':
        current = lane.get('local_candidate') or lane
        if (assignment['stage'] != 'review' or lane['state'] != 'reviewing'
                or all(current.get(k) == assignment[k] for k in ('head', 'base'))):
            raise Conflict('superseded review requires a changed candidate')
        lane['state'] = 'awaiting-review'
    elif lane['state'] in {'selected', 'running', 'reviewing', 'awaiting-review'}:
        lane['resume_review'] = lane['state'] in {'reviewing', 'awaiting-review'}
        lane['state'] = 'blocked'
    # Publication, approval and endpoint obligations survive an unsuccessful
    # ship or verify stage. A fresh child may retry after reconciliation.
    if lane.get('assignment'):
        lane['last_assignment'] = lane.pop('assignment')
    lane.update(session=None, owner=req['host'], reason=reason)


def _return(board, project, req, lane, evidence, binding):
    native, assignment = _assignment(lane, req, evidence, binding)
    stage = assignment['stage']
    if stage in {'review', 'ship', 'verify'}:
        assignment.update(head=native.get('head'), base=native.get('base'))
    if lane.get('stage_assignment') != assignment:
        raise Conflict('return requires the admitted child, run and candidate')
    endpoint_grant = None
    observation = req['observation']
    if not isinstance(observation, dict):
        raise Conflict('stage needs a typed result')
    terminal = observation.get('kind') in {'cancelled', 'blocked', 'superseded'}
    if not terminal:
        if native.get('status') != 'completed':
            raise Conflict('successful return requires a completed native run')
        if stage in {'review', 'ship', 'verify'}:
            _verify_candidate(lane, native)
        if stage == 'ship' and observation.get('kind') == 'merged':
            if lane['state'] != 'human-review':
                raise Conflict('merge requires an exact-candidate human decision')
            decision = board.records.get_decision(lane['decision_id'])
            if decision['payload'].get('review_digest') != t3_review.decision_digest(lane, lane['packet']):
                raise Conflict('merge receipt requires the approved qualified review')
        if stage == 'implement' and t3_review.execution(native) != lane.get('stage_provenance'):
            raise Conflict('implementation execution changed since admission')
        if stage == 'review':
            qualification = t3_review.review(lane, native)
            if qualification != lane.get('stage_provenance'):
                raise Conflict('review provenance changed since admission')
            result = t3_review.completed_review(qualification, native, observation)
            if observation.get('kind') == 'review-ready':
                lane['qualified_review'] = dict(event=req['event'], qualification=qualification, result=result,
                                                packet_digest=digest(observation['packet']))
                board._save(project, lane)  # _observe reads this inside the same transaction.
    _check_return_receipts(project, lane, binding, assignment, observation, evidence, native)
    if terminal:
        _settle_terminal(board, project, req, lane, assignment, observation, native)
    elif stage in RETURNS:
        if observation.get('kind') not in RETURNS[stage]:
            raise Conflict('return kind differs from the admitted stage')
        # Reuse the existing packet, published candidate, settlement and owner
        # decision checks. This call shares the surrounding board transaction.
        trans = {k: req[k] for k in ('project', 'number', 'host', 'revision', 'event', 'wake')}
        trans['observation'] = dict(observation)
        if lane.get('assignment'):
            trans['observation']['assignment'] = lane['assignment']
        if lane.get('cycle'):
            trans['observation']['cycle'] = lane['cycle']
        board._observe(project, trans)
        fresh = next(row for row in board._lanes(project) if row['number'] == lane['number'])
        lane.clear()
        lane.update(fresh)
    else:
        _fields(observation, ['evidence'])
        _text(observation['evidence'], 'stage result')
        if stage == 'verify':
            _check_endpoint(lane, binding, native)
            if lane['state'] in MERGED_STATES:
                _check_stage_custody(board, project, lane, native)
                endpoint_grant = _post_merge_endpoint_grant(lane, board._grant(project))
            binding['verified_candidate'] = {k: lane.get(k) for k in ('head', 'base', 'merge_commit')}
            binding['verified_endpoint'] = observation['evidence']
    provenance = lane.pop('stage_provenance', None)
    if stage == 'implement' and not terminal:
        produced = {k: observation.get(k) for k in ('head', 'base', 'pr')}
        if native.get('produced_candidate') != produced:
            raise Conflict('host must bind the implementation run to its actual candidate')
        lane['implementation'] = t3_review.implementation(lane.get('implementation'), produced, native, provenance)
    if observation.get('kind') == 'published':
        binding = lane['issue_parent']
        binding['watch_owner'] = binding['thread']
    if observation.get('kind') == 'review-ready':
        lane['issue_parent']['packet_owner'] = binding['thread']
    lane.pop('stage_assignment')
    lane.update(event=req['event'], wake=req['wake'])
    receipt = {'assignment': assignment, 'parent': binding['thread'], 'number': lane['number'],
               'event': req['event'], 'wake': req['wake'], 'observation': observation,
               'result_digest': native['result_digest']}
    if stage == 'verify' and lane['state'] in MERGED_STATES:
        receipt['original_grant'] = lane['grant']
        # Older admissions required equality with the terminal lane's original grant.
        receipt['admission_grant'] = lane.pop('endpoint_admission_grant', lane['grant'])
    if endpoint_grant:
        receipt['verification_grant'] = endpoint_grant
    if stage == 'implement' and not terminal:
        receipt['authorship_digest'] = digest(lane['implementation']['authorship'])
        receipt['source_authorship'] = lane['implementation']['authorship']
    saved = board.db.execute(
        'UPDATE t3_stages SET returned=?, receipt=? WHERE environment=? AND task=? AND run=? '
        'AND thread=? AND returned IS NULL',
        (req['event'], _payload(receipt), binding['environment'], assignment['task'],
         assignment['run'], assignment['thread']))
    if saved.rowcount != 1:
        raise Conflict('stage custody no longer matches the unreturned native assignment')
    return {'returned': assignment, 'state': lane['state']}


def record(board, action, project, req, evidence):
    common = ['project', 'host', 'event', 'revision', 'wake', 'number']
    stage_fields = ['thread', 'task', 'run', 'stage']
    _fields(req, common + (stage_fields if action in {'admit', 'return'} else [])
            + (['observation'] if action == 'return' else []))
    number = _number(req['number'])
    lane = next((r for r in board._lanes(project) if r['number'] == number), None)
    if not lane or lane['kind'] != 'issue':
        raise Conflict('classify and select a canonical issue before reserving a parent')
    binding = lane.get('issue_parent')
    if not binding:
        if action != 'reserve' or lane['state'] != 'selected' or lane.get('dispatch_operation') or lane['session']:
            raise Conflict('reserve a settled selected issue before launch')
        grant = board._grant(project)
        if grant['grant_id'] != lane['grant'] or lane.get('eligibility_holds'):
            raise Conflict('parent requires an eligible issue and current grant')
        binding = lane['issue_parent'] = reservation(project, number, evidence)
    check_scope(binding, evidence)
    if action == 'reserve':
        result = {'parent': binding}
    elif action == 'bind-parent':
        result = bind(board, project, req, lane, binding, evidence)
    elif action == 'admit':
        result = _admit(board, project, req, lane, evidence, binding)
    else:
        result = _return(board, project, req, lane, evidence, binding)
    board._save(project, lane)
    return result


def guard_observation(board, project, request):
    # External facts and owner decisions still evolve the original delivery
    # lane. Child effects always enter through the authenticated return path.
    allowed = {'changed-head', 'changed-base', 'checks-changed', 'blocked', 'parked', 'unblocked',
               'closed-without-merge', 'reopen-issue', 'external-merge', 'clarify-answer',
               'owner-return', 'provisioning-blocked', 'settled-old-grant'}
    lane = next((r for r in board._lanes(project) if r['number'] == request['number']), None)
    if (not lane or lane.get('stage_assignment') or request['observation'].get('kind') not in allowed
            or request['observation'].get('siblings')):
        raise Conflict('stage events require authenticated admission and return')
