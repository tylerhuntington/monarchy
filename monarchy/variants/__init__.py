"""The opt-in built-in contract. Never load a path named by configuration."""
import hashlib
import json
from pathlib import Path

from ..orders import MARKER, OrdersError, ROLES

ROOT = Path(__file__).with_name('t3')
# Only these role-specific blocks may specialize portable routing. Immutable
# rules and the owner's omission settings stay under the portable renderer.
ROUTING_RULES = {
    'queen': {'delivery.owner-review', 'voice.manual-steps', 'priority.owner-followup',
              'conversation.owner-controls', 'voice.plain-language', 'review.visible-evidence'},
    'secretary': {'delivery.supervision', 'priority.followup', 'coordination.owner-channel',
                  'backlog.selection', 'backlog.capacity-review', 'review.readiness'},
    'worker': {'worker.report-route', 'delivery.worker-return', 'worker.durable-closeout'},
}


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
            if not text.startswith('<!-- rule:t3.issue-parent.' + role + ' -->\n') or len(raw) > 5120:
                raise OrdersError('invalid T3 standing order')
            rules[role] = hashlib.sha256(raw).hexdigest()
        if spec != {'id': 't3', 'version': 1, 'rules': rules}:
            raise OrdersError('T3 contract differs from its manifest')
        return {'id': profile, 'manifest_sha256': hashlib.sha256(manifest).hexdigest(), 'rules': rules}
    except (OSError, UnicodeError, ValueError) as exc:
        raise OrdersError('built-in runtime contract is unavailable or altered') from exc


def apply_fragment(role, selection, selected):
    if contract(selection['id']) != selection:
        raise OrdersError('runtime contract differs from the approved pin')
    raw = (ROOT / (role + '.md')).read_bytes()
    if hashlib.sha256(raw).hexdigest() != selection['rules'][role]:
        raise OrdersError('runtime order differs from the approved pin')
    text = raw.decode()
    markers = list(MARKER.finditer(text))
    blocks = {}
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        blocks[marker.group(1)] = text[marker.start():end].strip()
    profile_rule = 't3.issue-parent.' + role
    if len(markers) != len(blocks) or set(blocks) != ROUTING_RULES[role] | {profile_rule}:
        raise OrdersError('unexpected T3 routing rule')
    result = []
    for rule, block in selected:
        text = blocks.get(rule, block)
        if role == 'queen' and rule in {'invariant.backlog-admission', 'invariant.check-custody',
                                        'invariant.one-writer', 'invariant.agent-names'}:
            # Preserve each mandatory rule and identify the seat that performs
            # these operational duties. The Queen receives verified outcomes.
            marker, body = text.split('\n', 1)
            text = marker + '\nThe Emissary enforces these duties through the responsible seats:\n' + body
        result.append((rule, text))
    return result + [(profile_rule, blocks[profile_rule])]
