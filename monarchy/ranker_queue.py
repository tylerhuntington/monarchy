"""Queue stability, proposal presentation and byte-preserving board updates."""
import hashlib
import re

from .ranking import TYPES, POOLS
from .ranker_store import instant
from .records import Conflict, RecordError


def ordered(row):
    return (row['position'] or 99, row['level'], -row['total'], TYPES.index(row['work']),
            not row['path'], row['steps'],instant(row['oldest']),int(row['key'].split(':')[1]))


def refill(report,settings,prior,pool=None):
    rows = report['rows']
    now = instant(report['as_of'])
    previous = prior.get('queue',[])
    memory = prior.get('memory',{})
    candidates = sorted((r for r in rows if not r['reasons']),key=ordered)
    sweeps = {}
    for p in POOLS:
        investigates = [r for r in candidates if r['pool']==p and r['work']=='verify-close' and not r['BV']
                        and not r['position'] and not r['path'] and len(r['members']) <= 15]
        # Confirmed, dispatchable members come first. Keep one visible sweep per pool.
        investigates.sort(key=lambda r:(bool(r['flags']),ordered(r)))
        if investigates:
            confirmed=[r for r in investigates if not r['flags']]
            group = []
            count = 0
            for row in confirmed or investigates:
                if count + len(row['members']) > 15:
                    break
                group.append(row)
                count += len(row['members'])
            leader = dict(group[0])
            leader.update(work='sweep',total=30+min(10,count//3),
                          oldest=min((r['oldest'] for r in group),key=instant))
            leader['parts'] = {'sweep':leader['total']}
            sweeps[p] = {'leader':leader['key'],'members':[r['key'] for r in group],
                         'total':leader['total']}
            candidates = [r for r in candidates if r not in investigates] + [leader]
    ready = [r for r in candidates if not r['flags']]
    report['sweeps'] = sweeps
    ready.sort(key=ordered)
    capacity = settings['capacity']
    for r in ready:
        m = memory.setdefault(r['key'],{})
        target = r['level']
        old = m.get('level',target)
        if target==old or r['path'] or r['position'] or r['level_directive']:
            m.pop('pending',None)
        else:
            if m.get('pending')!=target:
                m.update(pending=target,since=report['as_of'])
            if (now-instant(m['since'])).total_seconds()<3600:
                r['level']=old
            else:
                m.pop('pending',None)
        m['level']=r['level']
    p1=sorted((r for r in ready if r['level']==1),key=ordered)
    auto = [r for r in p1 if not r['level_directive']]
    remaining = max(0, sum(capacity.values()) - (len(p1) - len(auto)))
    for r in auto[remaining:]:
        r['level']=2
        r['overflow']=True
    ready.sort(key=lambda r:(r['position'] or 99,r['level'],not r.get('overflow',False),ordered(r)))
    sibling_slots={}
    for index,r in enumerate(ready):
        if r.get('parent') and r.get('sibling') is not None:
            key=(r['parent'],*ordered(r)[:-2])
            sibling_slots.setdefault(key,[]).append(index)
    for slots in sibling_slots.values():
        siblings=sorted((ready[i] for i in slots),key=lambda r:r['sibling'])
        for index,r in zip(slots,siblings):
            ready[index]=r
    for r in ready[:30]:
        if r['level']==2:
            memory[r['key']].setdefault('top30',report['as_of'])
    by_key = {r['key']:r for r in ready}
    # Ready work stays visible behind an occupied lane. Selection separately
    # qualifies its window against current capacity before calling refill.
    order = [k for k, row in by_key.items() if capacity[row['pool']] > 0]
    limit = max(0,10-len(report['active']))
    queue = [k for k in previous if k in order][:limit]
    causes={}
    for k in previous:
        if k not in queue:
            r=next((r for r in rows if k in r['members']),{})
            causes[k]=r.get('reasons') or r.get('flags') or ['outside available ranked window']
    for k in order:
        if len(queue)>=limit:
            break
        if k not in queue:
            queue.append(k)
            causes[k]=['fill available position']
    changes = 0
    for k in order:
        if k in queue or not queue or changes>=3:
            continue
        weakest = max(queue,key=order.index)
        a,b = by_key[k],by_key[weakest]
        if pool and a['pool']!=pool:
            continue
        if order.index(k)<order.index(weakest) and (a['position'] or a['level']<b['level'] or
                a['total']-b['total']>=8 and a['total']>=1.2*b['total']):
            causes[k]=causes[weakest]=['rank or explicit directive displaced incumbent']
            queue[queue.index(weakest)] = k
            changes += 1
    floors = {p:capacity[p]+1 if capacity[p] else 0 for p in POOLS}
    shortages = {}
    for p,floor in floors.items():
        count = sum(by_key[k]['pool']==p for k in queue)
        for k in order:
            if count>=floor:
                break
            if k in queue or by_key[k]['pool']!=p:
                continue
            victims = [v for v in queue if by_key[v]['pool']!=p and not by_key[v]['position']
                       and not by_key[v]['path'] and not by_key[v]['level_directive'] and
                       sum(by_key[j]['pool']==by_key[v]['pool'] for j in queue)>floors[by_key[v]['pool']]]
            if not victims:
                break
            causes[k]=causes[victims[-1]]=['pool ready floor']
            queue[queue.index(victims[-1])] = k
            count += 1
        if count<floor:
            shortages[p]=floor-count
    # Insertion sort keeps existing neighbors within the five-point deadband.
    for index in range(1,len(queue)):
        while index:
            x,y = queue[index-1:index+1]
            if order.index(x)<order.index(y):
                break
            a,b = by_key[x],by_key[y]
            if (x in previous and y in previous and a['position']==b['position'] and a.get('overflow')==b.get('overflow') and
                    a['level']==b['level'] and abs(a['total']-b['total'])<=5):
                break
            queue[index-1:index+1]=[y,x]
            index -= 1
    if len(order)>len(queue) and queue and changes<3:
        last = by_key[queue[-1]]
        fair = [k for k in order if (k not in queue or k==queue[-1]) and by_key[k]['level']==2 and memory[k].get('top30')
                and (by_key[k]['pool']==last['pool'] or
                     sum(by_key[j]['pool']==last['pool'] for j in queue)>floors[last['pool']])]
        if fair and last['level']>=2 and not (last['position'] or last['path'] or last['level_directive']):
            winner=min(fair,key=lambda k:(memory[k]['top30'],order.index(k)))
            if winner!=queue[-1]:
                causes[winner]=causes[queue[-1]]=['longest waiting P2']
                queue[-1]=winner
    # Apply explicit positions after filling, preserving unpinned relative order.
    for k in sorted((k for k in queue if by_key[k]['position']),key=lambda k:by_key[k]['position']):
        queue.remove(k)
        queue.insert(min(len(queue),by_key[k]['position']-1),k)
    pending = [r['key'] for r in sorted(candidates,key=ordered) if r['flags']]
    report['floor_reasons'] = {p:'insufficient eligible work or remaining visible positions' for p in shortages}
    for p in POOLS:
        if not capacity[p]:
            report['floor_reasons'][p]='pool disabled'
    report['preemption_review']=[r['key'] for r in ready if r['path'] and
                                  report['occupied'][r['pool']]>=capacity[r['pool']] and
                                  any(a['pool']==r['pool'] for a in report['active'])]
    report['change_reasons']={k:causes.get(k,['rank order']) for k in sorted(set(queue)^set(previous))}
    report['waiting_queue']=pending
    report['pending'] = pending[:max(0,limit-len(queue))]
    report['low_water_shortfall'] = max(0,sum(capacity.values())+2-len(queue))
    report.update(queue=queue,memory=memory,floor_shortfalls=shortages,
                  low_water=sum(capacity.values())+2,added=[k for k in queue if k not in previous],
                  removed=[k for k in previous if k not in queue])
    return report


BEGIN = b'<!-- ranker:begin v1 -->'
END = b'<!-- ranker:end -->'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def link(repo,key):
    kind,n=key.split(':')
    return f"[#{n}](https://github.com/{repo}/{'pull' if kind=='pull-request' else 'issues'}/{n})"


def board(store,report,expected=None,write=False):
    raw = store.bytes('PRIORITIES.md')
    lines = raw.splitlines(keepends=True)
    def marker(part):
        matches = [n for n,line in enumerate(lines) if line.rstrip(b'\r\n')==part]
        if len(matches)!=1:
            raise Conflict('expected exactly one pair of board markers')
        return matches[0]
    start,end=marker(BEGIN),marker(END)
    if start>=end or raw.count(b'<!-- ranker:')!=2:
        raise Conflict('malformed board markers')
    nl = b'\r\n' if lines[start].endswith(b'\r\n') else b'\n'
    managed = b''.join(lines[start+1:end])
    repo=report['repository']
    output=[]
    for a in report['active']:
        output.append(f"- Active {link(a['repository'],a['kind']+':'+str(a['number']))} [{a['thread']}]({a['link']})")
    rows={r['key']:r for r in report['rows']}
    swept=set()
    for k in report['queue']:
        r=rows[k]
        sweep=report['sweeps'].get(r['pool'],{})
        if k in sweep.get('members',[]):
            if r['pool'] not in swept:
                output.append('- Investigation sweep ('+r['pool']+') '+
                              ', '.join(link(repo,m) for m in sweep['members'])+f" [{sweep['total']}]")
                swept.add(r['pool'])
            continue
        detail=' '.join([r['work'],r['pool'],*r['notes']])
        detail=re.sub(r'[\x00-\x1f\x7f<>\[\]()]',' ',detail)[:120]
        members=', '.join(link(repo,m) for m in r['members'] if m!=k)
        related=f' with {members}' if members else ''
        overflow=' (P1 overflow)' if r.get('overflow') else ''
        output.append(f"- P{r['level']} {link(repo,k)}{related} {detail} [{r['total']}]{overflow}")
    for k in report['pending']:
        r = rows[k]
        output.append(f"- {link(repo,k)} {r['work']} ({', '.join(r['flags'])})")
    for k in report['preemption_review']:
        output.append(f"- Operator preemption decision for {link(repo,k)}")
    for kind,batches in report['batches'].items():
        for n,batch in enumerate(batches,1):
            output.append(f"- {kind} proposal {n}: "+', '.join(link(repo,v.get('item') or v['member']) for v in batch))
    block=b''.join(s.encode()+nl for s in output)
    # Only exact generated waiting lines in this exact section are owned.
    waiting=False
    manual=[]
    waiting_old=[]
    waiting_new=[f"- (auto) {link(repo,r['key'])} waiting on operator".encode()+nl for r in rows.values()
                 if set(r['reasons']) & {'work-hold','governed-hold','operator-directive','hold-label'}
                 and (r['path'] or any(k in {a['kind']+':'+str(a['number']) for a in report['active']}
                                      for k in r['dependents']) or len(r['dependents'])>=2)]
    for step,incident in report['systemic_steps'].items():
        if incident['retired_rules']:
            safe=re.sub(r'[^A-Za-z0-9._ /-]',' ',step)
            waiting_new.append(f"- (auto, systemic) {safe} failed on {len(incident['prs'])} open PRs".encode()+nl)
    heading=b'## waiting on operator'
    sections=sum(line.rstrip(b'\r\n').lower()==heading for n,line in enumerate(lines) if n<start or n>end)
    if sections>1:
        raise Conflict('ambiguous waiting section')
    if not sections and waiting_new:
        block+=b'## Waiting on operator'+nl+b''.join(waiting_new)
    for idx,line in enumerate(lines):
        if start<idx<end:
            continue
        if idx==end:
            manual.append(block)
        if line.startswith(b'#'):
            waiting=line.rstrip(b'\r\n').lower()==b'## waiting on operator'
            manual.append(line)
            if waiting:
                manual.extend(waiting_new)
            continue
        if waiting and line.startswith((b'- (auto) ',b'- (auto, systemic) ')):
            waiting_old.append(line)
        else:
            manual.append(line)
    old=sha(managed+b''.join(waiting_old))
    new=b''.join(manual)
    receipt='board-revision.json'
    if store.path(receipt).exists():
        if old not in store.read(receipt)['allowed']:
            raise Conflict('managed board content changed outside the ranker')
    elif managed.strip() or waiting_old:
        raise Conflict('initial managed region must be empty')
    if write:
        if expected!=sha(raw) or store.bytes('PRIORITIES.md')!=raw:
            raise Conflict('board revision changed')
        target=sha(block+(b''.join(waiting_new) if sections else b''))
        store.save(receipt,{'allowed':[old,target]})
        if store.bytes('PRIORITIES.md')!=raw:
            raise Conflict('board changed during render')
        store.write('PRIORITIES.md',new,expected=raw)
        store.save(receipt,{'allowed':[target]})
    return {'revision':sha(raw),'result_revision':sha(new),'markdown':new.decode()}


def board_directives(raw):
    """Accept explicit, typed operator instructions outside the automatic region."""
    result={}
    managed=False
    for line in raw.decode().splitlines():
        if line==BEGIN.decode():
            managed=True
        elif line==END.decode():
            managed=False
        elif not managed and line.startswith('<!-- priority '):
            fields=line.removeprefix('<!-- priority ').removesuffix(' -->').split()
            if not line.endswith(' -->') or len(fields)<2 or not re.fullmatch(r'(issue|pull-request):[1-9]\d*',fields[0]):
                raise RecordError('invalid manual priority directive')
            value=result.setdefault(fields[0],{})
            for token in fields[1:]:
                key,sep,arg=token.partition('=')
                if key=='pin':
                    key='position'
                if key in {'skip','hold','go','promote','demote'} and not sep:
                    value[key]=1 if key in ('promote','demote') else True
                elif key in {'position','level'} and arg.isdecimal():
                    value[key]=int(arg)
                elif key=='until':
                    value[key]=arg+'T23:59:59Z' if len(arg)==10 else arg
                    instant(value[key])
                else:
                    raise RecordError('unknown manual priority directive')
    return result
