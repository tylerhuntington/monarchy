"""Owner-side entry points for opt-in ranking, board writes and native receipts."""
from datetime import datetime, timezone
import json
import sys
import re

from .backlog_selection import _content, _repo, _unique, _nonfinite
from .preferences import digest
from .ranking import analyze, confirmed_work, item_key, normalize, POOLS
from .ranker_github import GitHubRanking
from .ranker_queue import board, board_directives, refill
from .ranker_store import Store, instant
from .records import Conflict, RecordError, _identifier


def check_settings(settings):
    _identifier(settings['project'],'project')
    if type(settings.get('sessions')) is not dict or any(v not in POOLS for v in settings['sessions'].values()):
        raise RecordError('ranking needs an explicit native session to pool map')
    for key,default in [('validation_minutes',60),('refresh_hours',4)]:
        value=settings.get(key,default)
        if type(value) is not int or value<1:
            raise RecordError('invalid validation or refresh interval')
    for group in ('finish','size'):
        if any(type(v) is not int or not 0<=v<=100 for v in settings.get(group,{}).values()):
            raise RecordError('invalid scoring policy')
    if settings.get('groups_anchor','created_at')!='created_at':
        raise RecordError('group anchor requires filing order')
    if settings.get('likely_done',{}).get('sweep_types',['verify_close'])!=['verify_close']:
        raise RecordError('only verification tasks can enter a sweep')
    history=settings.get('acceptance_history',{})
    if history.get('deployed_scope',['body_acceptance_section','comments_after_latest_merge'])!=[
            'body_acceptance_section','comments_after_latest_merge']:
        raise RecordError('unsupported deployment evidence scope')
    fail_closed={'unverified_verify_close_scored_as':'deployed_acceptance','sweep_is_verification':True}
    if history.get('fail_closed',fail_closed)!=fail_closed:
        raise RecordError('verification requires fail-closed scoring and placement')
    if type(settings.get('retired_rules',[])) is not list or not all(
            isinstance(rule,str) and rule.strip() for rule in settings.get('retired_rules',[])):
        raise RecordError('retired rules must be explicit rule names')
    if history.get('read',{'comments':'all','timeline':['ReopenedEvent','ClosedEvent']})!={
            'comments':'all','timeline':['ReopenedEvent','ClosedEvent']}:
        raise RecordError('full acceptance history is required')
    if history.get('order',['blocked','finish_remaining','deployed_acceptance','reopened_other','verify_close'])!=[
            'blocked','finish_remaining','deployed_acceptance','reopened_other','verify_close']:
        raise RecordError('unsupported acceptance order')


def inputs(store):
    settings=store.read('ranking.json')
    check_settings(settings)
    repo=_repo(settings['repository'])
    if settings['source']=='github':
        source,registry=GitHubRanking().read(repo,settings)
    elif settings['source']=='snapshot':
        source,registry=store.read('snapshot.json'),store.read('team-registry.json')
    else:
        raise RecordError('unknown ranking source')
    if _repo(source['repository'])!=repo:
        raise Conflict('ranker repository differs from configured repository')
    return settings,source,registry


def reviewed_batches(store):
    """Bind owner dispositions to the exact immutable proposal the owner saw."""
    approvals=store.read('approvals.json') if store.path('approvals.json').exists() else {}
    reviewed={}
    for ident,receipt in approvals.items():
        _identifier(ident,'approval')
        _identifier(receipt['owner_receipt'],'owner_receipt')
        run=receipt['run']
        if not re.fullmatch('[a-f0-9]{64}',run):
            raise RecordError('invalid proposal run')
        prior=store.read('run-'+run+'.json')
        if digest(prior)!=run or receipt['kind'] not in ('verified_done','staging_acceptance'):
            raise Conflict('approval source changed')
        batches=prior['batches'][receipt['kind']]
        index=receipt['batch']
        if type(index) is not int or not 1<=index<=len(batches):
            raise Conflict('unknown proposal batch')
        batch=batches[index-1]
        if digest(batch)!=receipt['batch_digest']:
            raise Conflict('approval batch digest changed')
        approved=set(receipt['approved'])
        struck=set(receipt['struck'])
        if approved & struck or approved | struck != {r['item'] for r in batch}:
            raise Conflict('approval requires a disposition for every reviewed proposal')
        reviewed[ident]=(receipt['kind'],{r['item']:(r,r['item'] in approved) for r in batch})
    return reviewed


class StaleRankingSource(Conflict):
    """A receipt can be acknowledged while refill awaits fresh source."""


def completed_pools(attempts, project):
    """Stable across receipt order, heartbeats and retries of a completed run."""
    finished = {pool: [] for pool in POOLS}
    for attempt in attempts:
        if attempt['project'] == project and attempt['accepted'] and attempt['terminal']:
            finished[attempt['pool']].append(
                [attempt[key] for key in ('origin', 'environment', 'thread', 'run')]
            )
    return {pool: digest(sorted(runs)) for pool, runs in finished.items() if runs}


def report(store, *, at=None,pool=None,save=False,window=None,config=None):
    settings,source,registry=inputs(store)
    if config is not None:
        if config.get('ranking.home',{}).get('value')!=str(store.root):
            raise Conflict('ranker directory differs from its project pin')
        if 'ranking.queue_hold.mode' in config:
            settings['queue_hold']=dict(settings.get('queue_hold',{}),mode=config['ranking.queue_hold.mode']['value'])
        settings['required_checks']=sorted(set(settings.get('required_checks',[])) |
                                           set(config['project.required_checks']['value']))
    now=instant(at) if at and settings['source']=='snapshot' else datetime.now(timezone.utc)
    lanes=store.lanes()['attempts']
    verdicts=store.read('verdicts.json')
    for _,batch in reviewed_batches(store).values():
        for row,approved in batch.values():
            if not approved:
                verdict = verdicts.get(row['digest'], {})
                remaining = verdict.get('remaining')
                if not (verdict.get('result') == 'verified-not-done'
                        and confirmed_work(verdict, 'finish-remaining', now)
                        and isinstance(remaining, list) and remaining
                        and all(isinstance(note, str) and note.strip() for note in remaining)):
                    verdict = {'result': 'close-declined'}
                verdicts[row['digest']] = verdict | {
                    'remaining': ['operator declined closure', *verdict.get('remaining', [])]}
    overrides=store.read('overrides.json')
    if store.path('PRIORITIES.md').exists():
        for k,d in board_directives(store.bytes('PRIORITIES.md')).items():
            overrides[k]=overrides.get(k,{}) | d
    for d in overrides.values():
        if (type(d) is not dict or set(d)-{'hold','go','skip','promote','demote','position','level','until'}
                or not 1<=d.get('position',1)<=10 or not 1<=d.get('level',1)<=3):
            raise RecordError('invalid operator directive')
    hold_cache=store.read('hold-cache.json') if store.path('hold-cache.json').exists() else {}
    data=analyze(source,registry,settings,lanes,now,verdicts,overrides,hold_cache)
    cache=data.pop('hold_cache')
    data['schedule']={'validation_minutes':settings.get('validation_minutes',60),'refresh_hours':settings.get('refresh_hours',4)}
    prior=store.read('queue.json') if store.path('queue.json').exists() else {}
    if window is not None:
        native,permitted,held,continuation = window
        items=normalize(source)
        native_scope = {item_key(item) for item in native['items']}
        if continuation:
            from .backlog_selection import owns_open_links
            # Returning to an owned PR through its granted issue keeps the issue identity.
            issue='issue:'+str(continuation['issue'])
            pr='pull-request:'+str(continuation['pr'])
            owned=any(item_key(n)==issue and owns_open_links(n,continuation,continuation['branch'])
                      for n in native['items'])
            for row in data['rows']:
                if owned and row['key']==pr and issue in row['members'] and issue in permitted and (
                        items[pr].get('revision')==continuation['head'] and items[pr].get('head')==continuation['branch']):
                    native_scope.add(pr)
                    row.update(key=issue,digest=row['digests'][issue])
        blocked = {item_key(h['reference']) for h in held if set(h['reasons'])-{'existing-open-pr'}}
        for row in data['rows']:
            placement = row['pool']
            if data['occupied'][placement] >= settings['capacity'][placement]:
                row['reasons'].append('pool-capacity')
            if (row['key'] not in permitted or blocked.intersection(row['members'])
                    or not native_scope.issuperset(row['members'])):
                row['reasons'].append('selection-scope-or-custody')
        # A ranked fact is valid only for the native content in this selection window.
        for n in native['items']:
            key=item_key(n)
            i=items.get(key)
            if i and (_content(i['title'])!=n['title_digest'] or _content(i['body'])!=n['body_digest']
                      or sorted(i['labels'])!=n['labels'] or i['state']!=n['state']
                      or instant(i['updatedAt'])!=instant(n['updated_at'])
                      or key.startswith('pull-request:') and (i.get('revision')!=n['source_revision']
                                                             or i.get('head')!=n['branch'])):
                for row in data['rows']:
                    if key in row['members']:
                        row['reasons'].append('source-binding-changed')
    refill(data,settings,prior,pool)
    if save:
        completed = completed_pools(lanes, settings['project'])
        if at is not None and settings['source']=='snapshot' and (config or prior.get('pinned') or completed):
            raise Conflict('a replay clock cannot write a pinned queue or cover native completions')
        if not data['fresh']:
            raise StaleRankingSource('incomplete or stale ranking source; previous queue retained')
        store.save('hold-cache.json',cache)
        receipt=digest(data)
        name='run-'+receipt+'.json'
        if not store.path(name).exists():
            store.save(name,data)
        if pool:
            completed = prior.get('completed_pools', {}) | {pool: completed.get(pool)}
        store.save('queue.json', {k: data[k] for k in ('queue', 'memory')} | {
            'run': receipt, 'completed_pools': completed, 'pinned': config is not None,
        })
    return data,settings,source


def selection_order(config,snapshot,eligible,held,continuation, *, at=None):
    home=config.get('ranking.home',{}).get('value')
    if not home:
        return None
    store=Store(home)
    with store.lock():
        data,settings,_=report(store,at=at,config=config,window=(snapshot,{item_key(r) for r in eligible},held,continuation))
    if data['repository']!=snapshot['repository']:
        raise Conflict('ranker scope differs from backlog scope')
    rows={r['key']:r for r in data['rows']}
    positions={}
    for n,k in enumerate(data['queue']):
        row=rows[k]
        sweep=data['sweeps'].get(row['pool'],{})
        work='sweep' if k==sweep.get('leader') else row['work']
        bucket = 'close-out' if work in ('verify-close','sweep') else 'acceptance' if work=='deployed-acceptance' else None
        members=dict(row['digests'])
        if work=='sweep':
            for member in sweep['members']:
                members.update(rows[member]['digests'])
        positions[k]={'index':n,'pool':row['pool'],'work':work,'bucket':bucket,'digest':row['digest'],
                      'group':members,'capacity':settings['capacity'][row['pool']],
                      'free':settings['capacity'][row['pool']]-data['occupied'][row['pool']]}
        if len(set(row['member_work'].values())) > 1:
            positions[k]['member_work'] = row['member_work']
    for ref in eligible:
        k=item_key(ref)
        if k not in positions:
            row=next((r for r in data['rows'] if k in r['members']),None)
            reasons=sorted(set(row['reasons']+row['flags'])) if row else []
            if row and 'waits-on-deploy' in reasons:
                reasons.extend(note for note in row['notes'] if note.startswith('waits on deploy of #'))
            positions[k]={'held':reasons or ['ranker-not-ready']}
    return positions


def delivery_pool_slots(config, reservations, census):
    """Account for the native registry, census and retained delivery or writer slots."""
    store = Store(config['ranking.home']['value'])
    with store.lock():
        settings = store.read('ranking.json')
        active = [a for a in store.lanes()['attempts'] if a['active'] and a['project'] == settings['project']]
    return _pool_slots(settings, active, reservations, census)


def _pool_slots(settings, active, reservations, census):
    free = dict(settings['capacity'])
    sessions = settings['sessions']
    active_threads = set()
    for attempt in active:
        free[attempt['pool']] -= 1
        active_threads.add((attempt['thread'], attempt['pool']))
    slots = [pool or sessions.get(session) for session, pool in reservations.items()]
    # A census entry for the same native session is another observation of
    # occupancy. Reservations remain charged until their own release receipt.
    slots.extend(sessions.get(session) for session in census if session not in reservations
                 and (session, sessions.get(session)) not in active_threads)
    return free, slots


def ranked_assignment(candidate):
    return candidate['selection'].get('ranking', {}).get(item_key(candidate), {})


def held_assignments(records, project):
    """Read the original typed group even for leases prepared before this refill."""
    for row in records._connection.execute(
            "SELECT reservation_id, session_id, task_id, payload FROM dispatch_reservations "
            "WHERE project=? AND state='held'", (project,)):
        candidate_id = json.loads(row['payload']).get('candidate_id')
        group = set()
        if candidate_id:
            # Reassignment is prohibited while a writer reservation is held.
            candidate = records.get_task(row['task_id'])['metadata']['backlog']['candidate']
            if candidate['candidate_id'] != candidate_id:
                raise Conflict('writer reservation differs from its bound candidate')
            group.update(ranked_assignment(candidate).get('group', [item_key(candidate)]))
        yield row, group


def placement(records,task,candidate, *, reservation=None, review_slots=None, census=()):
    """Called under the dispatch journal transaction at preparation and admission."""
    ranked=candidate['selection'].get('ranking')
    if ranked is None:
        return
    from .conversation import effective_config
    store=Store(effective_config(records,task['repository'])['ranking.home']['value'])
    chosen=ranked[item_key(candidate)]
    pool=chosen['pool']
    with store.lock():
        settings=store.read('ranking.json')
        if settings['sessions'].get(task['owner'])!=pool:
            raise Conflict('native assignment differs from candidate pool')
        lanes=[a for a in store.lanes()['attempts'] if a['active'] and a['project']==settings['project']]
    if any(a['repository'] == candidate['repository'] and
           any(item_key(member) in chosen['group'] for member in a.get('members', [a])) for a in lanes):
        raise Conflict('a group member already has an accepted native attempt')
    if review_slots is not None:
        session = task['owner']
        if (session in census or any(a['thread'] == session for a in lanes)
                or records._connection.execute(
                    "SELECT 1 FROM dispatch_reservations WHERE session_id=? AND state='held'", (session,)
                ).fetchone()):
            raise Conflict('review session is already occupied')
        # The board already charges this reviewer once, alongside other lanes
        # and held writers. Recheck the live registry and latest host census.
        free, slots = _pool_slots(settings, lanes, review_slots, census)
        if (review_slots.get(session) != pool or chosen['capacity'] != settings['capacity'][pool]
                or chosen['free'] != free[pool] or slots.count(pool) + slots.count(None) > free[pool]):
            raise Conflict('reserved review exceeds current pool capacity')
    occupied=sum(a['pool']==pool for a in lanes)
    for r, group in held_assignments(records, candidate['repository']):
        if r['reservation_id']==reservation:
            continue
        if group.intersection(chosen['group']):
            raise Conflict('a group member already has a held writer reservation')
        assigned=settings['sessions'].get(r['session_id'])
        if assigned is None or assigned==pool:
            # Ambiguous overlap with an accepted run counts conservatively.
            occupied+=1
    if occupied>=settings['capacity'][pool]:
        raise Conflict('pool capacity occupied by native attempts or reservations')


def register(commands):
    rank=commands.add_parser('priorities')
    rank.add_argument('--home',required=True)
    actions=rank.add_subparsers(dest='priority_action',required=True)
    for action in ('init','lanes','rank','validate','refill','render','explain','proposal'):
        sub=actions.add_parser(action)
        if action not in ('init','lanes'):
            sub.add_argument('--at',help='deterministic preview timestamp')
        if action=='refill':
            sub.add_argument('--pool',choices=POOLS)
        if action=='render':
            mode=sub.add_mutually_exclusive_group()
            mode.add_argument('--write-revision')
            mode.add_argument('--dry-run',action='store_true')
        if action in ('explain','proposal'):
            sub.add_argument('item')
        if action=='proposal':
            sub.add_argument('--approval',required=True,help='recorded batch approval ID')
    events=commands.add_parser('dispatcher')
    events.add_argument('--home',required=True)
    actions=events.add_subparsers(dest='event_action',required=True)
    for action in ('event','reconcile'):
        sub=actions.add_parser(action)
        sub.add_argument('--origin',required=True,choices=('native-mac','connect'))
        sub.add_argument('--stdin',action='store_true',required=True)


def project_config(store, state):
    if state:
        from .preferences import Preferences
        from .records import RoyaltyRecords
        with RoyaltyRecords(state) as records:
            return Preferences(records).require_current(store.read('ranking.json')['repository'])['config']


def observe_completion(store, origin, events, state):
    ack = store.observe(origin, events)
    if not events or not store.path('ranking.json').exists():
        return ack
    project = store.read('ranking.json')['project']
    observed_runs = {(e['environment'], e['thread'], e['run']) for e in events
                     if e['project'] == project and e['event'] != 'heartbeat'}
    if not observed_runs:
        return ack
    pool = events[0]['pool']  # Store.observe validated every event against one origin.
    config = project_config(store, state)
    # The native observation is already durable. After an interrupted save,
    # retrying the same envelope compares against the last committed queue.
    with store.lock():
        attempts = store.lanes()['attempts']
        if not any(a['origin'] == origin and a['accepted'] and a['terminal']
                   and (a['environment'], a['thread'], a['run']) in observed_runs for a in attempts):
            return ack
        completed = completed_pools(attempts, project)[pool]
        prior = store.read('queue.json') if store.path('queue.json').exists() else {}
        if completed == prior.get('completed_pools', {}).get(pool):
            return ack
        if prior.get('pinned') and config is None:
            return dict(ack, refill={'status': 'deferred', 'reason': 'retry with project --state'})
        try:
            report(store, pool=pool, save=True, config=config)
        except StaleRankingSource as exc:
            return dict(ack, refill={'status': 'deferred', 'reason': str(exc)})
        return dict(ack, refill={'status': 'saved', 'run': store.read('queue.json')['run']})


def run(args):
    store=Store(args.home)
    if args.command=='dispatcher':
        raw=sys.stdin.buffer.read(1048577)
        if len(raw)>1048576:
            raise RecordError('native receipt exceeds input bound')
        data=json.loads(raw,object_pairs_hook=_unique,parse_constant=_nonfinite)
        return observe_completion(store, args.origin, [data] if args.event_action=='event' else data, args.state)
    action=args.priority_action
    if action=='init':
        return store.initialize()
    config = project_config(store, args.state) if action != 'lanes' else None
    with store.lock():
        if action=='lanes':
            return store.lanes()
        report_data,settings,source=report(store,at=args.at,pool=getattr(args,'pool',None),
                                          save=action=='refill' and args.at is None,config=config)
        if action=='render':
            if args.write_revision and not report_data['fresh']:
                raise Conflict('stale or partial source holds board writes')
            return board(store,report_data,args.write_revision,bool(args.write_revision))
        if action=='explain':
            return next((r for r in report_data['rows'] if args.item in r['members']),{'reason':'outside open window'})
        if action=='validate':
            return {k:report_data[k] for k in ('fresh','source_digest','registry_digest','cycles','floor_shortfalls')}
        if action=='proposal':
            approvals=reviewed_batches(store)
            proposal=next((r for batch in report_data['batches'].get('verified_done',[]) for r in batch
                           if r['item']==args.item),None)
            kind,batch=approvals.get(args.approval,(None,{}))
            if not proposal or kind!='verified_done' or batch.get(args.item)!=(proposal,True):
                raise Conflict('proposal requires exact current proof and recorded approval')
            return dict(proposal,action='propose-completed',approval=args.approval,as_of=report_data['as_of'])
        return report_data
