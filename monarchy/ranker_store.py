"""Private single-host state for ranking and observed native callbacks."""
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
from urllib.parse import urlsplit

from .backlog_selection import _at, _repo, _references, _unique, _nonfinite
from .preferences import digest
from .records import Conflict, RecordError, _identifier


def instant(value):
    return datetime.fromisoformat(_at(value))


class Store:
    """A trusted operator selects the directory. Payloads never select paths."""

    def __init__(self, home):
        self.root = Path(home)
        if (not self.root.is_absolute() or self.root.resolve() != self.root
                or self.root.is_relative_to(Path(__file__).resolve().parents[1])):
            raise RecordError('ranker needs an absolute private directory outside this checkout')
        mode = self.root.stat()
        if mode.st_uid != os.getuid() or not stat.S_ISDIR(mode.st_mode) or mode.st_mode & 0o077:
            raise RecordError('ranker directory must be private and owned by the current user')

    def path(self, name):
        if Path(name).name != name or name in ('', '.', '..'):
            raise RecordError('invalid ranker filename')
        path = self.root / name
        if path.is_symlink() or path.exists() and not path.is_file():
            raise Conflict('ranker state requires regular files')
        return path

    def bytes(self, name):
        with self.path(name).open('rb') as stream:
            raw = stream.read(32 * 1024 * 1024 + 1)
        if len(raw) > 32 * 1024 * 1024:
            raise RecordError('ranker input exceeds its bound')
        return raw

    def read(self, name):
        return json.loads(self.bytes(name), object_pairs_hook=_unique, parse_constant=_nonfinite)

    def write(self, name, data, expected=None):
        target = self.path(name)
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                if expected is not None and self.bytes(name)!=expected:
                    raise Conflict('concurrent file revision changed')
                os.replace(stream.name, target)
                directory = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                Path(stream.name).unlink(missing_ok=True)

    def save(self, name, value):
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
        if len(raw) > 32 * 1024 * 1024:
            raise RecordError('ranker state exceeds its bound')
        self.write(name, raw + b'\n')

    @contextmanager
    def lock(self, *, initialize=False):
        marker=self.path('initialized')
        if marker.exists():
            if self.bytes('initialized')!=b'monarchy-ranker-v1\n':
                raise Conflict('ranker state marker changed')
        elif not initialize:
            raise Conflict('ranker directory has not been initialized')
        elif any(path.name!='ranker.lock' for path in self.root.iterdir()):
            raise Conflict('initialize an empty private directory')
        with self.path('ranker.lock').open('ab') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    def lanes(self):
        # Initialization is explicit. Losing the authoritative file holds reads.
        value = self.read('lanes.json')
        if value.get('version') != 1 or digest(value['receipts']) != value['digest']:
            raise Conflict('lane registry failed its integrity check')
        if materialize(value['receipts']) != value['attempts']:
            raise Conflict('lane registry projection differs from receipts')
        return value

    def initialize(self):
        with self.lock(initialize=True):
            if self.path('lanes.json').exists():
                return self.lanes()
            if self.path('initialized').exists():
                raise Conflict('missing lane registry requires recovery')
            self.write('initialized', b'monarchy-ranker-v1\n')
            self.save('lanes.json', projection({}))
            return self.lanes()

    def conflict(self, event, reason):
        name='conflict-'+digest(event)+'.json'
        if not self.path(name).exists():
            self.save(name,{'event':event,'reason':reason})
        raise Conflict(reason)

    def observe(self, origin, events):
        if not isinstance(events, list) or len(events) > 256:
            raise RecordError('expected a bounded set of positive observations')
        with self.lock():
            previous = self.lanes()
            receipts = dict(previous['receipts'])
            for raw in events:
                event = validate_event(origin, raw)
                key = event['receipt']
                if key in receipts and receipts[key] != event:
                    self.conflict(event,'native receipt identity has conflicting content')
                receipts[key] = event
            acknowledged = [e['receipt'] for e in events]
            if receipts == previous['receipts']:
                return {'acknowledged': acknowledged, 'registry_digest': previous['digest']}
            try:
                current = projection(receipts)
            except Conflict as exc:
                self.conflict(events,str(exc))
            self.save('lanes.json', current)
            return {'acknowledged': acknowledged, 'registry_digest': current['digest']}


def validate_event(origin, raw):
    fields = {'project', 'repository', 'kind', 'number', 'environment', 'thread', 'run',
              'link', 'pool', 'event', 'at', 'receipt', 'evidence'}
    if type(raw) is not dict or set(raw) not in (fields,fields|{'members'}):
        raise RecordError('callback requires exact native identity and evidence')
    event = dict(raw, origin=origin)
    if origin not in ('native-mac', 'connect') or raw['pool'] != {'native-mac':'local','connect':'guest'}[origin]:
        raise Conflict('origin and pool disagree')
    for field in ('project','environment','thread','run','receipt','evidence'):
        _identifier(raw[field], field)
    event['repository'] = _repo(raw['repository'])
    _references([{field:raw[field] for field in ('kind','number')}])
    if 'members' in event:
        event['members']=_references(raw['members'])
        if {k:raw[k] for k in ('kind','number')} not in event['members']:
            raise RecordError('native group must include the primary item')
    url = urlsplit(raw['link'])
    if (url.scheme not in ('https','t3','t3-thread','conductor') or not url.netloc or url.username
            or url.password or url.query or any(c.isspace() or c in '()<>[]' for c in raw['link'])):
        raise RecordError('native owner link must be a sanitized absolute link')
    if raw['event'] not in ('accepted','heartbeat','succeeded','failed','cancelled'):
        raise RecordError('only observed native lifecycle events are supported')
    event['at'] = _at(raw['at'])
    return event


def materialize(receipts):
    attempts = {}
    for receipt, event in sorted(receipts.items()):
        identity = {k:v for k,v in event.items() if k not in ('event','at','receipt','evidence')}
        key = digest([event[k] for k in ('origin','environment','thread','run')])
        attempt = attempts.setdefault(key, dict(identity, accepted=None, heartbeat=None, terminal=None))
        if (attempt.get('members') != identity.get('members')
                or any(attempt[k] != v for k,v in identity.items())):
            raise Conflict('native attempt changed project, pool, owner or item')
        kind = event['event']
        phase = kind if kind in ('accepted','heartbeat') else 'terminal'
        observed = {'at':event['at'], 'status':kind, 'receipt':receipt, 'evidence':event['evidence']}
        prior = attempt[phase]
        if prior and phase != 'heartbeat' and (prior['at'],prior['status']) != (observed['at'],kind):
            raise Conflict('native attempt has incompatible lifecycle receipts')
        if prior is None or observed['at'] >= prior['at']:
            attempt[phase] = observed
    for attempt in attempts.values():
        if attempt['accepted'] and attempt['terminal'] and attempt['terminal']['at'] < attempt['accepted']['at']:
            raise Conflict('terminal time precedes accepted start')
        attempt['active'] = bool(attempt['accepted'] and not attempt['terminal'])
    return list(attempts.values())


def projection(receipts):
    return {'version':1, 'receipts':receipts, 'digest':digest(receipts), 'attempts':materialize(receipts)}
