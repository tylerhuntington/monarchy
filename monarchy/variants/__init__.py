"""The opt-in built-in contract. Never load a path named by configuration."""
import hashlib
import json
from pathlib import Path

from ..orders import OrdersError, ROLES

ROOT = Path(__file__).with_name('t3')


def contract(profile):
    if profile != 't3':
        raise OrdersError('unknown runtime profile')
    try:
        manifest = (ROOT / 'manifest.json').read_bytes()
        spec = json.loads(manifest)
        rules = {}
        for role in ROLES:
            raw = (ROOT / (role + '.md')).read_bytes()
            text = raw.decode('utf-8')
            if not text.startswith('<!-- rule:t3.issue-parent.' + role + ' -->\n') or len(raw) > 4096:
                raise OrdersError('invalid T3 standing order')
            rules[role] = hashlib.sha256(raw).hexdigest()
        if spec != {'id': 't3', 'version': 1, 'rules': rules}:
            raise OrdersError('T3 contract differs from its manifest')
        return {'id': profile, 'manifest_sha256': hashlib.sha256(manifest).hexdigest(), 'rules': rules}
    except (OSError, UnicodeError, ValueError) as exc:
        raise OrdersError('built-in runtime contract is unavailable or altered') from exc


def fragment(role, selection):
    if contract(selection['id']) != selection:
        raise OrdersError('runtime contract differs from the approved pin')
    raw = (ROOT / (role + '.md')).read_bytes()
    if hashlib.sha256(raw).hexdigest() != selection['rules'][role]:
        raise OrdersError('runtime order differs from the approved pin')
    return 't3.issue-parent.' + role, raw.decode().strip()
