"""Persistent delivery supervision. Native effects and observations belong to the project host."""

import copy
import json
from datetime import datetime, timezone

from .approval import _checks
from .backlog import Backlog, _references, policy, project_name
from .backlog_selection import (
    MAX_SNAPSHOT_AGE_SECONDS,
    _at,
    _snapshot,
    owns_open_links,
    select,
    validate_candidate,
)
from .preferences import REVISION, accepted, digest
from .records import Conflict, RecordError, _now, _payload, owner_answered


TABLES = {
    'delivery_boards': 'project TEXT PRIMARY KEY, host TEXT NOT NULL, revision INTEGER NOT NULL, scan TEXT NOT NULL',
    'delivery_lanes': (
        'project TEXT NOT NULL REFERENCES delivery_boards(project), number INTEGER NOT NULL, '
        'data TEXT NOT NULL, candidate TEXT NOT NULL, PRIMARY KEY(project,number)'
    ),
    'delivery_receipts': (
        'project TEXT NOT NULL REFERENCES delivery_boards(project), event TEXT NOT NULL, '
        'request_hash TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(project,event)'
    ),
    'delivery_prerequisites': (
        'project TEXT NOT NULL REFERENCES delivery_boards(project), capability TEXT NOT NULL, '
        'data TEXT NOT NULL, PRIMARY KEY(project,capability)'
    ),
}
CHARGED = {'selected', 'running', 'review-reserved', 'reviewing', 'uncertain'}
WAKE_KINDS = {'worker-return', 'pr-update', 'capability-change', 'owner-answer', 'reconciliation'}


def install_tables(db, version):
    for name, columns in TABLES.items():
        if (
            version >= 8
            and not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)
            ).fetchone()
        ):
            raise RecordError('royalty database is missing delivery history')
        db.execute('CREATE TABLE IF NOT EXISTS ' + name + ' (' + columns + ')')


def _text(value, name):
    if (
        type(value) is not str
        or not value.strip()
        or len(value) > 2048
        or any(ord(c) < 32 for c in value)
    ):
        raise RecordError('delivery requires bounded ' + name)
    return value


def _wake(value):
    if type(value) is not dict or set(value) != {'kind', 'ref'} or value['kind'] not in WAKE_KINDS:
        raise RecordError('delivery requires a worker, PR, owner, capability or reconciliation wake')
    _text(value['ref'], 'native wake reference')
    return value


def _sha(value):
    if type(value) is not str or not REVISION.fullmatch(value):
        raise RecordError('delivery requires a full revision')
    return value


def _number(value):
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise RecordError('delivery requires a positive tracked item number')
    return value


def _fields(data, required, optional=()):
    if type(data) is not dict or not set(required) <= data.keys() <= set(required) | set(optional):
        raise RecordError('delivery input has missing or unexpected fields')


def _matches_branch(project, lane, repository, branch):
    branch = _text(branch, 'native head branch')
    ref = branch if branch.startswith('refs/heads/') else 'refs/heads/' + branch
    return project_name(repository) == project and ref == lane['branch']


def valid_merge_answer(answer):
    if type(answer) is not dict or type(answer.get('accept')) is not bool:
        return False
    return set(answer) == {'accept'} or (
        set(answer) == {'accept', 'disposition'}
        and answer['accept'] is False
        and answer['disposition'] in ('parked', 'rework')
    )


def _human_checks(data, project, lane, required):
    candidate = {'repository': project, 'source_revision': lane['head']}
    if required:
        if 'check_policy' in data:
            raise Conflict('local checks cannot replace configured hosted checks')
        _checks(data, required, candidate)
        return
    evidence = data.get('check_policy')
    _fields(
        evidence,
        [
            'repository',
            'pull_request',
            'head',
            'base',
            'complete',
            'hosted_required',
            'hosted_policy_ref',
            'local_required',
            'local_policy_ref',
            'local_runs',
        ],
    )
    if (
        evidence['repository'] != project
        or evidence['pull_request'] != lane['pr']
        or evidence['head'] != lane['head']
        or evidence['base'] != lane['base']
        or evidence['complete'] is not True
        or evidence['hosted_required'] != []
        or data['checks'] != []
    ):
        raise Conflict('human review needs a complete readback of zero hosted requirements at this PR')
    _text(evidence['hosted_policy_ref'], 'effective hosted branch and ruleset readback')
    _text(evidence['local_policy_ref'], 'repository check instructions at this revision')
    names = evidence['local_required']
    if (
        type(names) is not list
        or not 1 <= len(names) <= 100
        or len({_text(name, 'local check name') for name in names}) != len(names)
    ):
        raise Conflict('repository-local requirements must be known and distinct')
    runs = evidence['local_runs']
    if type(runs) is not list or len(runs) != len(names):
        raise Conflict('independent local evidence must cover each repository-required check')
    checked = []
    for run in runs:
        _fields(run, ['name', 'repository', 'source_revision', 'status', 'conclusion', 'verifier', 'ref'])
        if run['verifier'] != lane['session']:
            raise Conflict('the independent reviewer must verify each local result')
        _text(run['ref'], 'local command and result evidence')
        checked.append({k: v for k, v in run.items() if k not in {'verifier', 'ref'}})
    _checks({'checks': checked}, names, candidate)


def _packet(data, project, lane, required):
    _fields(
        data,
        (
            'why',
            'change',
            'impact',
            'inspect',
            'risk',
            'decision',
            'pull_request',
            'published_head',
            'review_head',
            'reviewer',
            'review_ref',
            'unresolved_findings',
            'mergeable',
            'checks',
            'visuals',
            'host_ref',
            'base_head',
            'draft',
            'head_repository',
            'head_branch',
        ),
        ['check_policy'],
    )
    for key in (
        'why',
        'change',
        'impact',
        'inspect',
        'risk',
        'decision',
        'reviewer',
        'review_ref',
        'host_ref',
    ):
        _text(data[key], key)
    if (
        data['published_head'] != lane['head']
        or data['review_head'] != lane['head']
        or _number(data['pull_request']) != lane['pr']
        or data['reviewer'] != lane['session']
        or data['reviewer'] in lane['builders']
        or data['unresolved_findings'] != []
        or data['mergeable'] is not True
        or data['draft'] is not False
    ):
        raise Conflict(
            'human review requires a published mergeable PR and independent review at this head'
        )
    if lane.get('identity_conflict') or not _matches_branch(
        project, lane, data['head_repository'], data['head_branch']
    ):
        raise Conflict('review packet and native PR must identify the assigned repository and branch')
    _human_checks(data, project, lane, required)
    if _sha(data['base_head']) != lane.get('base'):
        raise Conflict('packet base differs from the independently observed published PR base')
    visuals = data['visuals']
    if type(visuals) is not dict:
        raise RecordError('review requires a visual comparison or a no-visible-change explanation')
    if 'no_visible_change' in visuals:
        _fields(visuals, ['no_visible_change'])
        _text(visuals['no_visible_change'], 'no-visible-change explanation')
    else:
        _fields(visuals, ['base', 'candidate', 'privacy_checked'])
        if visuals['privacy_checked'] is not True:
            raise Conflict('reviewer must check visual evidence for private data')
        for name, revision in [('base', data['base_head']), ('candidate', lane['head'])]:
            artifact = visuals[name]
            _fields(artifact, ['revision', 'ref', 'label'])
            if artifact['revision'] != revision:
                raise Conflict('visual evidence must match the reviewed revisions')
            for key in ('ref', 'label'):
                _text(artifact[key], 'visual ' + key)
        if (
            visuals['base']['ref'] == visuals['candidate']['ref']
            or visuals['base']['label'] == visuals['candidate']['label']
        ):
            raise Conflict('label and link the two views distinctly (timecodes are accepted)')
    return copy.deepcopy(data)


def _aliases(project, inventory):
    """Connect same-repository identities even when only one side of a link is visible."""
    graph = {}
    for number, item in inventory.items():
        for link in item['related_issues'] + item['linked_prs']:
            if link['repository'] == project:
                other = link['number']
                graph.setdefault(number, set()).add(other)
                graph.setdefault(other, set()).add(number)
    return graph


def _identities(lane, graph):
    known = {lane['number'], *lane.get('aliases', [])}
    if lane.get('pr'):
        known.add(lane['pr'])
    remaining = list(known)
    while remaining:
        new = graph.get(remaining.pop(), set()) - known
        remaining.extend(new)
        known.update(new)
    return known


def _owned_pr(lane):
    if lane['kind'] != 'issue' or not lane.get('pr') or not lane.get('watch_ref'):
        return None
    return {
        'issue': lane['number'],
        'pr': lane['pr'],
        'branch': lane['branch'].removeprefix('refs/heads/'),
        'head': lane['head'],
    }


def _review_vehicles(lane):
    vehicles = {f"{lane['kind']}:{lane['number']}"}
    if lane.get('pr'):
        vehicles.add(f"pull-request:{lane['pr']}")
    return vehicles


def verify_continuation(records, project, grant_id, candidate):
    """Authorize a normal backlog binding or admission against the exact current journal lane."""
    continuation = candidate['selection']['continuation']
    row = records._connection.execute(
        'SELECT data FROM delivery_lanes WHERE project=? AND number=?', (project, candidate['number'])
    ).fetchone()
    lane = json.loads(row[0]) if row else {}
    if (
        not lane
        or not continuation
        or lane['state'] not in {'selected', 'running'}
        or lane['candidate_id'] != candidate['candidate_id']
        or lane['grant'] != grant_id
        or lane.get('identity_conflict')
        or lane.get('eligibility_holds')
        or lane.get('grant_hold')
        or _owned_pr(lane) != continuation
    ):
        raise Conflict('only the current delivery writer may continue its own already published PR')


def _lane_holds(project, lane, inventory, holds):
    observed = [inventory[number] for number in {lane['number'], lane.get('pr')} if number in inventory]
    if not observed:
        return ['outside-current-window']
    reasons = set()
    for item in observed:
        item_reasons = set(holds.get(item['number'], ()))
        if owns_open_links(item, _owned_pr(lane), lane['branch'].removeprefix('refs/heads/')):
            item_reasons.discard('existing-open-pr')
        if item['state'] != 'OPEN' or item['branch_repository'] != project:
            item_reasons.add('source-ineligible')
        reasons.update(item_reasons)
    return sorted(reasons)


class Delivery:
    def __init__(self, records):
        self.records = records
        self.db = records._connection

    def _board(self, project):
        return self.db.execute('SELECT * FROM delivery_boards WHERE project=?', (project,)).fetchone()

    def _lanes(self, project):
        return [
            json.loads(r[0])
            for r in self.db.execute(
                'SELECT data FROM delivery_lanes WHERE project=? ORDER BY number', (project,)
            )
        ]

    def _prerequisites(self, project):
        return {
            r[0]: json.loads(r[1])
            for r in self.db.execute(
                'SELECT capability,data FROM delivery_prerequisites WHERE project=? ORDER BY capability',
                (project,),
            )
        }

    def _save(self, project, lane):
        self.db.execute(
            'UPDATE delivery_lanes SET data=? WHERE project=? AND number=?',
            (_payload(lane), project, lane['number']),
        )

    def _reserved_slots(self, project, lanes):
        # A selected writer can already hold a journal reservation before its
        # native readback. Match that reservation to the delivery candidate.
        slots = {}
        custody = {}
        for row in self.db.execute(
            "SELECT session_id, payload, branch_ref FROM dispatch_reservations "
            "WHERE project=? AND state='held'",
            (project,),
        ):
            slots.setdefault(row['session_id'], None)
            custody[row['branch_ref']] = (
                json.loads(row['payload']).get('candidate_id'),
                row['session_id'],
            )
        for lane in lanes:
            if lane['state'] in CHARGED:
                writer = custody.get(lane['branch'])
                if (
                    writer
                    and writer[0] == lane['candidate_id']
                    and lane['state'] in {'selected', 'running'}
                ):
                    key = writer[1]
                else:
                    key = lane['session'] or lane.get('dispatch_session') or ('reserved', lane['number'])
                slots[key] = lane.get('pool')
        return slots

    def _capacity(self, project, lanes, occupied):
        return len(set(occupied).union(self._reserved_slots(project, lanes)))

    def state(self, project):
        project = project_name(project)
        with self.records._transaction():
            board = self._board(project)
            if board is None:
                return {'project': project, 'revision': 0, 'host': None, 'lanes': [], 'scan': None}
            scan = json.loads(board['scan'])
            lanes = self._lanes(project)
            return {
                'project': project,
                'revision': board['revision'],
                'host': board['host'],
                'lanes': lanes,
                'scan': scan,
                'charged': self._capacity(project, lanes, scan['occupied']),
                'prerequisites': self._prerequisites(project),
            }

    def candidate(self, project, number):
        return self._reserved_candidate(project, number, 'selected')

    def _reserved_candidate(self, project, number, state):
        row = self.db.execute(
            'SELECT candidate,data FROM delivery_lanes WHERE project=? AND number=?',
            (project_name(project), _number(number)),
        ).fetchone()
        lane = json.loads(row['data']) if row else None
        if not lane or lane['state'] != state:
            raise Conflict('item has no selected builder assignment' if state == 'selected'
                           else 'item has no reserved review assignment')
        candidate = json.loads(row['candidate'])
        if candidate['candidate_id'] != lane['candidate_id']:
            raise Conflict('delivery candidate differs from its reservation')
        return candidate

    def record(self, action, request):
        """One CAS against the project board. Retried native events cannot replay old effects."""
        encoded = _payload(request)
        project = project_name(request['project'])
        host = _text(request['host'], 'project host')
        event = _text(request['event'], 'native event reference')
        expected = request['revision']
        if type(expected) is not int or expected < 0:
            raise RecordError('delivery requires a board revision')
        _wake(request['wake'])
        request_hash = digest([action, encoded])
        with self.records._transaction():
            board = self._board(project)
            prior = self.db.execute(
                'SELECT * FROM delivery_receipts WHERE project=? AND event=?', (project, event)
            ).fetchone()
            if prior:
                if prior['request_hash'] != request_hash:
                    raise Conflict('event identity already used for a different observation')
                return {'revision': prior['revision'], 'replayed': True}
            if board and board['host'] != host:
                raise Conflict('only the recorded host owns this board')
            if expected != (board['revision'] if board else 0):
                raise Conflict('board changed; recover the current board before proceeding')
            if not board:
                if action != 'refill':
                    raise Conflict('first reconcile the project inventory')
                self.db.execute(
                    'INSERT INTO delivery_boards VALUES(?,?,0,?)',
                    (project, host, _payload({'occupied': []})),
                )
            if action == 'refill':
                result = self._refill(project, request)
            elif action == 'observe':
                result = self._observe(project, request)
            elif action == 'transfer':
                result = self._transfer(project, request)
            elif action == 'capability':
                result = self._clear_capability(project, request)
            else:
                raise RecordError('unknown delivery action')
            revision = expected + 1
            self.db.execute('UPDATE delivery_boards SET revision=? WHERE project=?', (revision, project))
            self.db.execute(
                'INSERT INTO delivery_receipts VALUES(?,?,?,?)', (project, event, request_hash, revision)
            )
            return {'revision': revision, **result}

    def _grant(self, project):
        grant = Backlog(self.records).state(project)
        if grant['state'] != 'active' or grant['held_reasons']:
            raise Conflict('selection and start require a current applicable project backlog grant')
        return grant

    def _current_candidate(self, project, lane, snapshot, config, facts, members, winner=None):
        from .priorities import ranked_assignment
        # Preserve a still-current winner's exact selection, including the rest
        # of its ranked window. Never expand custody into another lane's sweep.
        identities = {lane['number'], lane.get('pr')}
        if (winner and members and winner['number'] in identities
                and set(ranked_assignment(winner).get('group', ())) == members):
            candidate = winner
        else:
            continuation = copy.deepcopy(facts)
            for fact in continuation:
                ref = fact['reference']
                if ref['number'] not in identities and f"{ref['kind']}:{ref['number']}" not in members:
                    fact['ownership'] = 'owned'
            owned = _owned_pr(lane)
            # Use normal PR selection whenever the PR is in the current native inventory.
            if owned and any(item['number'] == owned['pr'] for item in snapshot['items']):
                owned = None
            candidate = select(snapshot, config, continuation, continuation=owned)['candidate']
        if (candidate is None or candidate['number'] not in identities
                or candidate['branch_repository'] != project
                or 'refs/heads/' + candidate['branch'] != lane['branch']):
            return None
        if lane['state'] in {'awaiting-review', 'review-reserved'}:
            # Switching between an issue and its own PR may change the vehicle.
            # A held sweep member must not silently disappear from the review.
            vehicles = _review_vehicles(lane)
            group = set(ranked_assignment(candidate)['group'])
            if (f"{candidate['kind']}:{candidate['number']}" not in vehicles
                    or group - vehicles != members - vehicles):
                return None
        validate_candidate(candidate, snapshot, config=config)
        return candidate

    def _save_candidate(self, project, lane, candidate):
        lane['candidate_id'] = candidate['candidate_id']
        self.db.execute(
            'UPDATE delivery_lanes SET candidate=? WHERE project=? AND number=?',
            (_payload(candidate), project, lane['number']),
        )
        self._save(project, lane)

    def _check_ranked_review(self, project, lane, lanes, scan, task, config, snapshot, prepare):
        """Validate the review reservation without creating a writer lease."""
        from .priorities import placement, ranked_assignment

        candidate = self._reserved_candidate(project, lane['number'], 'review-reserved')
        ranked = ranked_assignment(candidate)
        key = f"{candidate['kind']}:{candidate['number']}"
        if (not ranked or ranked['pool'] != lane.get('pool')
                or key not in _review_vehicles(lane) or key not in ranked['group']
                or candidate['snapshot_digest'] != scan.get('source_digest')
                or candidate['branch_repository'] != project
                or 'refs/heads/' + candidate['branch'] != lane['branch']
                or candidate['selection'].get('continuation') not in (None, _owned_pr(lane))):
            raise Conflict('ranked review differs from its reserved assignment')
        observed = scan.get('observed_at')
        if not observed or not 0 <= (
            datetime.now(timezone.utc) - datetime.fromisoformat(_at(observed))
        ).total_seconds() <= MAX_SNAPSHOT_AGE_SECONDS:
            raise Conflict('ranked review requires a fresh delivery census')
        if snapshot is None:
            if not prepare:
                raise Conflict('ranked review admission requires a fresh source read receipt')
            # The refill read covers this exact source and reservation.
            snapshot = candidate['selection']['snapshot'] | {'observed_at': observed}
        validate_candidate(candidate, snapshot, config=config)
        binding = digest({key: lane.get(key) for key in (
            'candidate_id', 'pr', 'head', 'base', 'local_candidate', 'dispatch_operation', 'dispatch_session'
        )})
        if not prepare and lane.get('review_binding') != binding:
            raise Conflict('prepared review binding changed before admission')
        placement(self.records, task, candidate,
                  review_slots=self._reserved_slots(project, lanes), census=scan['occupied'])
        lane['review_binding'] = binding

    def _renew_lane(self, project, lane, grant, inventory, req):
        if lane['grant'] == grant['grant_id'] or lane['state'] in {
            'merged',
            'closed',
            'externally-merged',
        }:
            return
        scope = grant['payload']['references']
        original = {'kind': lane['kind'], 'number': lane['number']}
        if scope is not None and original not in scope:
            reason = 'outside-current-grant'
        elif lane['state'] in CHARGED or lane.get('dispatch_operation') or lane.get('dispatch_session'):
            reason = 'settle-prior-grant-reservation'
        elif original['number'] not in inventory:
            reason = 'read-original-granted-item'
        else:
            lane['previous_grant'] = lane['grant']
            lane['grant'] = grant['grant_id']
            lane['grant_epoch'] = grant['grant_id']
            lane.pop('grant_hold', None)
            self._save(project, lane)
            return
        lane['grant_hold'] = {
            'reason': reason,
            'previous': lane['grant'],
            'current': grant['grant_id'],
            'owner': req['host'],
            'wake': req['wake'],
        }
        self._save(project, lane)

    def _refill(self, project, req):
        _fields(
            req,
            [
                'project',
                'host',
                'event',
                'revision',
                'wake',
                'snapshot',
                'classifications',
                'occupied',
                'capability',
            ],
            ['capabilities', 'coverage'],
        )
        grant = self._grant(project)
        config, _, _ = policy(self.records, project, current=True)
        snapshot = req['snapshot']
        if snapshot is None and req['classifications'] == []:
            source = {'repository': project, 'references': [], 'items': [], 'digest': None}
        else:
            source = _snapshot(snapshot)
        if source['repository'] != project or (
            grant['payload']['references'] is not None
            and _references(source['references']) != grant['payload']['references']
        ):
            raise Conflict('candidate window must match the granted project scope')
        facts = copy.deepcopy(req['classifications'])
        # Validate *all* classifications before enriching them with durable board ownership.
        inventory = {item['number']: item for item in source['items']}
        if config.get('ranking.home',{}).get('value') and len(inventory)!=len(source['items']):
            raise Conflict('delivery journal requires unique GitHub tracking numbers per project')
        holds = {}
        winner = None
        if snapshot is not None:
            seen_at = datetime.fromisoformat(_at(snapshot.get('observed_at')))
            if (
                not 0
                <= (datetime.now(timezone.utc) - seen_at).total_seconds()
                <= MAX_SNAPSHOT_AGE_SECONDS
            ):
                raise Conflict('reconciliation needs a fresh inventory read')
            initial = select(snapshot, config, facts)
            winner = initial['candidate']
            holds = {h['reference']['number']: set(h['reasons']) for h in initial['held']}
        coverage = req.get('coverage', {'scope': 'window'})
        if coverage != {'scope': 'window'}:
            _fields(coverage, ['scope', 'inventory_ref', 'ranking_ref', 'total_open'])
            if (
                coverage['scope'] != 'host-ranked-project'
                or type(coverage['total_open']) is not int
                or coverage['total_open'] < len(inventory)
                or grant['payload']['references'] is not None
            ):
                raise RecordError('project-wide ranking requires complete project scope and inventory')
            _text(coverage['inventory_ref'], 'paged inventory evidence')
            _text(coverage['ranking_ref'], 'project-wide ranking evidence')
        occupied = req['occupied']
        if (
            type(occupied) is not list
            or len(occupied) > 100
            or len({_text(v, 'session') for v in occupied}) != len(occupied)
        ):
            raise RecordError('capacity requires a deduplicated native session census')
        capability = _text(req['capability'], 'execution capability')
        capabilities = req.get('capabilities', {})
        if type(capabilities) is not dict or set(capabilities) - {
            str(r['number']) for r in source['references']
        }:
            raise RecordError('capability mappings must identify tracked items in this window')
        for value in capabilities.values():
            _text(value, 'execution capability')
        pending = self._prerequisites(project)
        lanes = self._lanes(project)
        graph = _aliases(project, inventory)
        cap = grant['payload']['builder_cap']
        slots = self._reserved_slots(project, lanes)
        free = max(0, cap - len(set(occupied).union(slots)))
        pool_free = {}
        pool_slots = []
        groups = {lane['number']: set() for lane in lanes}
        held_members = set()
        if config.get('ranking.home', {}).get('value'):
            from .priorities import delivery_pool_slots, held_assignments, ranked_assignment
            pool_free, pool_slots = delivery_pool_slots(config, slots, occupied)
            for _, members in held_assignments(self.records, project):
                held_members.update(members)
            for number, raw in self.db.execute(
                'SELECT number, candidate FROM delivery_lanes WHERE project=?', (project,)
            ):
                groups[number].update(ranked_assignment(json.loads(raw)).get('group', ()))

        def pool_full(pool):
            return pool not in pool_free or pool_slots.count(pool) + pool_slots.count(None) >= pool_free[pool]

        def move_slot(lane, pool):
            """Transfer an unprepared reservation only if its destination has room."""
            previous = lane.get('pool')
            if pool == previous:
                return True
            pool_slots.remove(previous)
            if pool_full(pool):
                pool_slots.append(previous)
                return False
            pool_slots.append(pool)
            lane['pool'] = pool
            self._save(project, lane)
            return True

        eligible = {}
        for lane in lanes:
            self._renew_lane(project, lane, grant, inventory, req)
            pr = inventory.get(lane.get('pr'))
            issue = inventory.get(lane['number'])
            linked = next(
                (
                    link
                    for link in (issue or {}).get('linked_prs', [])
                    if link['number'] == lane.get('pr') and link['repository'] == project
                ),
                None,
            )
            views = [v for v in (pr, linked) if v]
            if views:
                previous_at = lane.get('pr_read_at')
                observed_at = _at(snapshot['observed_at'])
                view_digest = digest(views)
                if previous_at and (
                    observed_at < previous_at
                    or observed_at == previous_at
                    and view_digest != lane['pr_view_digest']
                ):
                    raise Conflict(
                        'older or conflicting native PR readback cannot replace newer evidence'
                    )
                lane.update(pr_read_at=observed_at, pr_view_digest=view_digest)
                self._save(project, lane)
            conflict = next(
                (
                    v
                    for v in views
                    if v.get('kind', 'pull-request') != 'pull-request'
                    or not _matches_branch(project, lane, v['branch_repository'], v['branch'])
                ),
                None,
            )
            if not conflict and len({v['source_revision'] for v in views}) > 1:
                conflict = linked
            if conflict:
                lane['identity_conflict'] = {
                    'event': req['event'],
                    'repository': conflict['branch_repository'],
                    'branch': conflict['branch'],
                    'pr': lane['pr'],
                }
                if lane['state'] == 'human-review':
                    self._invalidate(lane)
                    lane.update(state='awaiting-review', owner=req['host'])
                self._save(project, lane)
            elif views and lane.pop('identity_conflict', None):
                self._save(project, lane)
            reasons = _lane_holds(project, lane, inventory, holds)
            if lane.get('unapproved_merge_seen'):
                reasons.append('reconcile-observed-external-merge')
            if lane.get('grant_hold'):
                reasons.append(lane['grant_hold']['reason'])
            drafts = [view['draft'] for view in views if 'draft' in view]
            if drafts and not lane.get('identity_conflict'):
                lane['draft'] = any(drafts)
                if lane['draft'] and lane['state'] == 'human-review':
                    self._invalidate(lane)
                    lane.update(
                        state='awaiting-review', owner=req['host'], event=req['event'], wake=req['wake']
                    )
                self._save(project, lane)
            if (
                lane.get('draft')
                and not lane.get('local_candidate')
                and lane['state'] in {'awaiting-review', 'review-reserved'}
            ):
                reasons.append('draft-awaiting-publication')
            if lane.get('identity_conflict'):
                reasons.append('pr-branch-custody-conflict')
            builder = lane['state'] == 'selected'
            if not reasons and (builder or pool_free and lane['state'] == 'review-reserved'):
                saved = self._reserved_candidate(project, lane['number'], lane['state'])
                changed = saved['snapshot_digest'] != source['digest']
                if lane.get('dispatch_operation') or lane.get('dispatch_session'):
                    if not builder and not changed:
                        current = self._current_candidate(
                            project, lane, snapshot, config, facts, groups[lane['number']]
                        )
                        changed = current != saved
                    if changed:
                        reasons.append('reconcile-prepared-source-change')
                elif changed or pool_free:
                    candidate = self._current_candidate(
                        project, lane, snapshot, config, facts, groups[lane['number']], winner if builder else None
                    )
                    if candidate is None:
                        reasons.append('continuation-branch-changed')
                    elif pool_free and not move_slot(lane, ranked_assignment(candidate)['pool']):
                        reasons.append('pool-capacity')
                    elif candidate != saved:
                        self._save_candidate(project, lane, candidate)
                        if pool_free:
                            groups[lane['number']] = set(ranked_assignment(candidate)['group'])
            eligible[lane['number']] = not reasons
            reservation = lane.get('prior') if lane['state'] == 'uncertain' else lane['state']
            if reservation in {
                'selected',
                'review-reserved',
                'awaiting-review',
                'rework',
            } and reasons != lane.get('eligibility_holds', []):
                lane['eligibility_holds'] = reasons
                self._save(project, lane)
            aliases = sorted(_identities(lane, graph) - {lane['number']})
            if aliases != lane.get('aliases', []):
                lane['aliases'] = aliases
                self._save(project, lane)
            if pr is None and linked:
                pr = {**linked, 'kind': 'pull-request'}
                if linked['source_revision'] != lane['head']:
                    # The issue-side link carries no current base revision. Require a full PR readback.
                    pr['base_revision'] = None
            if (
                lane.get('identity_conflict')
                or not pr
                or pr['kind'] != 'pull-request'
                or lane['state'] in {'closed', 'merged', 'externally-merged'}
            ):
                continue
            changed = (
                lane['head'] != pr['source_revision']
                or pr.get('base_revision') is not None
                and lane.get('base') != pr['base_revision']
            )
            if pr['merged']:
                decision = (
                    self.records.get_decision(lane['decision_id']) if lane.get('decision_id') else None
                )
                if (
                    changed
                    or not decision
                    or not owner_answered(decision)
                    or not accepted(decision['answer'])
                ):
                    lane['unapproved_merge_seen'] = req['event']
                    self._save(project, lane)
            if changed or pr['state'] != 'OPEN' or pr.get('draft') is True:
                if lane['state'] == 'human-review' and not (
                    pr['merged'] and not changed and not lane.get('unapproved_merge_seen')
                ):
                    self._invalidate(lane)
                    lane.update(
                        state='awaiting-review' if pr['state'] == 'OPEN' else 'blocked', owner=req['host']
                    )
                lane.update(
                    head=pr['source_revision'],
                    base=pr.get('base_revision', lane.get('base')),
                    event=req['event'],
                    wake=req['wake'],
                )
                self._save(project, lane)
        selected = []
        # Already accepted return obligations take precedence over new starts. Among returns use
        # project selection order, current priority and size, then the original item number.
        order = config['backlog.selection_order']['value']
        ranks = {
            fact['reference']['number']: (order.index(fact['bucket']), fact['priority'], fact['size'])
            for fact in facts
            if fact['bucket'] in order and fact['priority'] is not None and fact['size'] is not None
        }

        def return_rank(lane):
            return min(
                (ranks[n] for n in (lane['number'], lane.get('pr')) if n in ranks),
                default=(len(order), 0, 0),
            ) + (lane['number'],)

        for lane in sorted(lanes, key=return_rank):
            if not free:
                break
            if (
                eligible[lane['number']]
                and lane['state'] in {'awaiting-review', 'rework'}
                and not lane.get('unapproved_merge_seen')
                and not (
                    lane['state'] == 'awaiting-review'
                    and lane.get('pr')
                    and not lane.get('base')
                    and not lane.get('local_candidate')
                )
                and lane['grant'] == grant['grant_id']
                and lane['capability'] not in pending
            ):
                pool = lane.get('pool')
                if pool_free or lane['state'] == 'rework':
                    candidate = self._current_candidate(
                        project, lane, snapshot, config, facts, groups[lane['number']]
                    )
                    if candidate is None:
                        continue
                    if pool_free:
                        placement = ranked_assignment(candidate)
                        pool = placement['pool']
                        if pool_full(pool) or held_members.intersection(placement['group']):
                            continue
                    # Retain the current review selection, not the old builder's placement.
                    self._save_candidate(project, lane, candidate)
                    if pool_free:
                        groups[lane['number']] = set(placement['group'])
                lane.update(
                    state='review-reserved' if lane['state'] == 'awaiting-review' else 'selected',
                    eligibility_holds=[],
                    owner=req['host'],
                    wake=req['wake'],
                    event=req['event'],
                )
                if pool:
                    lane['pool'] = pool
                self._save(project, lane)
                selected.append(lane['number'])
                pool_slots.append(pool)
                free -= 1
        numbers = {n for lane in lanes for n in _identities(lane, graph)}
        for lane in lanes:
            if lane['state'] not in {'closed', 'merged', 'externally-merged'}:
                held_members.update(groups[lane['number']])
        branches = {
            lane['branch']
            for lane in lanes
            if lane['state'] not in {'closed', 'merged', 'externally-merged'}
        }
        branches.update(
            r[0]
            for r in self.db.execute(
                "SELECT branch_ref FROM dispatch_reservations " "WHERE project=? AND state='held'",
                (project,),
            )
        )
        unknown_custody = 'legacy-unmapped' in branches
        for fact in facts:
            if (
                fact['reference']['number'] in numbers
                or f"{fact['reference']['kind']}:{fact['reference']['number']}" in held_members
                or capabilities.get(str(fact['reference']['number']), capability) in pending
            ):
                fact['ownership'] = 'owned'
        while True:
            result = (
                select(snapshot, config, facts)
                if snapshot is not None
                else {'candidate': None, 'held': []}
            )
            candidate = result['candidate']
            if candidate is None or not free or unknown_custody:
                break
            number = candidate['number']
            fact = next(f for f in facts if f['reference']['number'] == number)
            fact['ownership'] = 'owned'
            if (
                'refs/heads/' + candidate['branch'] in branches
                or candidate['branch_repository'] != project
                or candidate['kind'] == 'pull-request'
                and next(i for i in source['items'] if i['number'] == number)['state'] != 'OPEN'
            ):
                continue
            validate_candidate(candidate, snapshot, config=config)
            ranked=candidate['selection'].get('ranking')
            if ranked is not None:
                placement=ranked[candidate['kind']+':'+str(number)]
                pool=placement['pool']
                if pool_slots.count(pool)+pool_slots.count(None)>=min(pool_free[pool], placement['free']):
                    continue
                pool_slots.append(pool)
            branches.add('refs/heads/' + candidate['branch'])
            aliases = _identities({'number': number}, graph) - {number}
            for related in facts:
                ref = related['reference']
                if ref['number'] in aliases or (
                    ranked is not None and f"{ref['kind']}:{ref['number']}" in placement['group']
                ):
                    related['ownership'] = 'owned'
            lane = {
                'number': number,
                'aliases': sorted(aliases),
                'kind': candidate['kind'],
                'branch': 'refs/heads/' + candidate['branch'],
                'grant': grant['grant_id'],
                'candidate_id': candidate['candidate_id'],
                'state': 'selected',
                'owner': req['host'],
                'session': None,
                'builders': [],
                'pr': number if candidate['kind'] == 'pull-request' else None,
                'head': candidate['source_revision'] if candidate['kind'] == 'pull-request' else None,
                'base': inventory[number].get('base_revision'),
                'draft': inventory[number].get('draft'),
                'capability': capabilities.get(str(number), capability),
                'wake': req['wake'],
                'event': req['event'],
            }
            if ranked is not None:
                lane['pool']=pool
            previous = self.db.execute(
                'SELECT 1 FROM delivery_lanes WHERE project=? AND number=?', (project, number)
            ).fetchone()
            if previous:
                raise Conflict('tracked item is already on this board')
            self.db.execute(
                'INSERT INTO delivery_lanes VALUES(?,?,?,?)',
                (project, number, _payload(lane), _payload(candidate)),
            )
            selected.append(number)
            free -= 1
        scan = {
            'event': req['event'],
            'owner': req['host'],
            'wake': req['wake'],
            'custody_epoch': json.loads(self._board(project)['scan']).get('custody_epoch'),
            'occupied': occupied,
            'held': [h for h in result['held'] if h['reference']['number'] not in selected],
            'coverage': coverage,
            'window': source['references'],
            'source_digest': source['digest'],
            'cap': cap,
            'unknown_custody': unknown_custody,
            'capability_holds': sorted(pending),
            'grant_holds': {
                str(lane['number']): lane['grant_hold'] for lane in lanes if lane.get('grant_hold')
            },
        }
        if pool_free and snapshot is not None:
            scan['observed_at'] = snapshot['observed_at']
        self.db.execute('UPDATE delivery_boards SET scan=? WHERE project=?', (_payload(scan), project))
        return {
            'selected': selected,
            'held': scan['held'],
            'wake': req['wake'],
            'capability_holds': scan['capability_holds'],
            'disposition': (
                'selected' if selected else ('at-capacity' if not free else 'waiting-for-wake')
            ),
        }

    def _clear_capability(self, project, req):
        _fields(
            req,
            [
                'project',
                'host',
                'revision',
                'event',
                'wake',
                'capability',
                'evidence',
                'previous_evidence',
            ],
        )
        capability = _text(req['capability'], 'capability')
        prior = self._prerequisites(project).get(capability)
        evidence = _text(req['evidence'], 'fresh capability readback')
        if not prior or prior['evidence'] != req['previous_evidence'] or evidence == prior['evidence']:
            raise Conflict('recovery requires changed capability evidence for the original prerequisite')
        self.db.execute(
            'DELETE FROM delivery_prerequisites WHERE project=? AND capability=?', (project, capability)
        )
        for lane in self._lanes(project):
            if lane['state'] == 'provisioning-blocked' and lane['capability'] == capability:
                # Native creation was positively ruled out when blocked. Re-select against fresh
                # source and grant rather than immediately retrying a historic reservation.
                if (
                    lane['blocked_from'] == 'selected'
                    and not lane['builders']
                    and not lane.get('watch_ref')
                ):
                    self.db.execute(
                        'DELETE FROM delivery_lanes WHERE project=? AND number=?',
                        (project, lane['number']),
                    )
                else:
                    lane.update(
                        state='rework' if lane['blocked_from'] == 'selected' else 'awaiting-review',
                        owner=req['host'],
                        wake=req['wake'],
                        event=req['event'],
                    )
                    self._save(project, lane)
        return {'recovered': capability, 'wake': req['wake']}

    def _settled(self, project, lane, receipt):
        _text(receipt, 'native custody readback')
        if lane.get('dispatch_operation'):
            operation = self.records.get_operation(lane['dispatch_operation'])
            if operation['state'] in {'prepared', 'in_flight', 'unknown'}:
                raise Conflict('reconcile the original journal operation before changing slot custody')
        if self.db.execute(
            "SELECT 1 FROM dispatch_reservations WHERE project=? AND state='held' "
            "AND (branch_ref=? OR session_id=?)",
            (project, lane['branch'], lane['session']),
        ).fetchone():
            raise Conflict('settle the actual journal reservation and its operations first')
        lane.pop('review_binding', None)

    def _start(self, project, lane, req, obs, *, existing=False):
        scan = json.loads(self._board(project)['scan'])
        cap = scan['cap']
        if not existing:
            grant = self._grant(project)
            cap = grant['payload']['builder_cap']
            if (
                lane.get('identity_conflict')
                or lane.get('unapproved_merge_seen')
                or lane.get('eligibility_holds')
                or lane['grant'] != grant['grant_id']
                or lane['capability'] in self._prerequisites(project)
            ):
                raise Conflict('work requires its current grant and provisioned capability')
        session = _text(obs['session'], 'native worker identity')
        if lane.get('dispatch_session') and lane['dispatch_session'] != session:
            raise Conflict('native receipt belongs to a different reserved session')
        if (
            lane.get('dispatch_operation')
            and self.records.get_operation(lane['dispatch_operation'])['state'] != 'confirmed'
        ):
            raise Conflict('native start requires confirmed original dispatch')
        lanes = self._lanes(project)
        if any(
            r['number'] != lane['number']
            and session in (r['session'], r.get('dispatch_session'))
            and r['state'] in CHARGED
            for r in lanes
        ):
            raise Conflict('worker already occupies a different lane')
        writer = self.db.execute(
            "SELECT project,branch_ref,payload FROM dispatch_reservations WHERE session_id=? AND state='held'",
            (session,),
        ).fetchone()
        if writer and (
            writer['project'] != project
            or writer['branch_ref'] != lane['branch']
            or json.loads(writer['payload']).get('candidate_id') != lane['candidate_id']
        ):
            raise Conflict('session belongs to another admitted writer')
        reviewer = lane['state'] == 'review-reserved'
        if reviewer and session in lane['builders']:
            raise Conflict('a builder cannot independently review their own work')
        _text(obs['native_ref'], 'verified native assignment readback')
        generation = lane.get('assignment_generation', 0) + 1
        lane.update(
            state='reviewing' if reviewer else 'running',
            session=session,
            owner=session,
            assignment_generation=generation,
            assignment={'session': session, 'generation': generation, 'native_ref': obs['native_ref']},
        )
        if not reviewer and session not in lane['builders']:
            lane['builders'].append(session)
        scan = json.loads(self._board(project)['scan'])
        if (
            self._capacity(
                project, [lane if r['number'] == lane['number'] else r for r in lanes], scan['occupied']
            )
            > cap
        ):
            raise Conflict('starting this session exceeds the confirmed project cap')

    def _observe(self, project, req):
        _fields(req, ['project', 'host', 'event', 'revision', 'wake', 'number', 'observation'])
        number = _number(req['number'])
        rows = self._lanes(project)
        lane = next((row for row in rows if row['number'] == number), None)
        if lane is None:
            raise Conflict('unknown delivery lane')
        obs = req['observation']
        if type(obs) is not dict:
            raise RecordError('delivery requires a typed observation')
        obs = obs.copy()
        kind = obs['kind']
        state = lane['state']
        if lane.get('cycle') and obs.pop('cycle', None) != lane['cycle']:
            raise Conflict('observation must belong to the current reopened issue cycle')
        if state in {'running', 'reviewing'} or (state == 'uncertain' and lane.get('assignment')):
            if obs.pop('assignment', None) != lane.get('assignment'):
                raise Conflict('return or reconciliation belongs to a different native assignment')
        if kind in {'changed-head', 'changed-base'}:
            if obs.pop('previous', None) != {'head': lane.get('head'), 'base': lane.get('base')}:
                raise Conflict('PR update must name the previously observed base and head')
        result = {}
        if lane.get('unapproved_merge_seen') and kind in {
            'closed-without-merge',
            'reopen-issue',
            'review-ready',
            'clarify-answer',
            'merged',
        }:
            raise Conflict(
                'reconcile the observed external merge before recording a conflicting disposition'
            )
        if kind == 'settled-old-grant' and state in {'selected', 'review-reserved'}:
            _fields(obs, ['kind', 'previous_grant', 'current_grant', 'not_started_ref'])
            grant = self._grant(project)
            if (
                obs['previous_grant'] != lane['grant']
                or obs['current_grant'] != grant['grant_id']
                or lane['grant'] == grant['grant_id']
            ):
                raise Conflict('reconcile the displaced grant against current owner authority')
            if (
                lane.get('dispatch_operation')
                and self.records.get_operation(lane['dispatch_operation'])['state'] != 'failed'
            ):
                raise Conflict('resolve the prior grant operation before releasing the reservation')
            self._settled(project, lane, obs['not_started_ref'])
            lane.update(
                state='rework' if state == 'selected' else 'awaiting-review',
                owner=req['host'],
                nonlaunch_ref=obs['not_started_ref'],
            )
        elif kind == 'started' and state in {'selected', 'review-reserved'}:
            _fields(obs, ['kind', 'session', 'native_ref'], ['grant'])
            if lane.get('grant_epoch') and obs.get('grant') != lane['grant']:
                raise Conflict('native assignment must identify the renewed grant')
            self._start(project, lane, req, obs)
        elif kind == 'uncertain' and state in CHARGED - {'uncertain'}:
            _fields(obs, ['kind', 'operation'])
            lane.update(
                state='uncertain', prior=state, operation=_text(obs['operation'], 'original operation')
            )
        elif kind == 'reconciled' and state == 'uncertain':
            _fields(obs, ['kind', 'operation', 'readback', 'disposition'], ['session'])
            if obs['operation'] != lane['operation']:
                raise Conflict('reconcile the original native operation')
            _text(obs['readback'], 'native reconciliation readback')
            prior = lane['prior']
            if obs['disposition'] == 'not-started' and prior in {'selected', 'review-reserved'}:
                if (
                    lane.get('dispatch_operation')
                    and self.records.get_operation(lane['dispatch_operation'])['state'] != 'failed'
                ):
                    raise Conflict(
                        'retire a prepared reservation only after confirmed failure and native nonlaunch'
                    )
                self._settled(project, lane, obs['readback'])
                lane['state'] = prior
                lane.pop('dispatch_operation', None)
                lane.pop('dispatch_session', None)
            elif obs['disposition'] == 'running' and prior in {'selected', 'review-reserved'}:
                lane['state'] = prior
                self._start(
                    project,
                    lane,
                    req,
                    {'session': obs['session'], 'native_ref': obs['readback']},
                    existing=True,
                )
            elif (
                obs['disposition'] == 'running'
                and prior in {'running', 'reviewing'}
                and obs.get('session') == lane['session']
            ):
                lane['state'] = prior
            elif obs['disposition'] == 'stopped' and prior in {'running', 'reviewing'}:
                self._settled(project, lane, obs['readback'])
                lane.update(
                    state='blocked',
                    session=None,
                    owner=req['host'],
                    reason='stopped after uncertain operation',
                )
            else:
                raise Conflict('reconciliation must prove the original operation outcome')
            del lane['operation'], lane['prior']
        elif kind == 'provisioning-blocked' and state in {'selected', 'review-reserved'}:
            _fields(obs, ['kind', 'capability', 'evidence', 'setup_ref', 'not_started_ref'], ['siblings'])
            if obs['capability'] != lane['capability']:
                raise Conflict('blocked capability differs from the selected host capability')
            self._settled(project, lane, obs['not_started_ref'])
            data = {name: _text(obs[name], name) for name in ('evidence', 'setup_ref')}
            prior = self._prerequisites(project).get(lane['capability'])
            if prior and prior['setup_ref'] != data['setup_ref']:
                raise Conflict('reconcile the current prerequisite before changing its evidence')
            self.db.execute(
                'INSERT OR IGNORE INTO delivery_prerequisites VALUES(?,?,?)',
                (project, lane['capability'], _payload(data)),
            )
            siblings = obs.get('siblings', [])
            if type(siblings) is not list:
                raise RecordError('related nonlaunch receipts must be a list')
            blocked = {number}
            for proof in siblings:
                _fields(proof, ['number', 'not_started_ref'])
                sibling_number = _number(proof['number'])
                sibling = next((r for r in rows if r['number'] == sibling_number), None)
                if (
                    sibling_number in blocked
                    or not sibling
                    or sibling['capability'] != lane['capability']
                    or sibling['state'] not in {'selected', 'review-reserved'}
                ):
                    raise Conflict(
                        'nonlaunch readback must identify another reservation for this capability'
                    )
                self._settled(project, sibling, proof['not_started_ref'])
                sibling.update(
                    blocked_from=sibling['state'],
                    state='provisioning-blocked',
                    event=req['event'],
                    wake=req['wake'],
                    owner=req['host'],
                    not_started_ref=_text(proof['not_started_ref'], 'sibling nonlaunch proof'),
                )
                sibling.pop('dispatch_session', None)
                sibling.pop('dispatch_operation', None)
                self._save(project, sibling)
                blocked.add(sibling_number)
            lane['not_started_ref'] = obs['not_started_ref']
            lane.update(state='provisioning-blocked', blocked_from=state, owner=req['host'])
            if prior is None:
                result['new_prerequisite'] = {'capability': lane['capability'], **data}
        elif kind == 'local-candidate' and state == 'running':
            _fields(obs, ['kind', 'head', 'base', 'candidate_ref', 'stopped_ref'])
            self._settled(project, lane, obs['stopped_ref'])
            lane.update(
                state='awaiting-review',
                local_candidate={
                    'ref': _text(obs['candidate_ref'], 'candidate'),
                    'head': _sha(obs['head']),
                    'base': _sha(obs['base']),
                },
                session=None,
                owner=req['host'],
            )
        elif kind == 'prepublication-reviewed' and state == 'reviewing' and lane.get('local_candidate'):
            _fields(obs, ['kind', 'head', 'base', 'reviewer', 'review_ref', 'stopped_ref'])
            self._settled(project, lane, obs['stopped_ref'])
            if (
                not isinstance(lane['local_candidate'], dict)
                or obs['head'] != lane['local_candidate']['head']
                or obs['base'] != lane['local_candidate']['base']
                or obs['reviewer'] != lane['session']
                or obs['reviewer'] in lane['builders']
            ):
                raise Conflict(
                    'prepublication review needs an independent review of the local base and head'
                )
            lane.update(
                state='publication',
                prepublication_review=_text(obs['review_ref'], 'review'),
                session=None,
                owner=req['host'],
            )
        elif kind == 'published' and state in {'running', 'publication'}:
            _fields(
                obs,
                [
                    'kind',
                    'pr',
                    'head',
                    'base',
                    'stopped_ref',
                    'watch_ref',
                    'head_repository',
                    'head_branch',
                ],
                ['draft'],
            )
            if 'draft' in obs and type(obs['draft']) is not bool:
                raise RecordError('publication draft readback must be boolean')
            if not _matches_branch(project, lane, obs['head_repository'], obs['head_branch']):
                raise Conflict('published PR head repository and branch must match the assigned branch')
            self._settled(project, lane, obs['stopped_ref'])
            if state == 'publication' and (
                not isinstance(lane['local_candidate'], dict)
                or obs['head'] != lane['local_candidate']['head']
                or obs.get('base') != lane['local_candidate']['base']
            ):
                raise Conflict('publish the independently reviewed base and candidate')
            lane.pop('local_candidate', None)
            pr = _number(obs['pr'])
            if (
                pr in lane.get('retired_prs', [])
                or lane.get('pr') not in (None, pr)
                or (lane['kind'] == 'issue' and pr == number)
                or any(r['number'] != number and pr in (r['number'], r['pr']) for r in rows)
            ):
                raise Conflict('published PR identity conflicts with an existing assignment')
            lane.update(
                state='awaiting-review',
                pr=pr,
                head=_sha(obs['head']),
                base=_sha(obs['base']),
                draft=lane.get('draft', False) or obs.get('draft', False),
                session=None,
                owner=req['host'],
                watch_ref=_text(obs['watch_ref'], 'registered PR watch'),
                head_repository=project,
                head_branch=lane['branch'],
            )
        elif kind == 'review-ready' and state == 'reviewing' and not lane.get('local_candidate'):
            if (
                lane.get('unapproved_merge_seen')
                or lane.get('draft')
                or lane['grant'] != self._grant(project)['grant_id']
            ):
                raise Conflict('review packet requires a ready PR and current scoped grant')
            _fields(obs, ['kind', 'packet', 'stopped_ref'])
            self._settled(project, lane, obs['stopped_ref'])
            config, _, _ = policy(self.records, project, current=True)
            packet = _packet(obs['packet'], project, lane, config['project.required_checks']['value'])
            self._open_human_decision(project, lane, packet, req['event'])
        elif kind == 'clarify-answer' and state == 'human-review':
            _fields(obs, ['kind', 'decision_id', 'packet_digest', 'head', 'base', 'host_ref'])
            previous = self.records.get_decision(lane['decision_id'])
            if (
                obs['decision_id'] != lane['decision_id']
                or not owner_answered(previous)
                or valid_merge_answer(previous['answer'])
                or obs['packet_digest'] != digest(lane['packet'])
                or previous['payload'].get('packet_digest') != obs['packet_digest']
                or obs['head'] != lane['head']
                or obs['base'] != lane['base']
            ):
                raise Conflict(
                    'clarify only an unrecognized historical owner answer to the same verified packet'
                )
            self._open_human_decision(
                project,
                lane,
                lane['packet'],
                req['event'],
                clarifies=previous['decision_id'],
                host_ref=_text(obs['host_ref'], 'current PR readback'),
            )
        elif kind == 'owner-return' and state == 'human-review':
            _fields(obs, ['kind', 'head', 'base', 'disposition'])
            decision = self.records.get_decision(lane['decision_id'])
            answer = decision.get('answer')
            if (
                not owner_answered(decision)
                or not valid_merge_answer(answer)
                or answer['accept'] is not False
                or obs['head'] != lane['head']
                or obs['base'] != lane['base']
                or obs['disposition'] not in {'parked', 'rework'}
                or answer.get('disposition', 'parked') != obs['disposition']
            ):
                raise Conflict('send-back needs an actual matching owner answer for this revision')
            lane['owner_return'] = lane['decision_id']
            self._invalidate(lane)
            lane.update(state=obs['disposition'], owner=req['host'], resume_review=False)
        elif (
            kind == 'closed-without-merge'
            and lane.get('pr')
            and state not in {'closed', 'merged', 'externally-merged'}
        ):
            _fields(obs, ['kind', 'pr', 'head', 'base', 'closed_ref'], ['stopped_ref'])
            if state == 'uncertain':
                raise Conflict('reconcile the original operation before reporting closure')
            if state in CHARGED:
                self._settled(project, lane, obs.get('stopped_ref'))
            if obs['pr'] != lane['pr'] or obs['head'] != lane['head'] or obs['base'] != lane.get('base'):
                raise Conflict('closure must refer to the observed PR and base and head')
            if state == 'human-review':
                lane['closed_decision_id'] = lane['decision_id']
                self._invalidate(lane)
            lane.update(
                state='closed',
                owner=req['host'],
                session=None,
                closed_ref=_text(obs['closed_ref'], 'observed closure without merge'),
            )
        elif kind == 'reopen-issue' and state == 'closed' and lane['kind'] == 'issue':
            _fields(obs, ['kind', 'pr', 'closed_ref', 'grant', 'issue_ref', 'authorization_ref'])
            grant = self._grant(project)
            scope = grant['payload']['references']
            if (
                obs['pr'] != lane['pr']
                or obs['closed_ref'] != lane['closed_ref']
                or obs['grant'] != grant['grant_id']
                or scope is not None
                and {'kind': 'issue', 'number': number} not in scope
            ):
                raise Conflict(
                    'reopen requires the original closure and current authority covering the issue'
                )
            evidence = _text(obs['issue_ref'], 'native open issue readback')
            authority = _text(obs['authorization_ref'], 'authorized continuation')
            archive_id = 'delivery.cycle.' + digest([project, number, req['event']])
            task = self.records._system_task('delivery', 'delivery-review')
            self.db.execute(
                "INSERT INTO events(event_id,task_id,generation,actor,kind,payload,created_at)"
                " VALUES(?,?,1,?,'delivery.closed-cycle',?,?)",
                (archive_id, task, self.records.get_task(task)['owner'], _payload(lane), _now()),
            )
            for key in (
                'closed_ref',
                'closed_decision_id',
                'owner_return',
                'watch_ref',
                'head_repository',
                'head_branch',
                'grant_hold',
                'identity_conflict',
                'prepublication_review',
                'local_candidate',
            ):
                lane.pop(key, None)
            retired = sorted(set(lane.get('retired_prs', [])) | {lane['pr']})
            lane.update(
                state='rework',
                owner=req['host'],
                cycle=req['event'],
                prior_cycle=archive_id,
                issue_ref=evidence,
                authorization_ref=authority,
                grant=grant['grant_id'],
                grant_epoch=grant['grant_id'],
                pr=None,
                head=None,
                base=None,
                draft=False,
                retired_prs=retired,
                aliases=sorted(set(lane.get('aliases', [])) | set(retired)),
            )
        elif (
            kind == 'external-merge'
            and lane.get('pr')
            and state not in {'merged', 'closed', 'externally-merged', 'uncertain'}
        ):
            _fields(obs, ['kind', 'pr', 'head', 'base', 'merge_ref', 'merge_commit'], ['stopped_ref'])
            if state in CHARGED:
                self._settled(project, lane, obs.get('stopped_ref'))
            if obs['pr'] != lane['pr'] or obs['head'] != lane['head'] or obs['base'] != lane.get('base'):
                raise Conflict('external merge readback differs from the tracked PR and revisions')
            if state == 'human-review':
                decision = self.records.get_decision(lane['decision_id'])
                if owner_answered(decision) and accepted(decision['answer']):
                    raise Conflict('record the matching authorized merge through its owner decision')
                lane['prior_decision_id'] = lane['decision_id']
                self._invalidate(lane)
            lane.update(
                state='externally-merged',
                approval='no-matching-owner-approval',
                owner=req['host'],
                session=None,
                merge_ref=_text(obs['merge_ref'], 'native merge receipt'),
                merge_commit=_sha(obs['merge_commit']),
            )
        elif kind == 'merged' and state == 'human-review':
            _fields(obs, ['kind', 'pr', 'approved_head', 'approved_base', 'merge_ref', 'merge_commit'])
            decision = self.records.get_decision(lane['decision_id'])
            if (
                not owner_answered(decision)
                or not accepted(decision['answer'])
                or any(
                    decision['payload'].get(k) != v
                    for k, v in {
                        'kind': 'delivery.human-merge',
                        'project': project,
                        'pr': lane['pr'],
                        'head': lane['head'],
                        'base': lane['base'],
                        'packet_digest': digest(lane['packet']),
                    }.items()
                )
                or obs['pr'] != lane['pr']
                or obs['approved_head'] != lane['head']
                or obs['approved_base'] != lane['base']
            ):
                raise Conflict('recorded merge needs explicit owner approval for this packet and head')
            lane.update(
                state='merged',
                owner=req['host'],
                merge_ref=_text(obs['merge_ref'], 'observed merge'),
                merge_commit=_sha(obs['merge_commit']),
            )
        elif kind in {'changed-head', 'changed-base', 'checks-changed', 'findings'} and state in {
            'awaiting-review',
            'review-reserved',
            'reviewing',
            'human-review',
        }:
            _fields(obs, ['kind', 'head', 'reason', 'evidence'], ['stopped_ref', 'base'])
            if state in CHARGED:
                self._settled(project, lane, obs.get('stopped_ref'))
            if kind == 'changed-head' and 'base' not in obs:
                raise Conflict('changed head requires fresh readback of the current base as well')
            new_head = _sha(obs['head'])
            if (kind == 'changed-head') == (new_head == lane['head']):
                raise Conflict('observation must identify the actual current PR head')
            _text(obs['evidence'], 'updated PR or reviewer readback')
            new_base = _sha(obs['base']) if 'base' in obs else lane.get('base')
            if kind == 'changed-base' and new_base == lane.get('base'):
                raise Conflict('changed base must differ from the retained base')
            if kind not in {'changed-head', 'changed-base'} and new_base != lane.get('base'):
                raise Conflict('record the changed PR base before reporting checks or findings')
            lane['base'] = new_base
            if state == 'human-review':
                self._invalidate(lane)
            lane.update(
                head=new_head,
                state='awaiting-review' if kind in {'changed-head', 'changed-base'} else 'rework',
                reason=_text(obs['reason'], 'review reason'),
                session=None,
                owner=req['host'],
            )
        elif kind in {'blocked', 'parked'} and state in {
            'selected',
            'running',
            'awaiting-review',
            'review-reserved',
            'reviewing',
            'rework',
            'publication',
        }:
            _fields(obs, ['kind', 'reason', 'next_owner', 'settled_ref'])
            self._settled(project, lane, obs['settled_ref'])
            lane.update(
                state=kind,
                session=None,
                owner=_text(obs['next_owner'], 'next owner'),
                reason=_text(obs['reason'], 'hold reason'),
                resume_review=state in {'awaiting-review', 'review-reserved', 'reviewing'},
            )
        elif kind == 'unblocked' and state in {'blocked', 'parked'}:
            _fields(obs, ['kind', 'evidence', 'authorization_ref'])
            _text(obs['evidence'], 'changed hold evidence')
            _text(obs['authorization_ref'], 'authority for resumed work')
            lane.update(
                state='awaiting-review' if lane.get('resume_review') else 'rework',
                owner=req['host'],
                session=None,
            )
        else:
            raise Conflict('observation does not match the current delivery stage')
        if lane['state'] not in CHARGED:
            if lane.get('assignment'):
                lane['last_assignment'] = lane.pop('assignment')
            lane.pop('dispatch_operation', None)
            lane.pop('dispatch_session', None)
        lane.update(event=req['event'], wake=req['wake'])
        self._save(project, lane)
        return {'number': number, 'state': lane['state'], **result}

    def _open_human_decision(self, project, lane, packet, event, *, clarifies=None, host_ref=None):
        decision_id = 'delivery.merge.' + digest([project, lane['number'], lane['head'], event, packet])
        task_id = self.records._system_task('delivery', 'delivery-review')
        decision = {
            'kind': 'delivery.human-merge',
            'project': project,
            'pr': lane['pr'],
            'head': lane['head'],
            'base': lane['base'],
            'packet_digest': digest(packet),
            'question': packet['decision'],
            'generation': 1,
        }
        if clarifies:
            decision.update(clarifies=clarifies, clarification_ref=host_ref)
        self.db.execute(
            "INSERT INTO decisions(decision_id,revision,task_id,payload,state,created_at) "
            "VALUES(?,1,?,?,'pending',?)",
            (decision_id, task_id, _payload(decision), _now()),
        )
        lane.update(
            state='human-review', owner='owner', session=None, packet=packet, decision_id=decision_id
        )

    def _invalidate(self, lane):
        self.db.execute(
            "UPDATE decisions SET state='superseded' WHERE decision_id=? AND state='pending'",
            (lane.pop('decision_id'),),
        )
        del lane['packet']

    def _transfer(self, project, req):
        _fields(
            req,
            [
                'project',
                'host',
                'event',
                'revision',
                'wake',
                'successor',
                'authority_ref',
                'predecessor_settled_ref',
                'acceptance_ref',
                'verified_lane_events',
            ],
        )
        successor = _text(req['successor'], 'successor host')
        if successor == req['host']:
            raise Conflict('custody transfer requires a distinct successor')
        for key in ('authority_ref', 'predecessor_settled_ref', 'acceptance_ref'):
            _text(req[key], key)
        lanes = self._lanes(project)
        expected = {
            str(row['number']): row['event']
            for row in lanes
            if row['state'] not in {'closed', 'merged', 'externally-merged'}
        }
        if req['verified_lane_events'] != expected or any(row['state'] == 'uncertain' for row in lanes):
            raise Conflict('verify each retained lane and reconcile uncertain effects before succession')
        pending = self.db.execute(
            "SELECT 1 FROM operations o JOIN tasks t ON t.task_id=o.task_id "
            "WHERE lower(t.repository)=? AND o.state IN ('prepared','in_flight','unknown') LIMIT 1",
            (project,),
        ).fetchone()
        if pending:
            raise Conflict('unresolved external effects hold transfer')
        scan = json.loads(self._board(project)['scan'])
        scan.update(
            owner=successor,
            wake=req['wake'],
            transfer_event=req['event'],
            custody_epoch=req['event'],
            previous_host=req['host'],
            authority_ref=req['authority_ref'],
            settled_ref=req['predecessor_settled_ref'],
            acceptance_ref=req['acceptance_ref'],
        )
        self.db.execute(
            'UPDATE delivery_boards SET host=?,scan=? WHERE project=?',
            (successor, _payload(scan), project),
        )
        for lane in lanes:
            if lane['owner'] == req['host']:
                lane.update(owner=successor, wake=req['wake'])
                self._save(project, lane)
        return {'host': successor, 'wake': req['wake']}


def supervise_dispatch(records, operation, task, *, prepare, backlog_snapshot=None):
    """Charge a project board's existing slots on the normal prepare/admit route."""
    board = Delivery(records)
    project = task['repository'].lower()
    host = board._board(project)
    review = task['metadata']['execution_mode'] == 'read-only'
    lane_number = task['metadata'].get('delivery_lane')
    if not host:
        if review and lane_number is not None:
            from .conversation import effective_config
            if effective_config(records, project).get('ranking.home', {}).get('value'):
                raise Conflict('ranked review requires a reserved delivery lane')
        return
    scan = json.loads(host['scan'])
    config, _, _ = policy(records, project, current=True)
    custody = task['metadata'].get('delivery_custody')
    if scan.get('custody_epoch') or custody is not None:
        if custody != {'host': host['host'], 'epoch': scan.get('custody_epoch')}:
            raise Conflict('task lacks an assignment bound to the current project host and custody epoch')
    lanes = board._lanes(project)
    session = task['owner']
    candidate = task['metadata'].get('backlog', {}).get('candidate', {})
    if lane_number is None and candidate:
        lane_number = next(
            (r['number'] for r in lanes if r['candidate_id'] == candidate['candidate_id']),
            candidate['number'],
        )
    lane = next((r for r in lanes if r['number'] == lane_number), None)
    if lane_number is not None and lane is None:
        raise Conflict('dispatch references an unknown delivery lane')
    if lane is not None:
        if lane.get('cycle') and task['metadata'].get('delivery_cycle') != lane['cycle']:
            raise Conflict('task must bind the reopened issue cycle')
        if (
            lane.get('identity_conflict')
            or lane.get('unapproved_merge_seen')
            or lane.get('eligibility_holds')
        ):
            raise Conflict('delivery reservation needs a fresh eligible inventory')
        if lane.get('grant_epoch'):
            assignment_grant = task['metadata'].get('backlog', {}).get('grant_id') or task[
                'metadata'
            ].get('delivery_grant')
            if assignment_grant != lane['grant']:
                raise Conflict('assignment must explicitly bind to the renewed delivery grant')
        if lane['capability'] in board._prerequisites(project):
            raise Conflict('delivery host capability is held')
        grant = board._grant(project)
        if grant['grant_id'] != lane['grant']:
            raise Conflict('delivery lane grant changed')
        if task['metadata']['execution_mode'] == 'writer':
            if (
                not candidate
                or candidate['candidate_id'] != lane['candidate_id']
                or lane['state'] not in {'selected', 'running'}
            ):
                raise Conflict('writer does not own the selected delivery candidate')
        elif lane['state'] not in {'review-reserved', 'reviewing'} or session in lane['builders']:
            raise Conflict('review needs a reserved independent session')
        if lane.get('dispatch_operation') not in (None, operation['operation_id']) or lane[
            'session'
        ] not in (None, session):
            raise Conflict('a different delivery operation or session already owns this slot')
        if not prepare and (lane.get('dispatch_operation') != operation['operation_id']
                            or lane.get('dispatch_session') != session):
            raise Conflict('no corresponding delivery reservation')
        if any(
            other['number'] != lane['number']
            and session in (other['session'], other.get('dispatch_session'))
            and other['state'] in CHARGED
            for other in lanes
        ):
            raise Conflict('session is already reserved for another lane')
        lane.update(dispatch_session=session, dispatch_operation=operation['operation_id'])
        if review and (config.get('ranking.home', {}).get('value') or 'pool' in lane):
            if type(lane_number) is not int:
                raise Conflict('ranked review requires an integer delivery lane')
            board._check_ranked_review(project, lane, lanes, scan, task, config, backlog_snapshot, prepare)
        board._save(project, lane)
    elif review and session not in scan['occupied']:
        raise Conflict(
            'project host must account for this read-only worker in its census or reserve a review slot'
        )
    elif any(
        r['state'] in CHARGED
        and (
            r.get('dispatch_session') == session
            or r['session'] == session
            or r['branch'] == operation['request'].get('writer_branch', {}).get('ref')
        )
        for r in lanes
    ):
        raise Conflict('independent assignment overlaps a reserved delivery lane')
    from .backlog import _project_cap

    count = board._capacity(project, lanes, set(scan['occupied']) | {session})
    if count > _project_cap(records, project, config):
        raise Conflict('delivery builders and reviewers fill the project capacity')
