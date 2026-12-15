"""Disposable offline ranker verification, including real CLI and journal admission."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from monarchy.backlog_selection import GitHubBacklog, select, validate_candidate
from monarchy.config import resolve
from monarchy.preferences import digest
from monarchy.priorities import report
from monarchy.ranker_queue import board
from monarchy.ranker_store import Store
from monarchy.ranking import normalize
from monarchy.records import Conflict, RecordError
from test_backlog_selection import NativeReads, native, PROJECT

NOW=datetime(2030,5,18,12,tzinfo=timezone.utc)
MERGE='b'*40
SESSION='00000008-2222-4222-8222-222222222222'


def at(days=0):
    return (NOW+timedelta(days=days)).isoformat()


def issue(n,**values):
    item=dict(kind='issue',number=n,title=f'Tracked work {n}',body='',createdAt=at(-90),
              updatedAt=at(-1),comments=[],timeline=[],labels=[],historyComplete=True,state='OPEN')
    return item | values


def pr(n,**values):
    return issue(n,kind='pull-request',head=f'branch-{n}',base='main',revision='a'*40,checks='success',mergeable='MERGEABLE',
                 draft=False,lines=50,**values)


def comment(body,days=-1):
    return dict(body=body,at=at(days),actor='reviewer')


def merged(n,**kwargs):
    return issue(n,merges=[dict(at=at(-10),title=f'Fix (#{n})',onDefault=True,revision=MERGE,number=n+100)],**kwargs)


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(self.temp.name)
        self.settings=dict(repository=PROJECT,project='atlas',capacity={'local':3,'guest':2},
                           source='snapshot',default_branch='main',sessions={SESSION:'local'})
        self.reg=dict(repository=PROJECT,paused=False,holds={},do_not_dispatch=[])
        self.store.initialize()
        for name,value in [('ranking',self.settings),('team-registry',self.reg),('verdicts',{}),('overrides',{})]:
            self.store.save(name+'.json',value)

    def data(self,items):
        self.source=dict(repository=PROJECT,as_of=at(),complete=True,items=items)
        self.store.save('snapshot.json',self.source)

    def rank(self,**kwargs):
        return report(self.store,at=at(),**kwargs)[0]

    def table(self):
        return {r['key']:r for r in self.rank()['rows']}

    def cli(self,*args,data=None,check=True):
        return subprocess.run([sys.executable,'-m','monarchy',args[0],'--home',self.temp.name,*args[1:]],
                              input=json.dumps(data),capture_output=True,text=True,check=check)

    def test_park_dependencies_groups_cycles_cross_repository_and_pool(self):
        self.data([issue(2,labels=['parked']),issue(3,blockedBy=[2],labels=['bug']),pr(7,closes=[3]),
                   pr(8)|{'base':'branch-7'},issue(10,updatedAt=at(),guestSafe=True),
                   issue(11,createdAt=at(-30),body='Replaces #10.',labels=['user-reported']),
                   issue(13,body='Depends on #10 and #11.'),issue(15,body='Depends on #16. example/other#2'),
                   issue(16,body='Depends on #15.')])
        table=self.table()
        self.assertGreater(table['issue:2']['BV'],0)
        self.assertIn('issue:2',self.rank()['queue'])
        self.assertIn('issue:2',table['pull-request:7']['blockers'])
        self.assertIn('pull-request:7',table['pull-request:8']['blockers'])
        self.assertEqual(table['issue:11']['members'],['issue:10','issue:11'])
        self.assertEqual(table['issue:11']['pool'],'local')
        self.assertEqual(table['issue:11']['oldest'],at(-90))
        self.assertEqual(table['issue:13']['members'],['issue:13'])
        self.assertEqual(self.rank()['cycles'],[['issue:15','issue:16']])
        self.reg['holds']['2']=dict(kind='operator',reason='wait')
        self.store.save('team-registry.json',self.reg)
        self.assertNotIn('issue:2',self.rank()['queue'])
        self.assertNotIn('pull-request:7',self.rank()['queue'])
        self.data([issue(1),issue(2,blockedBy=[1],labels=['park'])])
        self.assertEqual(self.table()['issue:1']['BV'],0)
        self.reg['holds']={}
        self.store.save('team-registry.json',self.reg)
        self.assertEqual(self.table()['issue:1']['BV'],.5)

    def test_cached_group_verdict_requires_both_current_digests(self):
        items=[issue(10),issue(11,createdAt=at(-30))]
        self.data(items)
        key=digest(sorted(digest(i) for i in normalize(self.source).values()))
        self.store.save('verdicts.json',{key:dict(independent=True,confidence=.85,same_intent=True)})
        self.assertEqual(len(self.table()),1)
        items[0]['body']='New remaining scope'
        self.data(items)
        self.assertEqual(len(self.table()),2)

    def test_queue_hold_classification_examples(self):
        cases=[('', 'merge-gate'),('Do not merge until the operator decides the scope.','work-hold'),
               ('Do not land without approval.','merge-gate'),('<!-- acme-d12-park:100:successor=200 -->','fold-in'),
               ('Waits for #901 to merge.','named-blocker'),('Rebased after merged #902.','merge-gate'),
               ('A separate operator decision is still pending on the API shape.','unclear'),
               ('Needs the owner sign-off gallery before merge.','merge-gate')]
        for body,expected in cases:
            with self.subTest(body=body):
                self.data([pr(100,body=body,labels=['queue:hold']),pr(901)])
                self.assertEqual(self.rank()['holds']['pull-request:100'],expected)
        for mode,eligible in [('hold',False),('gate',True)]:
            self.settings['queue_hold']={'mode':mode}
            self.store.save('ranking.json',self.settings)
            self.assertEqual('pull-request:100' in self.rank()['queue'],eligible)
        self.reg['do_not_dispatch']=[{'target':100,'reason':'stop'}]
        self.store.save('team-registry.json',self.reg)
        self.assertNotIn('pull-request:100',self.rank()['queue'])

    def test_history_examples_and_out_of_window_signal(self):
        reopen=[dict(event='ReopenedEvent',at=at(-1),actor='reviewer')]
        cases=[({},'verify-close'),({'body':'Accept on staging'},'deployed-acceptance'),
               ({'body':'Accept on staging','comments':[comment('Verified on staging revision web-42; all criteria passed.')]},'verify-close'),
               ({'timeline':reopen,'comments':[comment('no record of a staging check')]},'deployed-acceptance'),
               ({'comments':[comment('cleanup and reconcile remain incomplete; then prove deployed acceptance')]},'finish-remaining'),
               ({'comments':[comment('picked up by lane-7',-3)]},'verify-close'),
               ({'timeline':reopen,'comments':[comment('regression in export')]},'finish-remaining'),
               ({'comments':[comment('staging acceptance',-25)]+[comment(f'update {n}') for n in range(6)]},'verify-close')]
        for values,expected in cases:
            with self.subTest(values=values):
                self.data([merged(500,**values)])
                row=self.table()['issue:500']
                self.assertEqual(row['rule_work'],expected)
                self.assertEqual(row['work'],'deployed-acceptance' if expected=='verify-close' else expected)
                self.assertIn('check-verdict',row['flags'])
                if expected=='deployed-acceptance':
                    self.assertEqual((row['pool'],row['parts']['F'],row['parts']['S']),('local',10,2))
                    self.assertIn('waits-on-deploy',row['flags'])
                if 'picked up' in str(values):
                    self.assertIn('check-owner',row['flags'])
        self.data([issue(500),merged(510,comments=[comment('Merged #511 supplies receipts, but #500 acceptance and cleanup remain incomplete.')])])
        self.assertIn('issue:500',self.table()['issue:510']['blockers'])
        self.data([merged(500,historyComplete=False)])
        self.assertNotIn('issue:500',self.rank()['queue'])

    def test_batching_approval_revalidation_decline_and_deployment(self):
        items=[merged(n,requiredCriteria=['export']) for n in range(1,27)]
        self.data(items)
        digests={k:digest(i) for k,i in normalize(self.source).items()}
        proof=dict(confirmed_type='verify-close',result='verified-done',evidence='receipt-export',
                   at=at(),revision=MERGE,passed=['export'],checksPassed=True)
        verdicts={h:dict(proof,evidence='proof-'+k) for k,h in digests.items() if k!='issue:26'}
        self.store.save('verdicts.json',verdicts)
        self.assertEqual(list(map(len,self.rank()['batches']['verified_done'])),[20,5])
        self.store.save('approvals.json',{})
        cmd=('priorities','proposal','issue:1','--approval','a','--at',at())
        self.assertNotEqual(self.cli(*cmd,check=False).returncode,0)
        ranked=self.rank(save=True)
        batch=ranked['batches']['verified_done'][0]
        receipt=dict(owner_receipt='operator-review',run=self.store.read('queue.json')['run'],
                     kind='verified_done',batch=1,batch_digest=digest(batch),
                     approved=[r['item'] for r in batch if r['item']!='issue:2'],struck=['issue:2'])
        self.store.save('approvals.json',{'a':receipt})
        self.assertEqual(json.loads(self.cli(*cmd).stdout)['action'],'propose-completed')
        items[0]['body']='Different'
        self.data(items)
        self.assertNotEqual(self.cli(*cmd,check=False).returncode,0)
        verdicts[digests['issue:2']]=dict(result='close-declined',remaining=['operator follow-up'])
        self.store.save('verdicts.json',verdicts)
        self.assertEqual(self.table()['issue:2']['work'],'finish-remaining')
        item=merged(24,body='Operator acceptance on staging',environment='staging',operatorAcceptance=True,
                    requiredCriteria=['export'],serving={'at':at(),'environment':'staging','revision':MERGE,'ancestors':[]})
        self.data([item])
        key=digest(normalize(self.source)['issue:24'])
        self.store.save('verdicts.json',{key:dict(proof,confirmed_type='deployed-acceptance',
                                                   servingRevision=MERGE,environment='staging',observations={'export':'rendered fixture'})})
        self.assertEqual(len(self.rank()['batches']['staging_acceptance']),1)

    def event(self,origin,status,run='run-a',**values):
        return dict(project='atlas',repository=PROJECT,kind='issue',number=2,environment=origin,thread='thread-1',
                    run=run,link='https://example.invalid/thread-1',pool='local' if origin=='native-mac' else 'guest',
                    event=status,at=at(-1 if status=='accepted' else 0),receipt=origin+'-'+run+'-'+status,evidence='native-1') | values

    def test_concurrent_dispatcher_commands_retries_terminal_first_and_reconciliation(self):
        self.data([issue(2)])
        def send(origin,kind,run,**kw):
            self.cli('dispatcher','event','--origin',origin,'--stdin',data=self.event(origin,kind,run,**kw))
        def active():
            return [a for a in json.loads(self.cli('priorities','lanes').stdout)['attempts'] if a['active']]
        a,b='native-mac','connect'
        self.assertEqual(active(),[])
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures=[executor.submit(send,origin,'accepted',run) for origin,run in [(a,'a'),(b,'b')]]
            for future in futures:
                future.result()
        send(a,'accepted','a')
        self.assertEqual(len(active()),2)
        self.assertNotIn('issue:2',self.rank()['queue'])
        send(a,'succeeded','a')
        send(a,'heartbeat','a')
        send(a,'accepted','a')
        self.assertEqual([v['run'] for v in active()],['b'])
        send(a,'cancelled','c')
        send(a,'accepted','c')
        send(a,'accepted','d')
        send(a,'succeeded','a')
        self.assertEqual({v['run'] for v in active()},{'b','d'})
        for _ in range(2):
            self.cli('dispatcher','reconcile','--origin',b,'--stdin',data=[self.event(b,'failed','b')])
        self.assertEqual([v['run'] for v in active()],['d'])
        for values in [dict(number=7),dict(kind='pull-request'),dict(project='other'),dict(repository='example/other')]:
            self.assertNotEqual(self.cli('dispatcher','event','--origin',a,'--stdin',
                data=self.event(a,'cancelled','d',**values),check=False).returncode,0)
        self.assertNotEqual(self.cli('dispatcher','event','--origin',b,'--stdin',
            data=self.event(b,'accepted','b',number=9),check=False).returncode,0)
        send(a,'failed','d')
        self.assertEqual(active(),[])
        self.assertIn('issue:2',self.rank()['queue'])

    def test_completion_refills_once_after_stale_source_and_applies_current_holds(self):
        origin = 'native-mac'
        self.settings['capacity'] = {'local': 1, 'guest': 0}
        self.store.save('ranking.json', self.settings)
        self.data([issue(1), issue(2), issue(3, labels=['user-reported']),
                   issue(4), issue(5, p0=True, blockedBy=[4]), issue(6)])
        self.cli('dispatcher', 'event', '--origin', origin, '--stdin', data=self.event(origin, 'accepted'))
        busy = self.rank(save=True)
        self.assertEqual(busy['queue'], ['issue:4', 'issue:3', 'issue:1', 'issue:6'])
        prior = self.store.bytes('queue.json')
        self.source['as_of'] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.store.save('snapshot.json', self.source)
        terminal = self.event(origin, 'succeeded')
        cmd = ('dispatcher', 'reconcile', '--origin', origin, '--stdin')
        deferred = json.loads(self.cli(*cmd, data=[terminal]).stdout)
        self.assertEqual(deferred['refill']['status'], 'deferred')
        self.assertEqual(self.store.bytes('queue.json'), prior)
        self.assertFalse(self.store.lanes()['attempts'][0]['active'])

        self.source['as_of'] = datetime.now(timezone.utc).isoformat()
        self.store.save('snapshot.json', self.source)
        self.store.save('overrides.json', {'issue:1': {'hold': True}, 'issue:6': {'position': 1}})
        saved = json.loads(self.cli(*cmd, data=[terminal, terminal]).stdout)['refill']
        queue = self.store.read('queue.json')
        self.assertEqual(saved, {'status': 'saved', 'run': queue['run']})
        self.assertEqual(queue['queue'], ['issue:6', 'issue:4', 'issue:3', 'issue:2'])
        self.assertNotIn('refill', json.loads(self.cli(*cmd, data=[terminal]).stdout))
        self.assertEqual(self.store.read('queue.json'), queue)

    def test_stacked_p0_vehicle_preserves_path_priority_at_refill(self):
        self.data([pr(1, headRepository=PROJECT.upper()), issue(2, p0=True),
                   pr(5, closes=[2]) | {'base': 'branch-1'}, issue(7, labels=['user-reported'])])
        ranked = self.rank()
        row = next(r for r in ranked['rows'] if r['key'] == 'pull-request:1')
        self.assertEqual((row['path'], row['parts']['path'], row['level']), (True, 30, 1))
        self.assertEqual(ranked['queue'], ['pull-request:1', 'issue:7'])

    def test_refill_rechecks_older_group_acceptance_and_linked_prerequisite(self):
        older = merged(1, environment='staging')
        self.data([older, issue(2, body='Replaces #1.', createdAt=at(-1)), issue(3),
                   issue(4, body=f'Depends on https://github.com/{PROJECT}/issues/3')])
        ranked = self.rank()
        self.assertEqual(ranked['queue'], ['issue:3'])
        rows = {r['key']: r for r in ranked['rows']}
        self.assertEqual(rows['issue:2']['flags'], ['check-verdict', 'waits-on-deploy'])
        self.assertEqual(rows['issue:4']['blockers'], ['issue:3'])
        older['serving'] = dict(at=at(), environment='staging', revision=MERGE, ancestors=[])
        self.data([older, issue(2, body='Replaces #1.', createdAt=at(-1))])
        key = digest(normalize(self.source)['issue:1'])
        self.store.save('verdicts.json', {key: dict(confirmed_type='deployed-acceptance', at=at(),
                                                    evidence='synthetic-verification')})
        self.assertEqual(self.rank()['queue'], ['issue:2'])

    def test_native_window_cannot_refill_a_group_with_an_out_of_scope_member(self):
        snap = GitHubBacklog(runner=NativeReads({2: native(2, 'Issue')})).read(
            PROJECT, [dict(kind='issue', number=2)])
        native_item = snap['items'][0]
        self.data([issue(1, body='Duplicate of #2.'), issue(2, createdAt=at(-1),
                   updatedAt=native_item['updated_at'], title='Example tracked work',
                   body='A bounded implementation.')])
        self.source['as_of'] = datetime.now(timezone.utc).isoformat()
        self.store.save('snapshot.json', self.source)
        facts = [dict(reference=dict(kind='issue', number=2), source_digest=native_item['source_digest'],
                      bucket='other-bugs', priority=1, size=1, wanted=True, dependencies=[],
                      dependencies_complete=True, ownership='clear', planned_branch='fix/2',
                      priority_surface=None, evidence_ref='source')]
        self.assertEqual(report(self.store)[0]['queue'], ['issue:2'])
        result = select(snap, resolve(project={'ranking.home': self.temp.name}), facts)
        self.assertIsNone(result['candidate'])
        self.assertEqual(result['held'][0]['reasons'], ['selection-scope-or-custody'])

    def test_group_rank_directives_and_native_identity_survive_refill(self):
        self.data([issue(1), issue(2, createdAt=at(-1), body='Replaces #1.'), issue(3)])
        self.rank(save=True)
        self.store.save('overrides.json', {'issue:1': {'level': 1, 'position': 1}})
        row = self.table()['issue:2']
        self.assertEqual((row['level'], row['position']), (1, 1))
        members = [{'kind': 'issue', 'number': n} for n in (1, 2)]
        origin = 'native-mac'
        start = self.event(origin, 'accepted', members=members)
        end = self.event(origin, 'succeeded', at=at(-1), members=members)
        self.store.observe(origin, [start])
        with self.assertRaises(Conflict):
            self.store.observe(origin, [self.event(origin, 'succeeded')])
        self.assertNotIn('issue:2', self.rank()['queue'])
        self.store.observe(origin, [end])
        self.assertIn('issue:2', self.rank()['queue'])

    def test_markdown_revision_manual_unicode_and_crlf(self):
        self.data([issue(2)])
        raw='## P0\r\nManual café\r\n<!-- ranker:begin v1 -->\r\n<!-- ranker:end -->\r\n## Waiting on operator\r\n- Notes\r\n'.encode()
        self.store.write('PRIORITIES.md',raw)
        preview=board(self.store,self.rank())
        self.assertEqual(self.store.bytes('PRIORITIES.md'),raw)
        first=board(self.store,self.rank(),preview['revision'],True)
        generated=self.store.bytes('PRIORITIES.md')
        self.assertTrue(generated.startswith(raw.partition(b'v1 -->')[0]))
        self.assertTrue(generated.endswith(b'## Waiting on operator\r\n- Notes\r\n'))
        self.assertEqual(board(self.store,self.rank(),first['result_revision'],True)['result_revision'],first['result_revision'])
        self.store.write('PRIORITIES.md',generated+b'manual edit')
        with self.assertRaises(Conflict):
            board(self.store,self.rank(),first['result_revision'],True)
        self.store.write('PRIORITIES.md',generated.replace(b'build local',b'edited local'))
        with self.assertRaises(Conflict):
            board(self.store,self.rank())

    def test_normal_selector_changes_order_freeze_and_fresh_hold(self):
        now=datetime.now(timezone.utc)
        values={n:native(n,'Issue') for n in (1,2)}
        snap=GitHubBacklog(runner=NativeReads(values)).read(PROJECT,[dict(kind='issue',number=n) for n in values])
        facts=[dict(reference=dict(kind='issue',number=i['number']),source_digest=i['source_digest'],
                    bucket='other-bugs',priority=1,size=i['number'],wanted=True,dependencies=[],
                    dependencies_complete=True,ownership='clear',planned_branch='fix/'+str(i['number']),
                    priority_surface=None,evidence_ref='source') for i in snap['items']]
        items=[issue(n,createdAt='2025-01-01T00:00:00Z',updatedAt='2026-01-01T00:00:00Z',
                     title='Example tracked work',body='A bounded implementation.') for n in values]
        self.data(items)
        self.source['as_of']=now.isoformat()
        self.store.save('snapshot.json',self.source)
        self.store.save('overrides.json',{'issue:2':{'go':True}})
        config=resolve(project={'ranking.home':self.temp.name})
        self.assertEqual(select(snap,resolve(),facts)['candidate']['number'],1)
        chosen=select(snap,config,facts)['candidate']
        self.assertEqual(chosen['number'],2)
        self.assertEqual(validate_candidate(chosen,snap,config=config),chosen)
        self.reg['holds']['2']=dict(kind='operator',reason='new hold')
        self.store.save('team-registry.json',self.reg)
        with self.assertRaises(Conflict):
            validate_candidate(chosen,snap,config=config)
        self.assertEqual(select(snap,config,facts)['candidate']['number'],1)

    def test_actual_pinned_cli_select_and_dispatcher_journal_admission(self):
        import runpy
        from monarchy.backlog import Backlog
        from monarchy.records import RoyaltyRecords
        example=runpy.run_path(str(Path(__file__).resolve().parents[1]/'examples/ranker-preview.py'))
        with tempfile.TemporaryDirectory() as tmp:
            example['create'](tmp)
            st=Store(tmp)
            result=subprocess.run([sys.executable,'-m','monarchy','--state',tmp+'/royalty.db','backlog','select',
                                   tmp+'/backlog.json',tmp+'/classifications.json'],capture_output=True,text=True,check=True)
            candidate=json.loads(result.stdout)['candidate']
            self.assertEqual(candidate['number'],2)
            snapshot=st.read('backlog.json')
            settings=st.read('ranking.json')
            with RoyaltyRecords(Path(tmp)/'royalty.db') as records:
                backlog=Backlog(records)
                proposal=backlog.propose(example['REPO'],snapshot['references'],owner_message='test-grant',builder_cap=2)
                records.answer_decision(proposal['decision_id'],{'accept':True},expected_revision=proposal['revision'],
                                        owner_message='fixture-approval')
                grant=backlog.apply(proposal['decision_id'])
                owner=example['SESSION']
                task=backlog.bind(dict(task_id='test-ranker',repository=example['REPO'],owner=owner,
                    metadata=dict(brief='Check synthetic state.',binding=dict(session_id=owner,repo=example['REPO'],
                    workspace_id='11111111-1111-4111-8111-111111111111'))),candidate,grant['grant_id'])
                records.create_task(task['task_id'],task['repository'],task['owner'],metadata=task['metadata'])
                settings['sessions'][owner]='guest'
                st.save('ranking.json',settings)
                with self.assertRaises(Conflict):
                    backlog.prepare(task['task_id'],candidate,snapshot)
                settings['sessions'][owner]='local'
                st.save('ranking.json',settings)
                op=backlog.prepare(task['task_id'],candidate,snapshot)
                self.assertFalse(st.lanes()['attempts'])
                event=st.read('native-mac-accepted.json')
                st.observe('native-mac',[event])
                with self.assertRaises(Conflict):
                    records.set_operation_state(op['operation_id'],'in_flight',expected_state='prepared',backlog_snapshot=snapshot)
                st.observe('native-mac',[st.read('native-mac-succeeded.json')])
                self.assertEqual(records.set_operation_state(op['operation_id'],'in_flight',expected_state='prepared',
                                                            backlog_snapshot=snapshot)['state'],'in_flight')

    def test_github_pagination_cutoff_and_meaningful_activity(self):
        from monarchy.ranker_github import GitHubRanking
        def conn(nodes,more=False,cursor=None):
            return dict(nodes=nodes,pageInfo=dict(hasNextPage=more,endCursor=cursor))
        calls=[]
        truncate=False
        fail=False
        def runner(args,**kwargs):
            nonlocal calls
            self.assertEqual(args,['gh','api','graphql','--input','-'])
            request=json.loads(kwargs['input'])
            q,v=request['query'],request['variables']
            self.assertEqual(q.count('{'),q.count('}'))
            self.assertNotIn('mutation',q)
            calls.append(v)
            if 'expr' in v:
                repo=dict(nameWithOwner=PROJECT,defaultBranchRef={'name':'main','target':{'oid':MERGE}},
                          object={'isTruncated':False,'text':json.dumps(self.reg)})
            elif 'c' not in v:
                repo={'issue':dict(number=1,title='Palette export',body='',createdAt=at(-10),updatedAt=at(),
                      state='OPEN',stateReason=None,subIssuesSummary={'completed':0,'total':0},parent=None,
                      labels=conn([{'name':'parked'}]),assignees=conn([]),blockedBy=conn([]),
                      closedByPullRequestsReferences=conn([]))}
            elif 'timelineItems' in q:
                repo={'issue':{'page':conn([])}}
            else:
                c={'body':'Discuss export','createdAt':at(-8),'author':{'login':'reviewer','__typename':'User'}}
                if v['c'] is None:
                    page=conn([c],True,'more')
                elif fail:
                    return subprocess.CompletedProcess(args,1,'','source unavailable')
                elif truncate:
                    page=conn([c],True,str(len(calls)))
                else:
                    page=conn([dict(c,createdAt=at(),author={'login':'robot','__typename':'Bot'})])
                repo={'issue':{'page':page}}
            return subprocess.CompletedProcess(args,0,json.dumps({'data':{'repository':repo}}),'')
        cfg=self.settings | dict(team_registry={'ref':'refs/heads/main','file':'register.json'},
                                 references=[dict(kind='issue',number=1)])
        reader=GitHubRanking(runner)
        source,_=reader.read(PROJECT,cfg)
        self.assertTrue(source['complete'])
        self.assertEqual(len(source['items'][0]['comments']),2)
        self.assertEqual(source['items'][0]['lastActivityAt'],at(-8))
        truncate=True
        self.assertFalse(reader.read(PROJECT,cfg)[0]['complete'])
        fail=True
        with self.assertRaises(RecordError):
            reader.read(PROJECT,cfg)

    def test_floors_fairness_debounce_capacity_and_substitution_bound(self):
        from monarchy.ranker_queue import refill
        self.settings['capacity']={'local':1,'guest':3}
        self.store.save('ranking.json',self.settings)
        items=[issue(n,labels=['bug'],guestSafe=n>5) for n in range(1,20)]
        self.data(items)
        first=self.rank(save=True)
        keys=first['queue']
        rows={r['key']:r for r in first['rows']}
        self.assertEqual(len(keys),10)
        self.assertGreaterEqual(sum(rows[k]['pool']=='guest' for k in keys),4)
        self.assertGreaterEqual(sum(rows[k]['pool']=='local' for k in keys),2)
        items[-1]['labels'].append('systemic')
        self.data(items)
        second=self.rank(save=True)
        self.assertEqual(next(r for r in second['rows'] if r['key']=='issue:19')['level'],2)
        later=(NOW+timedelta(minutes=61)).isoformat()
        self.source['as_of']=later
        self.store.save('snapshot.json',self.source)
        third=report(self.store,at=later,save=True)[0]
        self.assertEqual(next(r for r in third['rows'] if r['key']=='issue:19')['level'],1)
        self.assertLessEqual(len(third['added']),3)
        # Admit a new P0 path immediately, keep the active attempt and its slot frozen.
        items.extend([issue(30,p0=True,blockedBy=[18]),issue(31,parent=30)])
        self.data(items)
        self.store.observe('native-mac',[self.event('native-mac','accepted')])
        last=self.rank()
        self.assertLessEqual(len(last['queue']),9)
        self.assertNotIn('issue:2',last['queue'])
        self.assertTrue(next(r for r in last['rows'] if r['key']=='issue:18')['path'])
        self.assertTrue(next(r for r in last['rows'] if r['key']=='issue:31')['path'])
        self.assertLessEqual(sum(r['level']==1 and not r['reasons'] for r in last['rows']),4)

    def test_sweeps_and_reopen_confirmation_exemptions(self):
        self.data([merged(n,requiredCriteria=['unit']) for n in range(1,30)])
        verdicts={digest(i):dict(confirmed_type='verify-close',evidence='review',at=at()) for i in normalize(self.source).values()}
        self.store.save('verdicts.json',verdicts)
        self.assertEqual(len(self.rank()['sweeps']['local']['members']),15)
        self.assertEqual(self.rank()['sweeps']['local']['total'],35)
        items=[merged(n,state='CLOSED',stateReason=reason,requiredCriteria=['unit']) for n,reason in
               [(1,'NOT_PLANNED'),(2,'COMPLETED'),(3,'DUPLICATE')]]
        items += [merged(4,timeline=[dict(event='ClosedEvent',at=at(-3),actor='synthetic'),
                                      dict(event='ReopenedEvent',at=at(-2),actor='synthetic')])]
        self.data(items)
        verdicts={digest(i):dict(result='verified-done',evidence='check',at=at(),revision=MERGE,checksPassed=True,
                                  passed=['unit']) for i in normalize(self.source).values()}
        self.store.save('verdicts.json',verdicts)
        ds=self.rank()['dispositions']
        self.assertEqual([k for k,v in ds.items() if v['confirmed']],['issue:2'])
        self.assertTrue(ds['issue:4']['reopened_within_72h'])
        self.assertEqual(self.table()['issue:4']['work'],'finish-remaining')
        self.source['as_of']=at(-1)
        self.store.save('snapshot.json',self.source)
        self.assertFalse(self.rank()['dispositions']['issue:2']['confirmed'])
        self.data([pr(40,labels=['security'],deadBase=True)|{'draft':True},
                   pr(41,deadBase=True)|{'draft':True},pr(42,labels=['release-blocker'],deadBase=True)|{'draft':True}])
        self.assertEqual([v['member'] for v in self.rank()['batches']['stale_drafts'][0]],['pull-request:41'])

    def test_deployed_dispatch_fresh_guard_and_exact_bound_group(self):
        import runpy
        from monarchy.backlog import Backlog
        from monarchy.conversation import effective_config
        from monarchy.records import RoyaltyRecords
        example=runpy.run_path(str(Path(__file__).resolve().parents[1]/'examples/ranker-preview.py'))
        with tempfile.TemporaryDirectory() as tmp:
            stamp=example['create'](tmp)
            st=Store(tmp)
            source=st.read('snapshot.json')
            now=datetime.fromisoformat(stamp)
            deployed=source['items'][1]
            deployed.update(merges=[dict(title='Fix export (#2)',number=8,revision=MERGE,onDefault=True,
                                        at=(now-timedelta(days=1)).isoformat())],environment='staging',
                            comments=[dict(at=stamp,actor='reviewer',body='Accept on staging.')],
                            serving=dict(at=stamp,revision='web-42',environment='staging',ancestors=[MERGE]))
            st.save('snapshot.json',source)
            verdict=dict(at=stamp,evidence='independent-verifier',confirmed_type='deployed-acceptance')
            st.save('verdicts.json',{digest(normalize(source)['issue:2']):verdict})
            snapshot=st.read('backlog.json')
            with RoyaltyRecords(Path(tmp)/'royalty.db') as records:
                config=effective_config(records,example['REPO'])
                facts=st.read('classifications.json')
                facts[1]['bucket']='acceptance'
                chosen=select(snapshot,config,facts)['candidate']
                self.assertEqual(chosen['number'],2)
                self.assertEqual(chosen['selection']['ranking']['issue:2']['pool'],'local')
                validate_candidate(chosen,snapshot,config=config)
                deployed['serving']['ancestors']=[]
                st.save('snapshot.json',source)
                st.save('verdicts.json',{digest(normalize(source)['issue:2']):verdict})
                with self.assertRaisesRegex(Conflict,'waits on deploy of #8'):
                    validate_candidate(chosen,snapshot,config=config)
                self.assertEqual(select(snapshot,config,facts)['candidate']['number'],1)

    def test_rank_math_best_path_and_hold_directives(self):
        self.data([issue(1),issue(2,blockedBy=[1]),issue(3,blockedBy=[1]),issue(4,blockedBy=[2,3],p0=True)])
        row=self.table()['issue:1']
        self.assertAlmostEqual(row['BV'],1+.85*5)
        self.assertEqual(row['parts']['path'],30)
        self.assertEqual(row['total'],sum(row['parts'].values()))
        self.store.write('PRIORITIES.md',b'<!-- priority issue:1 skip until=2030-06-01 -->\r\n')
        self.assertNotIn('issue:1',self.rank()['queue'])
        self.store.write('PRIORITIES.md',b'<!-- priority issue:1 skip until=2029-06-01 -->\r\n')
        self.assertIn('expired directive requires review',self.table()['issue:1']['notes'])

    def test_hysteresis_swap_deadband_and_rotating_fairness(self):
        from monarchy.ranker_queue import refill
        self.data([issue(n) for n in range(1,15)])
        data=self.rank()
        rows=data['rows']
        keys=[r['key'] for r in rows[:10]]
        for i,r in enumerate(rows):
            r.update(level=3,total=50 if i<10 else 59)
        # Nine points alone are less than twenty percent.
        self.assertEqual(refill(data,self.settings,{'queue':keys})['queue'],keys)
        for r in rows[10:]:
            r['total']=60
        changed=refill(data,self.settings,{'queue':keys})
        self.assertEqual(len(changed['added']),3)
        for r in rows:
            r.update(total=25,level=2)
        rows[1]['total']=30
        memory={r['key']:{'level':2,'top30':at(-20 if i==13 else -1)} for i,r in enumerate(rows)}
        kept=refill(data,self.settings,{'queue':keys,'memory':memory})['queue']
        self.assertEqual(kept[:2],keys[:2])
        self.assertEqual(kept[-1],'issue:14')

    def test_no_reopen_reaches_verify_and_older_claim_is_annotated(self):
        for reason in ('regression','no record of production check','cleanup remains incomplete',''):
            for delta in (-7,-2,0):
                self.data([merged(24,timeline=[dict(event='ReopenedEvent',actor='reviewer',at=at(delta))],
                                  comments=[comment(reason,delta),comment('picked up by lane-4',-15)])])
                row=self.table()['issue:24']
                self.assertNotEqual(row['work'],'verify-close')
                self.assertTrue(any(note.startswith('stale pickup') for note in row['notes']))
                self.assertNotIn('check-owner',row['flags'])

    def test_delivery_refill_respects_ranked_order_and_pool_slots(self):
        import runpy
        from monarchy.backlog import Backlog
        from monarchy.delivery import Delivery
        from monarchy.records import RoyaltyRecords
        example=runpy.run_path(str(Path(__file__).resolve().parents[1]/'examples/ranker-preview.py'))
        with tempfile.TemporaryDirectory() as tmp:
            example['create'](tmp)
            st=Store(tmp)
            source=st.read('snapshot.json')
            source['items'][0]['guestSafe']=False
            st.save('snapshot.json',source)
            with RoyaltyRecords(Path(tmp)/'royalty.db') as records:
                backlog=Backlog(records)
                proposal=backlog.propose(example['REPO'],owner_message='scope',builder_cap=3)
                records.answer_decision(proposal['decision_id'],{'accept':True},expected_revision=1,owner_message='grant')
                backlog.apply(proposal['decision_id'])
                delivery=Delivery(records)
                req=dict(project=example['REPO'],host='test-host',revision=0,event='first-scan',
                         wake={'kind':'reconciliation','ref':'native-scan'},capability='synthetic',
                         snapshot=st.read('backlog.json'),classifications=st.read('classifications.json'),occupied=[])
                accepted = st.read('native-mac-accepted.json') | {'number': 99}
                terminal = st.read('native-mac-succeeded.json') | {'number': 99}
                def send(event):
                    result = subprocess.run(
                        [sys.executable, '-m', 'monarchy', '--state', tmp+'/royalty.db', 'dispatcher',
                         '--home', tmp, 'event', '--origin', 'native-mac', '--stdin'],
                        input=json.dumps(event), capture_output=True, text=True, check=True)
                    return json.loads(result.stdout)

                send(accepted)
                self.assertEqual(delivery.record('refill', req)['selected'], [])
                self.assertEqual(report(st, save=True)[0]['queue'], ['issue:2', 'issue:1'])
                saved = send(terminal)['refill']
                self.assertEqual(saved['run'], st.read('queue.json')['run'])
                self.assertNotIn('refill', send(terminal))
                wake = req | dict(revision=1, event='return', wake={'kind':'worker-return','ref':terminal['receipt']})
                occupied = wake | dict(occupied=[example['SESSION']])
                self.assertEqual(delivery.record('refill', occupied)['selected'], [])
                released = wake | dict(revision=2, event='census-cleared')
                self.assertEqual(delivery.record('refill', released)['selected'], [2])
                self.assertTrue(delivery.record('refill', released)['replayed'])
                self.assertEqual(delivery.record('refill', wake | dict(revision=3, event='rescan'))['selected'], [])
                lanes = delivery.state(example['REPO'])['lanes']
                self.assertEqual([(lane['number'], lane['pool']) for lane in lanes], [(2, 'local')])

    def test_public_queue_hold_mode_changes_only_the_enabled_order(self):
        cfg=resolve(project={'ranking.home':self.temp.name,'ranking.queue_hold.mode':'hold'})
        self.data([pr(7,labels=['queue:hold'])])
        held=report(self.store,at=at(),config=cfg)[0]
        self.assertEqual(held['mode'],'hold')
        self.assertEqual(held['queue'],[])
        gate=resolve(project={'ranking.home':self.temp.name,'ranking.queue_hold.mode':'gate'})
        self.assertEqual(report(self.store,at=at(),config=gate)[0]['queue'],['pull-request:7'])
        self.assertEqual(self.rank()['mode'],'classify')

    def test_revised_hold_examples_and_precedence(self):
        cases=[
            ('Activation requires a separate operator decision; this PR enables no flag.',{},'merge-gate'),
            ('Do not mark ready.',{'comments':[comment('Owner approved this PR at head abc1234 (PR only, no apply).')]},'unclear'),
            ('Release freeze: hold added until the hotfix ships.',{'endedFreezes':['release freeze']},'merge-gate'),
            ('Release freeze: hold added until the hotfix ships.',{},'work-hold'),
            ('Parked under D12 for later requalification.',{},'merge-gate'),
            ('Parked while #901 stays first; resume after #901.',{},'named-blocker'),
            ('Do not apply until operator approval; PR only.',{},'merge-gate'),
            ('This draft is parked while #901 stays first; resume after #901.',{},'named-blocker'),
            ('Do not merge until #902.',{},'merge-gate'),
            ('Do not merge until #901.',{},'work-hold'),
            ('Do not merge. Activation requires a separate operator decision.',{},'work-hold'),
            ('Do not merge.',{'bodyConfirmedAt':at(),'comments':[comment('Owner approved this PR.',-10)]},'work-hold'),
        ]
        for body,extra,expected in cases:
            with self.subTest(body=body,extra=extra):
                self.data([pr(100,labels=['queue:hold'],body=body)|extra,pr(901),pr(902)|{'state':'MERGED'}])
                result=self.rank()
                self.assertEqual(result['holds']['pull-request:100'],expected)
                row=next(r for r in result['rows'] if r['key']=='pull-request:100')
                if expected=='named-blocker':
                    self.assertIn('pull-request:901',row['blockers'])
                if expected=='unclear':
                    self.assertIn('check-hold',row['flags'])
                self.assertEqual('pull-request:100' in result['queue'],expected=='merge-gate')
        self.settings['queue_hold']={'retired_premerge_signoff':True}
        self.store.save('ranking.json',self.settings)
        self.data([pr(100,labels=['queue:hold'],body='Needs the owner sign-off gallery before merge.')])
        self.assertIn('pre-merge sign-off retired; needs review and checks',self.table()['pull-request:100']['notes'])
        self.reg['holds']={'100':{'kind':'operator','reason':'review scope'}}
        self.store.save('team-registry.json',self.reg)
        self.assertIn('governed-hold',self.table()['pull-request:100']['reasons'])

    def test_revised_stage_one_and_history_rows(self):
        reopened=[dict(event='ReopenedEvent',at=at(-1),actor='another-reviewer')]
        cases=[
            ('S9',merged(50,body='screenshots in bucket acme-uploads-prod',guestSafe=True),'verify-close'),
            ('S10',merged(50,comments=[comment('still needs an accepted verification handoff on staging')]),'deployed-acceptance'),
            ('S11',merged(50,comments=[comment('preserves retrieval without claiming conformance')]),'verify-close'),
            ('S12',issue(50,comments=[comment('Code is complete. PR #600 merged at noon.')],
                merges=[dict(number=600,title='Unrelated wording',revision=MERGE,at=at(-10),onDefault=True)]),'verify-close'),
            ('S13',issue(50,merges=[dict(number=600,title='test: record reproduction evidence (#50)',revision=MERGE,
                  at=at(-10),onDefault=True)],comments=[comment('PR #600 merged.')]),'build'),
            ('S14',merged(50,timeline=reopened,comments=[comment('Reopened: no record shows the fix verified on staging.')]),'deployed-acceptance'),
        ]
        for case,item,expected in cases:
            with self.subTest(case=case):
                self.data([item])
                row=self.table()['issue:50']
                self.assertEqual(row['stage1'],case!='S13')
                self.assertEqual(row['rule_work'],expected)
                self.assertNotIn('check-owner',row['flags'])
                if expected=='verify-close':
                    self.assertEqual((row['work'],row['parts']['F'],row['parts']['S'],row['pool']),
                                     ('deployed-acceptance',10,2,'local'))
                    self.assertFalse(self.rank()['sweeps'])
                    self.assertIn('check-verdict',row['flags'])
                    proof={row['digest']:dict(confirmed_type='verify-close',at=at(),evidence='readback')}
                    self.store.save('verdicts.json',proof)
                    confirmed=self.table()['issue:50']
                    self.assertEqual((confirmed['parts']['F'],confirmed['parts']['S']),(16,4))
                    self.assertIn('issue:50',self.rank()['sweeps'][confirmed['pool']]['members'])
                    if case=='S9':
                        self.assertEqual(confirmed['pool'],'guest')
                    self.store.save('verdicts.json',{})
        self.data([issue(50,comments=[comment('PR #600 merged.')])])
        row=self.table()['issue:50']
        self.assertTrue(row['stage1'])
        self.assertIn('acceptance-history-incomplete',row['flags'])

    def test_scoped_acceptance_negatives_and_chronology(self):
        cases=[
            ('## Context\nVerify on production.\n## Acceptance criteria\nPass unit tests.',[],'verify-close'),
            ('## Acceptance criteria\nVerify on staging.\n## Notes\nproduction',[],'deployed-acceptance'),
            ('## Acceptance criteria\nStaging. Verify locally.',[],'verify-close'),
            ('## Acceptance criteria\nSee `verify on staging` and https://example.invalid/prove-on-staging',[],'verify-close'),
            ('Accept on staging',[comment('staging revision abc1234 passed but gaps remain')],'deployed-acceptance'),
            ('Accept on staging',[comment('production revision abc1234 passed')],'deployed-acceptance'),
            ('', [comment('still needs acceptance. unrelated code note.')],'deployed-acceptance'),
            ('', [comment('still needs a source change on staging.')],'finish-remaining'),
        ]
        for body,comments,expected in cases:
            with self.subTest(body=body,comments=comments):
                self.data([merged(10,body=body,comments=comments)])
                self.assertEqual(self.table()['issue:10']['rule_work'],expected)
        item=merged(10,timeline=[dict(event='ReopenedEvent',at=at(-15),actor='qa')],
                    comments=[comment('regression in export',-15)])
        self.data([item])
        self.assertEqual(self.table()['issue:10']['rule_work'],'finish-remaining')
        item['comments'].append(comment('Staging revision abc1234 passed.',-2))
        self.data([item])
        self.assertEqual(self.table()['issue:10']['rule_work'],'verify-close')
        item['timeline'].append(dict(event='ReopenedEvent',at=at(-1),actor='qa'))
        item['comments'].append(comment('regression persists',-1))
        self.data([item])
        self.assertEqual(self.table()['issue:10']['rule_work'],'finish-remaining')

    def test_pr_only_systemic_step_one_owned_line_and_removal(self):
        step='check-x-admission'
        gate={'step':step,'revision':'a'*40,'prOnly':True,'message':'rerun after sign-off','evidence':'synthetic-gate-summary'}
        items=[pr(n,failedChecks=['gates'],redGateDigests=[dict(gate,check='gates')]*2)|{'checks':'failure'}
               for n in range(1,6)]
        self.settings['retired_rules']=['pre-merge sign-off']
        self.store.save('ranking.json',self.settings)
        self.data(items)
        ranked=self.rank()
        self.assertEqual(len(ranked['systemic_steps'][step]['prs']),5)
        self.assertTrue(all(r['parts']['V']==6 for r in ranked['rows']))
        raw=b'<!-- ranker:begin v1 -->\r\n<!-- ranker:end -->\r\n## Waiting on operator\r\n- Manual\r\n'
        self.store.write('PRIORITIES.md',raw)
        preview=board(self.store,ranked)
        written=board(self.store,ranked,preview['revision'],True)
        self.assertEqual(written['markdown'].count('(auto, systemic)'),1)
        self.assertIn(step+' failed on 5 open PRs',written['markdown'])
        self.assertEqual(board(self.store,ranked)['result_revision'],written['result_revision'])
        self.settings['retired_rules']=[]
        self.store.save('ranking.json',self.settings)
        self.assertNotIn('(auto, systemic)',board(self.store,self.rank())['markdown'])
        items[2]['state']='CLOSED'
        items[3]['checks']='success'
        items[4]['redGateDigests'][0]['revision']='c'*40
        self.data(items)
        self.assertFalse(self.rank()['systemic_steps'])
        updated=board(self.store,self.rank(),written['result_revision'],True)
        self.assertNotIn('(auto, systemic)',updated['markdown'])
        self.assertIn('- Manual\r\n',updated['markdown'])

    def test_provisional_verify_and_new_acceptance_at_journal_admission(self):
        import runpy
        from monarchy.backlog import Backlog
        from monarchy.conversation import effective_config
        from monarchy.records import RoyaltyRecords
        example=runpy.run_path(str(Path(__file__).resolve().parents[1]/'examples/ranker-preview.py'))
        with tempfile.TemporaryDirectory() as home:
            stamp=example['create'](home)
            st=Store(home)
            src=st.read('snapshot.json')
            item=src['items'][0]
            item.update(merges=[dict(number=600,title='Palette (#1)',at=item['createdAt'],revision=MERGE,onDefault=True)],
                        comments=[dict(actor='qa',at=stamp,body='Screenshots in acme-uploads-prod.')])
            st.save('snapshot.json',src)
            snap=st.read('backlog.json')
            facts=st.read('classifications.json')
            facts[1]['wanted']=False
            with RoyaltyRecords(Path(home)/'royalty.db') as records:
                repo=example['REPO']
                cfg=effective_config(records,repo)
                self.assertIsNone(select(snap,cfg,facts)['candidate'])
                def confirm(work):
                    st.save('verdicts.json',{digest(normalize(src)['issue:1']):dict(
                        confirmed_type=work,at=stamp,evidence='synthetic-verifier')})
                confirm('verify-close')
                chosen=select(snap,cfg,facts)['candidate']
                receipt=chosen['selection']['ranking']['issue:1']
                self.assertEqual((receipt['bucket'],receipt['work'],receipt['pool']),('close-out','sweep','guest'))
                backlog=Backlog(records)
                proposal=backlog.propose(repo,snap['references'],owner_message='synthetic-scope',builder_cap=2)
                records.answer_decision(proposal['decision_id'],{'accept':True},expected_revision=1,owner_message='synthetic-grant')
                grant=backlog.apply(proposal['decision_id'])
                owner=example['SESSION']
                task=backlog.bind(dict(task_id='verify-palette',repository=repo,owner=owner,
                    metadata=dict(brief='Verify synthetic palette.',binding=dict(session_id=owner,repo=repo,
                    workspace_id='11111111-1111-4111-8111-111111111111'))),chosen,grant['grant_id'])
                records.create_task(task['task_id'],repo,owner,metadata=task['metadata'])
                settings=st.read('ranking.json')
                settings['sessions'][owner]='guest'
                st.save('ranking.json',settings)
                op=backlog.prepare(task['task_id'],chosen,snap)
                item['comments'].append(dict(at=stamp,actor='qa',body='Still needs accepted verification on staging.'))
                st.save('snapshot.json',src)
                confirm('deployed-acceptance')
                with self.assertRaisesRegex(Conflict,'waits on deploy of #600'):
                    records.set_operation_state(op['operation_id'],'in_flight',expected_state='prepared',backlog_snapshot=snap)
                self.assertEqual(records.get_operation(op['operation_id'])['state'],'prepared')
                self.assertFalse(st.lanes()['attempts'])

    def test_reader_resolves_only_plain_same_repository_merge_claims(self):
        from monarchy.ranker_github import GitHubRanking
        lookups=[]
        def conn(nodes):
            return dict(nodes=nodes,pageInfo=dict(hasNextPage=False,endCursor=None))
        def runner(args,**kwargs):
            if '--method' in args:
                self.assertIn('GET',args)
                payload={'status':'ahead'}
            else:
                req=json.loads(kwargs['input'])
                q=req['query']
                if 'object(expression:' in q:
                    repo=dict(nameWithOwner=PROJECT,defaultBranchRef={'name':'main','target':{'oid':'c'*40}},
                              object={'isTruncated':False,'text':json.dumps(self.reg)})
                elif 'pullRequest(number:' in q:
                    n=req['variables']['n']
                    lookups.append(n)
                    repo={'pullRequest':dict(number=n,state='MERGED',title='Independent title',mergedAt=at(-4),
                                             mergeCommit={'oid':MERGE},repository={'nameWithOwner':PROJECT})}
                elif 'timelineItems' in q:
                    repo={'issue':{'page':conn([])}}
                elif 'page:comments' in q:
                    repo={'issue':{'page':conn([dict(body='PR #600 merged. `PR #700 merged`. [PR #800 merged](https://example.invalid)',
                        createdAt=at(-1),author=dict(login='qa',__typename='User'))])}}
                else:
                    repo={'issue':dict(number=12,title='Track export',body='',createdAt=at(-10),updatedAt=at(-1),
                        state='OPEN',stateReason=None,subIssuesSummary={'completed':0,'total':0},parent=None,
                        labels=conn([]),assignees=conn([]),blockedBy=conn([]),closedByPullRequestsReferences=conn([]))}
                payload={'data':{'repository':repo}}
            return subprocess.CompletedProcess(args,0,json.dumps(payload),'')
        cfg=self.settings | dict(team_registry={'ref':'refs/heads/main','file':'register.json'},
                                 references=[dict(kind='issue',number=12)])
        src,_=GitHubRanking(runner).read(PROJECT,cfg)
        self.assertEqual(lookups,[600])
        self.data(src['items'])
        r=self.table()['issue:12']
        self.assertEqual((r['stage1'],r['merge_number'],r['rule_work'],r['work']),
                         (True,600,'verify-close','deployed-acceptance'))

    def test_evidence_only_later_merge_never_resets_remaining_work(self):
        i=merged(501,comments=[comment('Migration still needs a source change.',-5)])
        i['merges'].append(dict(at=at(-1),title='chore(export): log evidence (#501)',revision='c'*40,
                                onDefault=True,number=900))
        self.data([i])
        row=self.table()['issue:501']
        self.assertEqual((row['rule_work'],row['merge_number']),('finish-remaining',601))
        self.data([issue(501,merges=[i['merges'][-1]],state='CLOSED',stateReason='COMPLETED',requiredCriteria=['unit'])])
        self.store.save('verdicts.json',{digest(normalize(self.source)['issue:501']):dict(result='verified-done',
            revision='c'*40,evidence='synthetic-read',at=at(),checksPassed=True,passed=['unit'])})
        self.assertFalse(self.rank()['dispositions']['issue:501']['confirmed'])

    def test_native_reader_ingests_scoped_red_gate_and_ended_freeze(self):
        from monarchy.ranker_github import GitHubRanking
        def conn(nodes):
            return dict(nodes=nodes,pageInfo=dict(hasNextPage=False,endCursor=None))
        fields=dict(revision=MERGE,prOnly=True,step='check-x-admission',evidence='gate-read',rule='retired-rule')
        reg=dict(self.reg,facts={f'pull-request:{n}':dict(redGateDigests=[fields],endedFreezes=['release freeze'])
                                 for n in (1,2,3)})
        def runner(args,**kwargs):
            self.assertEqual(args,['gh','api','graphql','--input','-'])
            req=json.loads(kwargs['input'])
            q=req['query']
            if 'object(expression:' in q:
                repo=dict(nameWithOwner=PROJECT,defaultBranchRef={'name':'main','target':{'oid':'d'*40}},
                          object={'isTruncated':False,'text':json.dumps(reg)})
            elif 'page:' in q:
                repo={'pullRequest':{'page':conn([])}}
            else:
                n=req['variables']['n']
                checks={'state':'FAILURE','contexts':conn([dict(name='check-x-admission',conclusion='FAILURE')])}
                repo={'pullRequest':dict(number=n,title=f'Fix palette {n}',body='Release freeze: hold added until the hotfix ships.',
                    createdAt=at(-8),updatedAt=at(),state='OPEN',labels=conn([{'name':'queue:hold'}]),assignees=conn([]),
                    commits={'nodes':[{'commit':{'committedDate':at(-1),'statusCheckRollup':checks}}]},
                    headRefName=f'palette-{n}',headRepository={'nameWithOwner':PROJECT},headRefOid=MERGE,baseRefName='main',
                    baseRef={'name':'main'},isDraft=False,reviewDecision=None,mergeable='MERGEABLE',additions=4,deletions=2,
                    closingIssuesReferences=conn([]))}
            return subprocess.CompletedProcess(args,0,json.dumps({'data':{'repository':repo}}),'')
        self.settings['retired_rules']=['retired-rule']
        self.store.save('ranking.json',self.settings)
        cfg=self.settings | dict(team_registry={'ref':'refs/heads/main','file':'register.json'},
                                 references=[dict(kind='pull-request',number=n) for n in (1,2,3)])
        source,_=GitHubRanking(runner).read(PROJECT,cfg)
        self.data(source['items'])
        report=self.rank()
        self.assertEqual(report['systemic_steps']['check-x-admission']['retired_rules'],['retired-rule'])
        self.assertEqual(set(report['holds'].values()),{'merge-gate'})
        raw=b'Manual\n<!-- ranker:begin v1 -->\n<!-- ranker:end -->\n'
        self.store.write('PRIORITIES.md',raw)
        preview=board(self.store,report)
        written=board(self.store,report,preview['revision'],True)
        self.assertIn('## Waiting on operator\n- (auto, systemic) check-x-admission failed on 3 open PRs',written['markdown'])
        self.assertEqual(written['result_revision'],board(self.store,report)['result_revision'])
