"""Acceptance nominations, scoped deployment evidence and verifier inputs."""
import re

from .ranker_store import instant

STRIP = (r"<code\b[^>]*>.*?</code>", r"```.*?```", r"`[^`]*`", r"!?(?:\[[^\]]*\])\([^)]*\)", r"(?:https?|gs)://\S+")
CLAIM = r"\bPR #(\d+) merged\b"
EVIDENCE_ONLY = r"^(docs|test|chore)(\([^)]*\))?: (record|log|note)\b"
ENV = r"(staging|production|deployed|serving revision|rollout|hosted)"
ACC = r"(accept|verif|prove|proof|qualif|witness|evidence|readback|journey|adjudicat|handoff)"
REMAIN = (r"remains? (incomplete|unresolved|unqualified|distinct|pending|open|outstanding)|"
          r"still (needs|requires|missing)|gaps? (for|remain)|not yet (implemented|done|merged|built|verified)|"
          r"follow-?up (is )?required|ready locally|source slice|is stale|leaves?\b[^.]{0,80}\bpending|"
          r"cleanup (remains?|is pending|outstanding)")
WORK = r"implement|code|source change|\bfix\b|build|migrat|cleanup|reconcil|port\b|scope|disposition|slice|obligation|authori[sz]ation"
RECORD = dict(env=r"\b(staging|production)\b", rev=r"revision|\b[0-9a-f]{7,40}\b", ok=r"verified|accepted|passed")
NEGATIVE = r"no record|stays open|reopened|gaps?|not a fresh|does not (prove|establish)|unqualified|not (yet )?(verified|accepted)"
PICKUP = r"(?<!without )(picked up|this pickup|taking this on|claiming this|lease: own|ready locally|source slice of)"
TRIAGE = r"retains? needs-triage until|until a current owner|for supervisor adjudication|pending (an? |the )?(approved scope|owner decision|operator decision)"


def matches(pattern, text):
    return re.search(pattern, text, re.I)


def clean(text, policy):
    for pattern in (*STRIP, *policy.get('strip', [])):
        text = re.sub(pattern, ' ', text, flags=re.I | re.S)
    return text


def claims(comments, policy):
    pattern = policy.get('stage1_comment_claim', CLAIM)
    return {int(m[1]) for c in comments for m in re.finditer(pattern, clean(c['body'], policy), re.I)}


def deliveries(item, policy):
    pattern = policy.get('evidence_only_pr_title', EVIDENCE_ONLY)
    return sorted((m for m in item.get('merges', []) if not matches(pattern, clean(m['title'],policy).strip())),
                  key=lambda m: instant(m['at']))


def acceptance_section(body):
    """Recognize Markdown acceptance headings and standalone acceptance instructions."""
    lines = []
    level = None
    for line in body.splitlines():
        heading = re.match(r'^\s*(#{1,6})\s+(.+)', line)
        title = (heading[2] if heading else line).strip(' *:_')
        label = re.match(r'^(?:acceptance(?: criteria| requirements| tests)?|definition of done)\b(.*)$', title, re.I)
        if level is not None and ((heading and len(heading[1]) <= level) or
                                  (not heading and not label and re.fullmatch(r'[\w /-]+:',line.strip()))):
            level = None
        if label and (heading or not label[1].strip() or ':' in line):
            level = len(heading[1]) if heading else 6
            lines.append(label[1])
        elif level is not None or re.match(r'^\s*(?:[-*] (?:\[[ xX]\] )?)?(?:(?:owner|operator) )?accept(?:ance)? (?:on|in|at)\b', line,re.I):
            lines.append(line)
    return '\n'.join(lines)


def sentences(text):
    return [s.strip() for s in re.split(r'[.!?;\n]+',text) if s.strip()]


def requirements(item, merge, policy):
    parts = [acceptance_section(clean(item['body'],policy))]
    if merge:
        parts.extend(clean(c['body'],policy) for c in item['comments'] if instant(c['at']) > instant(merge['at']))
    return [s for part in parts for s in sentences(part)
            if matches(policy.get('deployed_env',ENV),s) and matches(policy.get('deployed_acc',ACC),s)]


def endpoint(item, settings):
    if item.get('environment'):
        return item['environment']
    policy = settings.get('acceptance_history',{})
    merges = deliveries(item,policy)
    scoped = requirements(item,merges[-1] if merges else None,policy)
    if any(matches(r'\bproduction\b',s) for s in scoped):
        return 'production'
    return 'staging' if scoped else None


def acceptance(item, verdict, settings):
    policy = settings.get('acceptance_history',{})
    history = item['comments']
    merges = deliveries(item,policy)
    title = set(re.findall(r'\w+',clean(item['title'],policy).lower()))
    claimed = claims(history,policy)
    ignored = {m['number'] for m in item.get('merges',[]) if m not in merges}
    nominated = bool(claimed-ignored or item.get('landedStack') or item.get('acceptanceComplete'))
    for m in merges:
        name = clean(m['title'],policy)
        nominated |= bool(matches(r'(?<![\w/#])#'+str(item['number'])+r'\b',name) or
                          title and len(title.intersection(re.findall(r'\w+',name.lower()))) >= len(title)/4)
    if not nominated:
        return 'build', [], [], None
    if not item['historyComplete'] or not merges or claimed-{m['number'] for m in item.get('merges',[])}:
        return 'build',['acceptance-history-incomplete'],['nominated; needs confirmed merge and complete history'],None
    merge = merges[-1]
    later = [(instant(c['at']),clean(c['body'],policy)) for c in history if instant(c['at'])>instant(merge['at'])]
    patterns = RECORD | {'not':NEGATIVE} | policy.get('deployed_recorded',{})
    env = endpoint(item,settings)
    records = [at for at,text in later if all(matches(patterns[k],text) for k in RECORD) and
               not matches(patterns['not'],text) and (env is None or matches(r'\b'+re.escape(env)+r'\b',text))]
    reopened = [instant(t['at']) for t in item['timeline'] if t['event']=='ReopenedEvent'
                and not any(at>instant(t['at']) for at in records)]
    remaining = [s for _,text in later for s in sentences(text) if matches(policy.get('remaining_scope',REMAIN),s)]
    if any(matches(policy.get('remaining_work',WORK),s) for s in remaining) or verdict.get('result') in (
            'verified-not-done','close-declined'):
        return 'finish-remaining',[],remaining+verdict.get('remaining',[]),merge
    missing = False
    if reopened and history:
        event = max(reopened)
        nearest = min(history,key=lambda c:abs((instant(c['at'])-event).total_seconds()))
        reason = clean(nearest['body'],policy)
        missing = matches(policy.get('deployed_env',ENV),reason) and matches(r'no record|missing|no .*check|not (yet )?(verified|accepted)',reason)
    if remaining or (requirements(item,merge,policy) and not records) or missing:
        return 'deployed-acceptance',[],remaining,merge
    return ('finish-remaining' if reopened else 'verify-close'),[],[],merge
