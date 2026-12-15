"""Deterministic backlog analysis. All outward actions in results are proposals."""
from collections import defaultdict
from difflib import SequenceMatcher
from fnmatch import fnmatchcase
import math
import re

from .backlog_selection import _repo, _number, _sha
from .preferences import digest
from .ranker_history import acceptance, clean, deliveries, endpoint, EVIDENCE_ONLY, PICKUP, TRIAGE
from .ranker_store import instant
from .records import RecordError


TYPES = ('finish-pr','consolidate','verify-close','deployed-acceptance','finish-remaining','sweep','build')
POOLS = ('local','guest')
STOP = r'do not (?:merge|land|mark ready)\b(?! without)|until a separate (?:owner|operator) decision|remains held/inactive|operator holds? remain|do not (?:apply|activate) until|this draft is parked'
UNCLEAR = r'separate (?:owner|operator) decision|decision (?:is |remains )?(?:pending|outstanding|unresolved)|awaiting (?:the )?(?:owner|operator) decision'
REF = r'(?<![\w/#])#(\d+)\b'


def match(pattern, text):
    return re.search(pattern, text, re.I)


def item_key(item):
    kind = {'pr':'pull-request','pull-request':'pull-request','issue':'issue'}[item['kind']]
    return f"{kind}:{_number(item['number'])}"


def words(text):
    return set(re.findall(r'\w+', text.lower()))


def days(now, at):
    return (now - instant(at)).days


def text_parts(item):
    return [item['body'], *(c['body'] for c in item['comments'][-4:])]


def local_text(text,repo):
    """Recognize qualified references only when they identify the current repository."""
    text=re.sub(r'https://github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues)/(\d+)',
                lambda m:m[1]+'#'+m[2],text,flags=re.I)
    return re.sub(r'(?<![\w/])([\w.-]+/[\w.-]+)#(\d+)',
                  lambda m:'#'+m[2] if m[1].lower()==repo else 'external-reference',text)


def local_refs(text):
    return [int(n) for n in re.findall(REF, text)]


def graph(items, now, settings):
    """Incoming edges carry confidence and whether positive completion is required."""
    edges = defaultdict(dict)
    vehicles = defaultdict(list)
    numbers = defaultdict(list)
    for k,i in items.items():
        numbers[i['number']].append(k)

    def add(target, source, confidence, hard):
        previous = edges[target].get(source, (0, False))
        edges[target][source] = max(previous[0], confidence), previous[1] or hard

    for k,i in items.items():
        for n in i.get('blockedBy', []):
            add(k, f'issue:{_number(n)}', 1, True)
        if k.startswith('pull-request:'):
            base_repo = i.get('baseRepository', i['repository'])
            for other,p in items.items():
                head_repo = p.get('headRepository', p['repository'])
                if (p['state']=='OPEN' and p.get('head') and p['head']==i.get('base')
                        and base_repo and head_repo and _repo(head_repo) == _repo(base_repo)):
                    add(k, other, 1, True)
            evidence_only=i['state']=='MERGED' and match(settings.get('acceptance_history',{}).get(
                'evidence_only_pr_title',EVIDENCE_ONLY),clean(i['title'],settings.get('acceptance_history',{})).strip())
            for n in ([] if evidence_only else i.get('closes', [])):
                vehicles[f'issue:{_number(n)}'].append(k)
        dated = [(i['body'], i.get('bodyConfirmedAt',i['createdAt']))]
        # Apply the same directional cues (including configured ones) throughout
        # acceptance history. Grouping and queue-hold prose still use text_parts.
        dated.extend((c['body'],c['at']) for c in i['comments'])
        for text,at in dated:
            for sentence in re.split(r'[.\n;!?]', clean(local_text(text,i['repository']),settings.get('acceptance_history',{}))):
                for n in local_refs(sentence):
                    refs = numbers[n]
                    source = refs[0] if len(refs)==1 else f'unresolved:{n}'
                    if source == k:
                        continue
                    cue = rf'(?:waits? for|after|depends on|pending|until)\s+(?:#\d+\s*(?:,|and)\s*)*#{n}\b|#{n}\b\W+(?:acceptance|cleanup).*remains? incomplete'
                    custom = settings.get('acceptance_history',{}).get('depends_on')
                    governed = custom and any(str(n) in m.groups() for m in re.finditer(custom,sentence,re.I))
                    if (match(cue,sentence) or governed or match(rf'#{n}\b\s+(?:blocks|is required by)\s+(?:this|us)',sentence)
                            or match(rf'(?:blocked by|requires)\s+#{n}\b|parked while #{n}\b.*stays first',sentence)):
                        fresh = days(now,at) <= 60
                        add(k,source,.7 if fresh else .5,True)
                    elif match(rf'\b(?:blocks|prerequisite for)\s+#{n}\b|#{n}\b\s+depends on this',sentence):
                        add(source,k,.7 if days(now,at)<=60 else .5,True)
                    elif text == i['body']:
                        add(k,source,.5,False)
        if k.startswith('pull-request:'):
            for n in local_refs(local_text(i['title'],i['repository'])):
                if f'issue:{n}' in items:
                    add(k,f'issue:{n}',.8,False)
    for issue,prs in vehicles.items():
        for pr in prs:
            for dep,(weight,hard) in list(edges[issue].items()):
                add(pr,dep,weight,hard)
            for target in items:
                if target not in prs and issue in edges[target]:
                    add(target,pr,*edges[target][issue])
    return edges,vehicles


def complete(item):
    return bool(item and (item['state']=='MERGED' or
                item['state']=='CLOSED' and item.get('stateReason')=='COMPLETED'))


def ownership_signals(item,now,active_threads,settings):
    policy=settings.get('acceptance_history',{})
    history=[{'body':item['body'],'at':item['createdAt']},*item['comments']]
    body='\n'.join(clean(c['body'],policy) for c in history)
    notes,flags=[],[]
    for c in history:
        pickup = policy.get('pickup',{})
        if match(pickup.get('pattern',PICKUP),clean(c['body'],policy)):
            if days(now,c['at']) >= pickup.get('fresh_days',14):
                notes.append('stale pickup '+c['at'][:10])
            elif not any(re.search(r'(?<![\w-])'+re.escape(t)+r'(?![\w-])',c['body']) for t in active_threads):
                flags.append('check-owner')
    if match(policy.get('triage_gate',TRIAGE),body):
        flags.append('triage-gate')
    return flags,notes


def normalize(source):
    repo = _repo(source['repository'])
    if type(source['items']) is not list or len(source['items']) > 500:
        raise RecordError('invalid ranker window')
    instant(source['as_of'])
    if type(source['complete']) is not bool:
        raise RecordError('source completeness must be explicit')
    items = {}
    for raw in source['items']:
        i = dict(raw)
        k = item_key(i)
        if k in items or _repo(i.get('repository',repo))!=repo:
            raise RecordError('duplicate or foreign item in ranking source')
        i['repository'] = repo
        for field in ('comments','labels','timeline'):
            if not isinstance(i[field],list):
                raise RecordError('ranker lists must be explicit')
        for field in ('title','body'):
            if type(i[field]) is not str:
                raise RecordError('ranker text must be explicit')
        for field in ('guestSafe','epic','draft','p0','conflict','deadBase','halfComplete','operatorAcceptance'):
            if field in i and type(i[field]) is not bool:
                raise RecordError('ranker item has an invalid boolean')
        for field in ('labels','assignees','reports','paths','failedChecks','requiredCriteria'):
            if not all(isinstance(x,str) and x.strip() for x in i.get(field,[])):
                raise RecordError('ranker item has invalid source facts')
        if type(i.get('endedFreezes',[])) is not list or not all(
                type(name) is str and name.strip() for name in i.get('endedFreezes',[])):
            raise RecordError('ended freezes require nonempty scoped names')
        for gate in i.get('redGateDigests',[]):
            _sha(gate['revision'])
            if (type(gate.get('prOnly')) is not bool or
                    not all(isinstance(gate.get(field),str) and gate[field].strip() for field in ('step','evidence'))):
                raise RecordError('invalid head-bound red gate digest')
        for field in ('closes','blockedBy'):
            for number in i.get(field,[]):
                _number(number)
        if k.startswith('issue:') and i['state']=='MERGED':
            raise RecordError('an issue cannot have a merged state')
        if 'lines' in i and (type(i['lines']) is not int or i['lines']<0):
            raise RecordError('invalid PR size')
        if i.get('revision') is not None:
            _sha(i['revision'])
        for merge in i.get('merges',[]):
            _number(merge['number'])
            instant(merge['at'])
            _sha(merge['revision'])
            if type(merge['title']) is not str or type(merge.get('onDefault',False)) is not bool:
                raise RecordError('invalid referenced merge')
        if any(type(i.get(f,[])) is not list for f in ('blockedBy','closes','merges','reports','labels')):
            raise RecordError('ranker relationships must be lists')
        instant(i['createdAt'])
        for c in i['comments']:
            instant(c['at'])
            if not isinstance(c['body'],str) or not c['actor']:
                raise RecordError('invalid discussion entry')
        for t in i['timeline']:
            instant(t['at'])
            if t['event'] not in ('ReopenedEvent','ClosedEvent') or not t['actor']:
                raise RecordError('invalid acceptance timeline')
        i['comments'] = sorted(i['comments'],key=lambda c:instant(c['at']))
        activity = [i['createdAt'],i.get('lastCommitAt',i['createdAt'])]
        activity.extend(c['at'] for c in i['comments'] if not c.get('bot') and c['body'].strip())
        i['lastActivityAt']=max(activity,key=instant)
        if i['state'] not in ('OPEN','MERGED','CLOSED') or type(i['historyComplete']) is not bool:
            raise RecordError('unknown lifecycle state')
        items[k] = i
    return items


def cycle_sets(edges):
    """Find strongly connected hard prerequisites without repeated cycle flags."""
    counter = {}
    low = {}
    stack = []
    pending = set()
    cycles = []
    def visit(k):
        low[k] = counter[k] = len(counter)
        stack.append(k)
        pending.add(k)
        for child,(_,hard) in edges.get(k,{}).items():
            if not hard:
                continue
            if child not in counter:
                visit(child)
                low[k] = min(low[k],low[child])
            elif child in pending:
                low[k] = min(low[k],counter[child])
        if counter[k]==low[k]:
            group = []
            while True:
                child = stack.pop()
                pending.remove(child)
                group.append(child)
                if child==k:
                    break
            if len(group)>1 or k in edges.get(k,{}):
                cycles.append(sorted(group))
    for k in list(edges):
        if k not in counter:
            visit(k)
    return sorted(cycles)


def registry_check(registry, repo):
    if (_repo(registry['repository'])!=repo or type(registry['paused']) is not bool
            or type(registry['holds']) is not dict or type(registry['do_not_dispatch']) is not list):
        raise RecordError('governed register unavailable or foreign')
    for hold in registry['holds'].values():
        if hold['kind'] not in ('operator','ownership') or not isinstance(hold['reason'],str):
            raise RecordError('invalid governed hold')
    for row in registry['do_not_dispatch']:
        _number(row['target'])
        if not isinstance(row['reason'],str):
            raise RecordError('invalid dispatch restriction')


def prose_hold(item, k, edges, items, settings, completed):
    q=settings.get('queue_hold',{})
    exceptions=q.get('not_holds',{})
    operation=exceptions.get('operation_decision_is_gate',
        r'enables no (deployed )?flag|PR only|activation requires a separate|remain separately marked operator decisions')
    policy=settings.get('acceptance_history',{})
    entries=[(item.get('bodyConfirmedAt',item['createdAt']),item['body'])]
    entries.extend((c['at'],c['body']) for c in item['comments'][-4:])
    stops=[]
    approvals=[]
    unclear=False
    for at,raw in entries:
        text=clean(raw,policy)
        for sentence in re.split(r'[.!?;\n]',text):
            refs=local_refs(local_text(sentence,item['repository']))
            ended=bool(refs) and completed.issuperset(refs)
            freeze=any(name.casefold() in sentence.casefold() for name in item.get('endedFreezes',[]))
            freeze_hold=match(r'\bfreeze\b.*\bhold (?:added )?until',sentence)
            if match(r'\b(?:owner|operator) approved (?:this|the) (?:PR|pull request)\b',sentence):
                approvals.append(instant(at))
            if any(match(p,sentence) for p in q.get('stop_patterns',[STOP])):
                bound_end=(ended and match(r'(?:until|after|waiting for|depends on)\s+#',sentence)) or (freeze and freeze_hold)
                operational=(match(operation,sentence) or
                             match(operation,text) and match(r'do not (?:apply|activate)',sentence))
                operational=operational and not match(r'do not (?:merge|land|mark ready)',sentence)
                parked=match(r'this draft is parked while #[0-9]+.*stays first',sentence)
                if parked and not match(r'do not|remains held|operator hold',sentence):
                    continue
                if not bound_end and not operational:
                    stops.append(instant(at))
            elif freeze_hold and not freeze:
                stops.append(instant(at))
            if not match(operation,sentence) and any(match(p,sentence) for p in q.get('unclear_patterns',[UNCLEAR])):
                unclear=True
    if stops:
        return 'unclear' if approvals and max(approvals)>max(stops) else 'work-hold'
    if any(hard and not complete(items.get(dep)) for dep,(_,hard) in edges[k].items()):
        return 'named-blocker'
    ended_stack=any(complete(p) and p.get('head')==item.get('base') and
                    p.get('headRepository',p['repository'])==item.get('baseRepository',item['repository'])
                    for p in items.values() if p.get('head'))
    if unclear or item.get('base',settings['default_branch'])!=settings['default_branch'] and not ended_stack:
        return 'unclear'
    return 'merge-gate'


def hold(item,k,edges,items,reg,settings,completed):
    reasons,notes,flags = [],[],[]
    labels = set(item['labels'])
    number = item['number']
    record = reg['holds'].get(str(number),{})
    if reg['paused'] or record.get('kind')=='operator' or any(r['target']==number for r in reg['do_not_dispatch']):
        reasons.append('governed-hold')
    if record.get('kind')=='ownership' and record.get('current') is True:
        reasons.append('current-ownership')
    elif record.get('kind')=='ownership':
        notes.append('stale custody')
    if item.get('owner') or item.get('assignees'):
        reasons.append('current-ownership')
    if labels & {'park','parked'}:
        notes.append('was parked')
    if 'hold-prod' in labels:
        notes.append('release held')
    ignored = set(settings.get('ignore_labels_for_holds',['hold-prod','park','parked']))
    patterns = settings.get('hold_labels',['hold:*','human-working','wontfix','duplicate','invalid'])
    if any(fnmatchcase(label,p) for label in labels-ignored for p in [*patterns,'waiting','waiting:*']):
        reasons.append('hold-label')
    q = settings.get('queue_hold',{})
    mode = q.get('mode','classify')
    if mode not in ('classify','gate','hold'):
        raise RecordError('unknown queue hold mode')
    text = '\n'.join(text_parts(item))
    classification = 'none'
    fold = None
    if q.get('label','queue:hold') in labels:
        marker = match(q.get('park_marker',r'\w+-d\d+-park:(\d+):(successor|delivery)=(\d+)'),text)
        if mode=='hold':
            classification='work-hold'
        elif mode=='gate':
            classification='merge-gate'
        elif marker:
            classification='fold-in'
            fold = int(marker.group(3))
        elif any(l.startswith('agent-blocked:') for l in labels) or 'governed-hold' in reasons:
            classification='work-hold'
        else:
            classification=prose_hold(item,k,edges,items,settings,completed)
            if classification=='unclear':
                flags.append('check-hold')
            if classification=='merge-gate' and q.get('retired_premerge_signoff') is True and match(
                    r'gallery|video|(?:owner|pre-merge) sign-off',text):
                notes.append('pre-merge sign-off retired; needs review and checks')
        if classification in ('work-hold','fold-in'):
            reasons.append(classification)
    return reasons,notes,flags,classification,fold


def components(items,vehicles,verdicts,digests):
    parent = {k:k for k in items}
    proposals = []
    def root(k):
        while parent[k]!=k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    def join(a,b):
        parent[root(a)] = root(b)
    for issue,prs in vehicles.items():
        competitors=[k for k in prs if items[k]['state']=='OPEN']
        for k in competitors[1:]:
            join(competitors[0],k)
        if issue in items and items[issue]['state']=='OPEN':
            for pr in prs:
                if items[pr]['state']=='OPEN':
                    join(issue,pr)
    opened = [k for k,i in items.items() if i['state']=='OPEN']
    for idx,k in enumerate(opened):
        i = items[k]
        for other in opened[:idx]:
            j = items[other]
            cache = digest(sorted([digests[k],digests[other]]))
            verdict = verdicts.get(cache,{})
            if verdict.get('independent') is True and verdict.get('confidence',0)>=.8:
                if verdict.get('same_intent') is True:
                    join(k,other)
                continue
            explicit = False
            for a,b in ((i,j),(j,i)):
                for sentence in re.split(r'[.!?\n;]', '\n'.join(text_parts(a))):
                    cue = match(r'\b(duplicate of|supersedes|replaces|successor to)\b',sentence)
                    if cue and item_key(a).split(':')[0]==item_key(b).split(':')[0] and local_refs(
                            sentence[cue.end():cue.end()+60])[:1]==[b['number']]:
                        explicit=True
            if explicit:
                join(k,other)
            elif (set(i.get('paths',[])) & set(j.get('paths',[])) or
                  i.get('plan') and i.get('plan')==j.get('plan') or
                  i.get('alert') and i.get('alert')==j.get('alert') or
                  SequenceMatcher(None,(i['title']+' '+i['body'].partition('\n\n')[0])[:512].lower(),
                                  (j['title']+' '+j['body'].partition('\n\n')[0])[:512].lower()).ratio()>=.6):
                proposals.append([k,other])
    groups = defaultdict(list)
    for k in opened:
        groups[root(k)].append(k)
    for k,i in items.items():
        if k.startswith('pull-request:') and i['state']=='CLOSED' and any(
                items.get('issue:'+str(n),{}).get('state')=='OPEN' for n in i.get('closes',[])):
            groups[k]=[k]
    return groups.values(),proposals


def systemic_steps(items,settings):
    """Count distinct open PRs with a current red digest for the same PR-only step."""
    failures=defaultdict(set)
    retired=defaultdict(set)
    for k,i in items.items():
        if not k.startswith('pull-request:') or i['state']!='OPEN' or i.get('checks') not in ('failure','error'):
            continue
        for gate in i.get('redGateDigests',[]):
            if (gate['revision']!=i.get('revision') or gate.get('check',gate['step']) not in i.get('failedChecks',[])
                    or gate.get('prOnly') is not True or not gate['evidence']):
                continue
            step=gate['step']
            failures[step].add(k)
            rules=settings.get('retired_rules',[])
            if gate.get('rule') in rules:
                retired[step].add(gate['rule'])
            elif (not gate.get('rule') and 'pre-merge sign-off' in rules and
                  match(r'^rerun after sign[- ]off[.!]?$',gate.get('message','').strip())):
                retired[step].add('pre-merge sign-off')
    return {step:{'prs':sorted(prs),'retired_rules':sorted(retired[step])}
            for step,prs in sorted(failures.items()) if len(prs)>=3}


def confirmed_work(verdict, work, now):
    return (verdict.get('confirmed_type') == work and verdict.get('evidence') and verdict.get('at')
            and 0 <= (now - instant(verdict['at'])).total_seconds() <= 300)


def analyze(source,reg,settings,lanes,now,verdicts,overrides,hold_cache=None):
    items = normalize(source)
    repo = _repo(source['repository'])
    registry_check(reg,repo)
    caps = settings['capacity']
    if set(caps)!=set(POOLS) or any(type(v) is not int or not 0<=v<=64 for v in caps.values()):
        raise RecordError('invalid pool capacity')
    active = [a for a in lanes if a['project']==settings['project'] and a['active']]
    frozen = {item_key(member) for a in active if a['repository']==repo for member in a.get('members',[a])}
    counts = {p:sum(a['pool']==p for a in active) for p in POOLS}
    edges,vehicles = graph(items,now,settings)
    cycles = cycle_sets(edges)
    digests = {k:digest(i) for k,i in items.items()}
    groups,related = components(items,vehicles,verdicts,digests)
    fresh = source['complete'] is True and all(i['historyComplete'] for i in items.values()) and 0 <= (now-instant(source['as_of'])).total_seconds() <= 300
    flags,notes,reasons,holds,folds = {},{},{},{},{}
    directives = {}
    cache = {}
    keys = {}
    # A stop sentence may consult additional numbers beyond its graph edges.
    completed = {i['number'] for i in items.values() if complete(i)}
    completion_digest = digest(sorted(completed))
    for k,i in items.items():
        # Include all inputs affecting classification, including current blocker states.
        stack=[(p['number'],p['state'],p.get('stateReason'),p.get('headRepository')) for p in items.values()
               if p.get('head') and p['head']==i.get('base')]
        keys[k]=digest(['hold-v3',completion_digest,stack,k,i.get('base'),i.get('baseRepository',repo),i.get('bodyConfirmedAt',i['createdAt']),i['comments'][-4:],i.get('endedFreezes'),text_parts(i),i['labels'],settings,reg,i.get('owner'),i.get('assignees'),
                        {dep:[edge,complete(items.get(dep))] for dep,edge in edges[k].items()}])
        result=(hold_cache or {}).get(keys[k])
        if result is None:
            result=hold(i,k,edges,items,reg,settings,completed)
        cache[keys[k]]=result
        reasons[k],notes[k],flags[k]=[list(v) for v in result[:3]]
        holds[k],folds[k]=result[3:]
        owner_flags,owner_notes=ownership_signals(i,now,{a['thread'] for a in active
                                                       if a['repository']==repo and item_key(a)==k},settings)
        flags[k].extend(owner_flags)
        notes[k].extend(owner_notes)
        d = overrides.get(k,{})
        if d.get('until') and now>instant(d['until']):
            notes[k].append('expired directive requires review')
            d = {}
        directives[k] = d
        if d.get('skip') or d.get('hold'):
            reasons[k].append('operator-directive')
        if i.get('epic'):
            reasons[k].append('epic-container')
        if i.get('p0') or 'p0' in [l.lower() for l in i['labels']]:
            reasons[k].append('operator-p0')
        if 'agent-working' in i['labels'] or any(l.startswith('agent-working:') for l in i['labels']):
            reasons[k].append('current-ownership')
        if k in frozen:
            reasons[k].append('active')
    p0_items = {k for k in items if 'operator-p0' in reasons[k]}
    p0_work = p0_items.union(pr for issue in p0_items for pr in vehicles.get(issue, []))
    outgoing = defaultdict(dict)
    for target,links in edges.items():
        for dep,(confidence,_) in links.items():
            outgoing[dep][target] = confidence
    cycle_members={cycle[0]:cycle for cycle in cycles}
    cycle_id={k:cycle[0] for cycle in cycles for k in cycle}
    dag=defaultdict(dict)
    for dep,children in outgoing.items():
        parent_node=cycle_id.get(dep,dep)
        for child,confidence in children.items():
            if child not in items or items[child]['state']!='OPEN':
                continue
            child_node=cycle_id.get(child,child)
            if parent_node!=child_node:
                dag[parent_node][child_node]=max(confidence,dag[parent_node].get(child_node,0))
    pr_steps=systemic_steps(items,settings)
    rows = []
    batches = defaultdict(list)
    for members in groups:
        def filed(key):
            return instant(items[key]['createdAt']), key
        members.sort(key=filed)
        anchor = members[-1]
        prs = [k for k in members if k.startswith('pull-request:')]
        vehicle = prs[-1] if prs else anchor
        i = items[vehicle]
        content = digests[vehicle]
        verdict = verdicts.get(content,{})
        typ,extra,details,merge = ('finish-pr',[],[],None) if prs else acceptance(
            i,verdict,settings)
        if any(f'issue:{n}' not in items for k in prs for n in items[k].get('closes',[])):
            extra.append('delivery-source-incomplete')
        if prs and i['state']=='CLOSED':
            details.append('revival requires current wanted classification')
        if prs and (i.get('checks') not in ('success','failure','pending','error','expected') or type(i.get('draft')) is not bool
                    or i.get('mergeable') not in ('MERGEABLE','CONFLICTING') or not i.get('revision')):
            extra.append('pr-facts-unknown')
        if len(prs)>1:
            typ='consolidate'
        vehicle_work = typ
        member_work = dict.fromkeys(prs or [vehicle], typ)
        folder = [k for k in members if k!=vehicle and (k not in vehicles or prs and vehicle not in vehicles[k])]
        proposals = [{'member':k,'into':vehicle,'salvage':items[k]['title']} for k in folder]
        proposals += [{'member':k,'into':f"pull-request:{folds[k]}",'salvage':items[k]['title']}
                      for k in members if folds[k]]
        batches['fold_ins'].extend(proposals)
        group_flags = set(extra)
        group_notes = list(details)
        excluded = set()
        labels = set()
        reports = set()
        blockers = set()
        for k in members:
            excluded.update(reasons[k])
            member_verdict=verdicts.get(digests[k],{})
            member_flags=set(flags[k])
            if (member_verdict.get('evidence') and member_verdict.get('at') and
                    0 <= (now-instant(member_verdict['at'])).total_seconds() <= 300):
                member_flags-=set(member_verdict.get('confirmed_flags',[])) & {'check-hold','check-owner','triage-gate'}
            if k != vehicle and items[k]['kind'] == 'issue':
                # Grouping keeps the older issue's acceptance obligations. A
                # current verdict for the vehicle only covers its own digest.
                work, pending, remaining, member_merge = acceptance(items[k], member_verdict, settings)
                member_work[k] = work
                group_notes.extend(remaining)
                member_flags.update(pending)
                if member_merge and not confirmed_work(member_verdict, work, now):
                    member_flags.add('check-verdict')
                if work == 'deployed-acceptance' and not serving(items[k], member_merge, now, settings):
                    member_flags.add('waits-on-deploy')
                    group_notes.append(f"waits on deploy of #{member_merge['number']}")
            group_flags.update(member_flags)
            group_notes.extend(notes[k])
            labels.update(l.lower() for l in items[k]['labels'])
            reports.update(items[k].get('reports',[]))
            if 'user-reported' in items[k]['labels'] and not items[k].get('reports'):
                reports.add(k)
            for dep,(weight,hard) in edges[k].items():
                if hard and dep not in members and not complete(items.get(dep)):
                    blockers.add(dep)
        if any(k in c for c in cycles for k in members):
            excluded.add('dependency-cycle')
        blocked_acceptance = bool(blockers and merge)
        if blockers:
            excluded.add('prerequisite')
        if not fresh:
            group_flags.add('stale-or-partial-source')
        if not all(items[k]['historyComplete'] for k in members):
            group_flags.add('history-incomplete')
        if merge and not confirmed_work(verdict, typ, now):
            group_flags.add('check-verdict')
        # Keep the filing anchor and branch. Implementation precedes acceptance.
        # A sweep requires every member to be a verification task.
        obligations = set(member_work.values())
        if not prs:
            typ = next(work for work in ('finish-remaining','build','deployed-acceptance','verify-close')
                       if work in obligations)
        rule_type=typ
        if typ=='verify-close' and 'check-verdict' in group_flags:
            typ='deployed-acceptance'
        # Treat each strongly connected prerequisite component as one graph vertex.
        # Distinct downstream items retain their own weight, including group unions.
        weights = {}
        start_nodes = {cycle_id.get(k,k) for k in members}
        frontier = dict.fromkeys(start_nodes,1)
        reached = {}
        for depth in range(6):
            next_level = {}
            for node,power in frontier.items():
                for target,confidence in dag[node].items():
                    if target in start_nodes:
                        continue
                    value = power * confidence * (.85 if depth else 1)
                    if value > reached.get(target,0):
                        reached[target] = next_level[target] = value
            frontier = next_level
        for node,value in reached.items():
            for k in cycle_members.get(node,[node]):
                if k in items and items[k]['state']=='OPEN':
                    weights[k]=value
        def dependent_value(k):
            j = items[k]
            p0 = k in p0_work
            if set(reasons[k])-{'operator-p0','active','epic-container'}:
                return 0
            weight = 5 if p0 else 2 if k in frozen or k.startswith('pull-request:') else .5
            return weight + int('user-reported' in j['labels']) + .5*bool({'bug','security'} & set(j['labels']))
        bv = sum(v*dependent_value(k) for k,v in weights.items())
        parents=[items['issue:'+str(items[k]['parent'])] for k in members
                 if 'issue:'+str(items[k].get('parent')) in items]
        path = bool(p0_work.intersection(weights)) or any(
            'operator-p0' in reasons[item_key(parent)] for parent in parents)
        systemic = bool(labels & {'systemic','systemic-blocker'}) or any(
            set(members).intersection(step['prs']) for step in pr_steps.values()) or any(
            sum(j['state']=='OPEN' and j['kind'] in ('pr','pull-request') and check in j.get('failedChecks',[])
                for j in items.values())>=3 for check in set(i.get('failedChecks',[])) & set(source.get('mainFailures',[])))
        unmet_stack=any(items.get(dep,{}).get('head')==i.get('base') and dep.startswith('pull-request:') for dep in blockers)
        steps = sum([i.get('checks') in ('failure','error'), bool(i.get('conflict')), unmet_stack, bool(i.get('deadBase'))])
        scoring = {'ready':20,'draft':14,'per_step':3,'floor':6,'verify_close':16,
                   'deployed_acceptance':10,'finish_remaining':6} | settings.get('finish',{})
        finish = max(scoring['floor'],scoring['draft' if i.get('draft') else 'ready']-
                     scoring['per_step']*steps) if prs else scoring.get(typ.replace('-','_'),0)
        size = {'XS':4,'S':3,'M':1,'L':0}.get(i.get('size'),0)
        if prs:
            lines = i.get('lines')
            size = 0 if lines is None else 4 if lines<150 else 2 if lines<600 else 0 if lines<2000 else -3
        elif typ in ('verify-close','deployed-acceptance'):
            size = settings.get('size',{}).get(typ.replace('-','_'),4 if typ=='verify-close' else 2)
        age = days(now,items[members[0]]['createdAt'])
        endorsed = any(directives[k].get('go') for k in members)
        stale_draft = i.get('draft') and days(now,i.get('lastCommitAt',i['createdAt']))>=14
        stale_text = any(w==.5 and hard for k in members for w,hard in edges[k].values())
        parts = {'B':min(48,round(12*math.log2(1+bv))), 'path':30 if path else 0, 'F':finish,
                 'V':min(3,len(reports))*8 + 5*('security' in labels) + 3*('bug' in labels)
                     + 6*('hotfix' in labels) + 6*systemic + 4*any(p.get('halfComplete') for p in parents),
                 'endorsed':15*endorsed, 'S':size, 'age':max(0,min(6,age//7)),
                 'risk':-3*bool(not prs and 'needs-triage' in labels)-3*bool(stale_draft)-2*stale_text}
        orphaned = i.get('base')!=settings['default_branch'] and any(
            p.get('head')==i.get('base') and p['state']!='OPEN' for p in items.values() if p.get('head'))
        if stale_draft and days(now,i.get('lastActivityAt',i.get('lastCommitAt',i['createdAt'])))>=14 and not frozen.intersection(members) and not labels & {'security','release-blocker'} and (
                orphaned or i.get('deadBase') or i.get('closes') and all(complete(items.get(f'issue:{n}')) for n in i['closes'])
                or i.get('conflict') and i.get('checks')=='failure' and not parts['V'] or verdict.get('verified_successor')):
            batches['stale_drafts'].append({'member':vehicle,'salvage':i['title'],'reopen':i.get('head')})
        level = 1 if path or frozen.intersection(weights) or bv>=4 or systemic or (
            prs and finish>=17 and parts['V']>=8) else 2 if (
            prs or typ!='build' or reports or labels & {'security','bug'} or bv or endorsed) else 3
        # The newest filing resolves conflicting rank instructions. An
        # instruction on an older member still applies when none supersedes it.
        d = next((directives[k] for k in reversed(members)
                  if {'level', 'promote', 'demote'}.intersection(directives[k])), {})
        position = next((directives[k]['position'] for k in reversed(members)
                         if 'position' in directives[k]), None)
        level = d.get('level',max(1,min(3,level-d.get('promote',0)+d.get('demote',0))))
        deployed = typ == 'deployed-acceptance' or 'deployed-acceptance' in obligations
        pool = 'guest' if not deployed and not reports and not labels & {'security','sensitive','local-only'} and all(
            items[k].get('guestSafe') is True and not endpoint(items[k],settings) for k in members) else 'local'
        if level==3 and days(now,max((items[k].get('lastActivityAt',items[k]['createdAt']) for k in members),
                                      key=instant))>60:
            group_notes.append('idle over 60 days; review disposition')
        if vehicle_work=='deployed-acceptance' and not serving(i,merge,now,settings):
            group_flags.add('waits-on-deploy')
            group_notes.append(f"waits on deploy of #{_number(merge['number'])}")
        if typ in ('deployed-acceptance','verify-close') and typ==vehicle_work and verdict.get('result')=='verified-done' and merge and fresh and not excluded and not group_flags and (
                verified(i,merge,verdict,now,settings,deployed=vehicle_work=='deployed-acceptance')):
            policy=settings.get('acceptance_history',{})
            request=clean(i['body']+' '+' '.join(c['body'] for c in i['comments']),policy)
            batch = 'staging_acceptance' if i.get('operatorAcceptance') or match(
                r'(?:owner|operator) (?:staging |deployed )?acceptance',request) else 'verified_done'
            batches[batch].append({'item':vehicle,'digest':content,'evidence':verdict['evidence'],
                                   'proposed_comment':{'merge_revision':merge['revision'],
                                       'environment':endpoint(i,settings),'serving_revision':verdict.get('servingRevision'),
                                       'passed':verdict['passed'],'observations':verdict.get('observations',{})}})
            excluded.add('operator-proposal')
        rows.append(dict(key=vehicle,anchor=anchor,members=members,member_work=member_work,pool=pool,level=level,parts=parts,
                         total=sum(parts.values()),stage1=bool(merge or 'acceptance-history-incomplete' in extra),rule_work='blocked' if blocked_acceptance else rule_type,work='blocked' if blocked_acceptance else typ,flags=sorted(group_flags),reasons=sorted(excluded),
                         notes=group_notes,blockers=sorted(blockers),dependents=weights,BV=bv,
                         digest=content,merge_number=merge['number'] if merge else None,digests={k:digests[k] for k in members},steps=steps,path=bool(path),
                         oldest=items[members[0]]['createdAt'],position=position,level_directive=bool(d),
                         parent=i.get('parent'),sibling=i.get('siblingOrder'),title=i['title']))
    dispositions = {}
    for k,i in items.items():
        closed = [instant(t['at']) for t in i['timeline'] if t['event']=='ClosedEvent']
        rapid = any(0 <= (instant(t['at'])-c).total_seconds() <= 72*3600 for c in closed
                    for t in i['timeline'] if t['event']=='ReopenedEvent')
        if i['state']!='OPEN' or rapid:
            dispositions[k] = {'state':i['state'],'reason':i.get('stateReason'),
                               'reopened_within_72h':rapid,'confirmed':False}
            merges = deliveries(i,settings.get('acceptance_history',{}))
            v = verdicts.get(digests[k],{})
            if (fresh and i['historyComplete'] and complete(i) and merges and
                    'operator-p0' not in reasons[k] and v.get('result')=='verified-done'):
                work,guards,_,anchor=acceptance(i,v,settings)
                if anchor and not guards and work in ('verify-close','deployed-acceptance'):
                    dispositions[k]['confirmed'] = verified(i,anchor,v,now,settings,deployed=work=='deployed-acceptance')
    sizes={'verified_done':20,'staging_acceptance':20,'stale_drafts':20,'fold_ins':20} | settings.get('close_batches',{})
    if any(type(n) is not int or not 1<=n<=20 for n in sizes.values()):
        raise RecordError('proposal batch sizes must be between 1 and 20')
    cross_refs={k:sorted(set(re.findall(r'(?<![\w/])([\w.-]+/[\w.-]+#\d+)',i['body']+' '+i['title']))) for k,i in items.items()}
    return dict(systemic_steps=pr_steps,cross_repository={k:[v for v in refs if v.split('#')[0].lower()!=repo] for k,refs in cross_refs.items() if refs},
                edges={k:{dep:{'confidence':w,'hard':hard} for dep,(w,hard) in v.items()} for k,v in edges.items()},
                deliveries={pr:{issue:1 for issue,prs in vehicles.items() if pr in prs} for pr in {p for prs in vehicles.values() for p in prs}},
                policy_digest=digest(settings),verdict_cache_keys=sorted(verdicts),
                override_digest=digest(overrides),dispositions=dispositions,repository=repo,as_of=now.isoformat(),source_digest=digest(source),fresh=fresh,
                registry_digest=digest(reg),holds=holds,hold_keys=keys,hold_cache=cache,cycles=cycles,related=related,
                active=active,occupied=counts,rows=rows,mode=settings.get('queue_hold',{}).get('mode','classify'),
                batches={k:[v[n:n+sizes[k]] for n in range(0,len(v),sizes[k])] for k,v in batches.items()})


def serving(item,merge,now,settings):
    environment = endpoint(item,settings) or 'staging'
    receipt = item.get('serving',{})
    return bool(merge and receipt.get('environment')==environment and receipt.get('revision')
                and receipt.get('at') and 0 <= (now-instant(receipt['at'])).total_seconds() <= 300
                and merge['revision'] in receipt.get('ancestors',[])+[receipt['revision']])


def verified(item,merge,verdict,now,settings,deployed=False):
    required = item.get('requiredCriteria',[])
    return bool(verdict.get('evidence') and verdict.get('revision')==merge['revision']
                and merge.get('onDefault') is True and verdict.get('checksPassed') is True
                and all(verdict.get('checks',{}).get(name)=='success' for name in
                        set(item.get('requiredChecks',[])) | set(settings.get('required_checks',[])))
                and 0 <= (now-instant(verdict['at'])).total_seconds() <= 300
                and instant(verdict['at'])>=instant(merge['at'])
                and required and set(required)<=set(verdict.get('passed',[]))
                and (not deployed and not endpoint(item,settings) or serving(item,merge,now,settings) and
                     verdict.get('environment')==(endpoint(item,settings) or 'staging') and
                     verdict.get('servingRevision')==item['serving']['revision'] and
                     all(verdict.get('observations',{}).get(c) for c in required)))
