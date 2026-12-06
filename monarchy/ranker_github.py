"""Bounded read-only GitHub adapter for an explicit repository window."""
from datetime import datetime, timezone
import json
import os
import select
import tempfile
import subprocess
import time

from .backlog_selection import _repo, _references, _sha, _unique, _nonfinite
from .ranker_history import claims
from .records import RecordError

PAGE = 'pageInfo{hasNextPage endCursor}'
COMMENTS = 'nodes{body createdAt author{login __typename}}'
TIMELINE = '''nodes{__typename ... on ReopenedEvent{createdAt actor{login}}
... on ClosedEvent{createdAt actor{login}}
... on CrossReferencedEvent{source{... on PullRequest{number title state mergedAt mergeCommit{oid}
baseRefName repository{nameWithOwner}}}}}'''
ISSUE = '''stateReason blockedBy(first:100){nodes{number state stateReason repository{nameWithOwner}} PAGE}
parent{number repository{nameWithOwner}} subIssuesSummary{total completed}
closedByPullRequestsReferences(first:100,includeClosedPrs:true){nodes{number title state mergedAt
mergeCommit{oid} baseRefName repository{nameWithOwner}} PAGE}'''
CHECKS = '''state contexts(first:100){nodes{__typename ... on CheckRun{name conclusion}
... on StatusContext{context state}} PAGE}'''
PR = '''baseRef{name} headRefName headRefOid baseRefName headRepository{nameWithOwner} isDraft additions deletions mergeable reviewDecision
commits(last:1){nodes{commit{committedDate statusCheckRollup{CHECKS}}}}
closingIssuesReferences(first:100){nodes{number repository{nameWithOwner}} PAGE}'''
COMMON = '''number title body createdAt updatedAt lastEditedAt state labels(first:100){nodes{name} PAGE}
assignees(first:100){nodes{login} PAGE}'''


class GitHubRanking:
    def __init__(self, runner=None, clock=time.monotonic):
        self.runner=runner
        self.clock=clock

    def bounded_output(self, args, body):
        # stdin is a private file so a slow reader cannot block our response deadline.
        with tempfile.TemporaryFile() as request:
            request.write((body or '').encode())
            request.seek(0)
            with subprocess.Popen(args,stdin=request,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as child:
                data=bytearray()
                try:
                    while True:
                        timeout=self.deadline-self.clock()
                        if timeout<=0 or not select.select([child.stdout],[],[],timeout)[0]:
                            raise RecordError('ranking source read deadline exceeded')
                        chunk=os.read(child.stdout.fileno(),min(65536,self.bytes_left-len(data)+1))
                        if not chunk:
                            break
                        data.extend(chunk)
                        if len(data)>self.bytes_left:
                            raise RecordError('ranking response exceeds byte budget')
                    status=child.wait(timeout=max(0,self.deadline-self.clock()))
                    return subprocess.CompletedProcess(args,status,data.decode())
                finally:
                    if child.poll() is None:
                        child.kill()

    def request(self, args, body=None):
        remaining=self.deadline-self.clock()
        if remaining<=0 or self.calls>=200:
            raise RecordError('ranking read exceeded request budget')
        self.calls+=1
        try:
            if self.runner is None:
                response=self.bounded_output(args,body)
            else:
                response=self.runner(args,input=body,capture_output=True,text=True,timeout=remaining)
        except subprocess.TimeoutExpired:
            raise RecordError('ranking source read deadline exceeded') from None
        self.bytes_left-=len(response.stdout.encode())
        if response.returncode or self.bytes_left<0:
            raise RecordError('ranking source unavailable or oversized')
        data=json.loads(response.stdout,object_pairs_hook=_unique,parse_constant=_nonfinite)
        if data.get('errors'):
            raise RecordError('ranking source returned partial data')
        return data

    def query(self, query, variables):
        return self.request(['gh','api','graphql','--input','-'],
                            json.dumps({'query':query,'variables':variables}))['data']['repository']

    @staticmethod
    def failures(rollup):
        contexts=(rollup or {}).get('contexts',{})
        return [c.get('name') or c['context'] for c in contexts.get('nodes',[]) if
                c.get('conclusion') in ('FAILURE','TIMED_OUT','ACTION_REQUIRED') or c.get('state') in ('FAILURE','ERROR')]

    def inventory(self,variables,limit):
        refs=[]
        complete=True
        for kind,field in [('issue','issues'),('pull-request','pullRequests')]:
            cursor=None
            seen=set()
            while len(refs)<limit:
                result=self.query('query($o:String!,$r:String!,$c:String){repository(owner:$o,name:$r){'+field+
                    '(first:100,after:$c,states:OPEN){nodes{number} '+PAGE+'}}}',dict(variables,c=cursor))[field]
                page=result['nodes']
                refs.extend(dict(kind=kind,number=n['number']) for n in page[:limit-len(refs)])
                if len(refs)>=limit:
                    complete=False
                if result['pageInfo']['hasNextPage'] is False:
                    break
                cursor=result['pageInfo']['endCursor']
                if not cursor or cursor in seen:
                    raise RecordError('inventory cursor did not advance')
                seen.add(cursor)
        return refs,complete

    def read(self, repository, settings):
        repo=_repo(repository)
        owner,name=repo.split('/')
        self.deadline=self.clock()+60
        self.calls=0
        self.bytes_left=8*1024*1024
        vars={'o':owner,'r':name}
        team=settings['team_registry']
        started=datetime.now(timezone.utc).isoformat()
        result=self.query('''query($o:String!,$r:String!,$expr:String!){repository(owner:$o,name:$r){
            nameWithOwner defaultBranchRef{name target{oid ... on Commit{statusCheckRollup{CHECKS}}}} object(expression:$expr){... on Blob{text isTruncated}}}}'''.replace('CHECKS',CHECKS).replace('PAGE',PAGE),
            dict(vars,expr=team['ref']+':'+team['file']))
        blob=result['object']
        if _repo(result['nameWithOwner'])!=repo or blob['isTruncated'] is not False:
            raise RecordError('invalid governed register')
        registry=json.loads(blob['text'],object_pairs_hook=_unique,parse_constant=_nonfinite)
        if 'repository' in registry and _repo(registry['repository'])!=repo:
            raise RecordError('governed register is foreign')
        registry['repository']=repo
        branch=result['defaultBranchRef']['name']
        if branch!=settings['default_branch']:
            raise RecordError('default branch changed')
        items=[]
        refs,complete=(_references(settings['references']),True) if 'references' in settings else self.inventory(vars,500)
        default_checks=result['defaultBranchRef']['target'].get('statusCheckRollup') or {}
        if default_checks.get('contexts',{}).get('pageInfo',{}).get('hasNextPage'):
            complete=False
        for ref in refs:
            is_pr=ref['kind']=='pull-request'
            field='pullRequest' if is_pr else 'issue'
            base='query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){'+field+'(number:$n){'
            v=dict(vars,n=ref['number'])
            data=self.query(base+(COMMON+(PR if is_pr else ISSUE)).replace('CHECKS',CHECKS).replace('PAGE',PAGE)+'}}}',v)[field]
            i={k:data[k] for k in ('number','title','body','createdAt','updatedAt','state')}
            if i['number']!=ref['number']:
                raise RecordError('foreign ranking item')
            i.update(kind=ref['kind'],repository=repo,historyComplete=True,merges=[],
                     bodyConfirmedAt=data.get('lastEditedAt') or data['createdAt'])
            def nodes(key):
                if data[key]['pageInfo']['hasNextPage'] is not False:
                    i['historyComplete']=False
                return data[key]['nodes']
            i['labels']=[l['name'] for l in nodes('labels')]
            i['assignees']=[a['login'] for a in nodes('assignees')]
            i['size']=next((l[5:].upper() for l in i['labels'] if l.lower().startswith('size:')),None)
            merged={}
            if is_pr:
                commits=data['commits']['nodes']
                commit=commits[-1]['commit'] if commits else {}
                rollup=commit.get('statusCheckRollup') or {}
                if rollup.get('contexts',{}).get('pageInfo',{}).get('hasNextPage'):
                    i['historyComplete']=False
                checks=rollup.get('state','UNKNOWN').lower()
                i.update(head=data['headRefName'],headRepository=(data['headRepository'] or {}).get('nameWithOwner'),
                         revision=data['headRefOid'],base=data['baseRefName'],draft=data['isDraft'],
                         deadBase=data['baseRef'] is None,failedChecks=self.failures(commit.get('statusCheckRollup')),checks=checks,review=data['reviewDecision'],conflict=data['mergeable']=='CONFLICTING',
                         mergeable=data['mergeable'],lastCommitAt=commit.get('committedDate',i['createdAt']),
                         lines=data['additions']+data['deletions'],
                         closes=[n['number'] for n in nodes('closingIssuesReferences') if _repo(n['repository']['nameWithOwner'])==repo])
            else:
                deps=nodes('blockedBy')
                i.update(stateReason=data['stateReason'],blockedBy=[d['number'] for d in deps if
                         _repo(d['repository']['nameWithOwner'])==repo and (d['state'],d['stateReason'])!=('CLOSED','COMPLETED')],
                         epic=data['subIssuesSummary']['total']>0,
                         halfComplete=0<data['subIssuesSummary']['completed']<data['subIssuesSummary']['total'])
                if data['parent'] and _repo(data['parent']['repository']['nameWithOwner'])==repo:
                    i['parent']=data['parent']['number']
                merged={p['number']:p for p in nodes('closedByPullRequestsReferences') if
                        p['state']=='MERGED' and _repo(p['repository']['nameWithOwner'])==repo}
            for key,connection,selection in (
                ('comments','comments(first:100,after:$c)',COMMENTS),
                ('timeline','timelineItems(first:100,after:$c,itemTypes:[REOPENED_EVENT,CLOSED_EVENT,CROSS_REFERENCED_EVENT])',TIMELINE)):
                i[key]=[]
                cursor=None
                seen=set()
                for _ in range(10):
                    query=base.replace('$n:Int!)','$n:Int!,$c:String)')+'page:'+connection+'{'+selection+' '+PAGE+'}}}}'
                    page=self.query(query,dict(v,c=cursor))[field]['page']
                    for node in page['nodes']:
                        if key=='comments':
                            actor=node.get('author') or {}
                            i[key].append(dict(body=node['body'],at=node['createdAt'],actor=actor.get('login','unknown'),
                                               bot=actor.get('__typename')=='Bot'))
                        elif node['__typename']=='CrossReferencedEvent':
                            p=node.get('source') or {}
                            if p.get('state')=='MERGED' and _repo(p['repository']['nameWithOwner'])==repo:
                                merged[p['number']]=p
                        else:
                            i[key].append(dict(event=node['__typename'],at=node['createdAt'],actor=(node['actor'] or {})['login']))
                    if page['pageInfo']['hasNextPage'] is False:
                        break
                    cursor=page['pageInfo']['endCursor']
                    if not cursor or cursor in seen:
                        raise RecordError('pagination cursor did not advance')
                    seen.add(cursor)
                else:
                    i['historyComplete']=False
            if not is_pr:
                for number in sorted(claims(i['comments'],settings.get('acceptance_history',{}))-merged.keys()):
                    candidate=self.query('''query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){
                        pullRequest(number:$n){number title state mergedAt mergeCommit{oid} repository{nameWithOwner}}}}''',
                        dict(vars,n=number))['pullRequest']
                    if candidate and candidate['number']==number and candidate['state']=='MERGED' and _repo(
                            candidate['repository']['nameWithOwner'])==repo:
                        merged[number]=candidate
            for p in merged.values():
                revision=_sha(p['mergeCommit']['oid'])
                default=_sha(result['defaultBranchRef']['target']['oid'])
                comparison=self.request(['gh','api','--method','GET',f'repos/{repo}/compare/{revision}...{default}'])
                i['merges'].append(dict(number=p['number'],at=p['mergedAt'],revision=revision,title=p['title'],
                                        onDefault=comparison['status'] in ('identical','ahead')))
            # Only these governed project facts may supplement native source data.
            facts=registry.get('facts',{}).get(ref['kind']+':'+str(ref['number']),{})
            for key in ('serving','environment','operatorAcceptance','requiredCriteria','guestSafe','owner',
                        'p0','reports','acceptanceComplete','landedStack','paths','alert','plan','siblingOrder','endedFreezes','redGateDigests'):
                if key in facts:
                    i[key]=facts[key]
            i['lastActivityAt']=max([i['createdAt'],i.get('lastCommitAt',i['createdAt'])]+[
                c['at'] for c in i['comments'] if not c['bot'] and c['body'].strip()])
            items.append(i)
        return {'repository':repo,'as_of':started,'mainFailures':self.failures(result['defaultBranchRef']['target'].get('statusCheckRollup')),
                'complete':complete and all(i['historyComplete'] for i in items),'items':items},registry
