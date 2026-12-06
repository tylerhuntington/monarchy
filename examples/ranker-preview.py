"""Create a self-contained fictitious backlog in an empty, disposable private directory."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from monarchy.backlog_selection import _item
from monarchy.preferences import Preferences, digest
from monarchy.ranker_store import Store
from monarchy.records import RoyaltyRecords


REPO='example/atlas'
SESSION='11111111-2222-4222-8222-222222222222'


def pin_source(layer,data):
    raw=json.dumps(data).encode()
    return dict(layer=layer,repository=REPO if layer=='project' else '',path=layer+'.json',bytes=raw.decode(),
                commit='a'*40,sha256=hashlib.sha256(raw).hexdigest(),
                blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest())


def create(home):
    store=Store(home)
    if any(store.root.iterdir()):
        raise ValueError('preview requires a new empty directory')
    now=datetime.now(timezone.utc)
    at=now.isoformat()
    created=(now-timedelta(days=28)).isoformat()
    settings=dict(project='atlas',repository=REPO,default_branch='main',source='snapshot',
                  capacity={'local':1,'guest':2},sessions={SESSION:'local'})
    store.initialize()
    native=[]
    items=[]
    facts=[]
    refs=[]
    def connection(nodes):
        return dict(nodes=nodes,pageInfo=dict(hasNextPage=False))
    for n,title in [(1,'Choose pen widths'),(2,'Restore the selected palette')]:
        ref=dict(kind='issue',number=n)
        refs.append(ref)
        labels=['parked','user-reported'] if n==2 else []
        i=dict(**ref,state='OPEN',title=title,body='',createdAt=created,updatedAt=created,labels=labels,
               historyComplete=True,comments=[],timeline=[],guestSafe=n==1)
        items.append(i)
        response=dict(__typename='Issue',id='issue-'+str(n),stateReason=None,assignees=connection([]),
                      milestone=None,blockedBy=connection([]),closedByPullRequestsReferences=connection([]),
                      **{k:i[k] for k in ('state','title','body','updatedAt','number')},
                      labels=connection([dict(name=l) for l in labels]))
        row=_item(REPO,ref,{'data':{'repository':dict(nameWithOwner=REPO,defaultBranchRef={'target':{'oid':'b'*40}},
                                                       issueOrPullRequest=response)}})
        native.append(row)
        facts.append(dict(reference=ref,source_digest=row['source_digest'],bucket='other-bugs',priority=1,
                          size=n,wanted=True,dependencies=[],dependencies_complete=True,ownership='clear',
                          planned_branch='work/issue-'+str(n),priority_surface=None,evidence_ref='fixture'))
    snapshot=dict(repository=REPO,references=refs,items=native)
    store.save('backlog.json',dict(snapshot,observed_at=at,digest=digest(snapshot)))
    store.save('classifications.json',facts)
    store.save('snapshot.json',dict(repository=REPO,items=items,as_of=at,complete=True))
    store.save('team-registry.json',dict(repository=REPO,paused=False,holds={},do_not_dispatch=[]))
    store.save('ranking.json',settings)
    for name in ('verdicts','overrides','approvals'):
        store.save(name+'.json',{})
    store.write('PRIORITIES.md',b'# Priorities\n\n## P0\n\n<!-- ranker:begin v1 -->\n<!-- ranker:end -->\n\n## Waiting on operator\n')
    for origin,pool in [('native-mac','local'),('connect','guest')]:
        for phase in ('accepted','succeeded'):
            event=dict(project='atlas',repository=REPO,kind='issue',number=2,environment=origin+'-test',
                       thread=origin+'-thread',run='attempt-01',pool=pool,event=phase,at=at,
                       receipt=origin+'-01-'+phase,evidence='fixture-'+phase,
                       link='https://example.invalid/threads/'+origin+'-thread')
            store.save(origin+'-'+phase+'.json',event)
    with RoyaltyRecords(store.root/'royalty.db') as records:
        prefs=Preferences(records)
        owner=pin_source('owner',{'voice.zone':'UTC'})
        project=pin_source('project',{'project.repository':REPO,'ranking.home':home})
        for box in prefs.founding(owner,project):
            records.answer_decision(box['decision_id'],{'accept':True},expected_revision=box['revision'],
                                    owner_message='synthetic-founding')
        prefs.pin(owner,project,owner_message='synthetic-pin',monarchy_revision='c'*40)
    return at


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory')
    print(create(parser.parse_args().directory))
