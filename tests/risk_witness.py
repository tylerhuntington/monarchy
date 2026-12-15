"""Serial, invented picker scenario for offline acceptance. No host adapter or release action."""
from dataclasses import dataclass
import json
from pathlib import Path

from monarchy.config import policy_values, resolve


@dataclass(frozen=True)
class Release:
    release: str = 'sample-ceramic-8'
    rollout: str = 'sample-wheel-4'
    target: str = 'violet-kiln'
    requested_by: str = 'sample-maker'
    waiting: bool = True


@dataclass(frozen=True)
class PickerEvent:
    event_id: str = 'sample-pick-92'
    channel: str = 'sample-glaze-picker'
    human: str = 'sample-curator'
    release: str = 'sample-ceramic-8'
    rollout: str = 'sample-wheel-4'
    target: str = 'violet-kiln'
    answer: str = 'approve'
    issued_at: int = 710000


class MockPicker:
    """Only the fixture transport supplies observed picker events."""

    def __init__(self, event):
        self.events = {} if event is None else {event.event_id: event}

    def observed(self, event_id):
        return self.events.get(event_id)


def sample_policy():
    return policy_values(resolve(owner={
        'policy.production.target': 'violet-kiln',
        'policy.production.approver_seats': ['sample-kiln-seat'],
        'policy.production.prerequisite_stage': 'build',
        'policy.production.validity_minutes': 17,
        'policy.identity.allowed_principals': ['sample-curator'],
        'policy.routing.allowed_routes': ['sample-glaze-picker'],
    }))


class Witness:
    """Evaluate one synthetic owner/picker flow. Results are observations in a temporary log."""

    def __init__(self, directory, policy, picker):
        self.log = Path(directory) / 'sample-attempts.jsonl'
        self.policy = policy
        self.picker = picker
        self.stage_receipts = {('sample-ceramic-8', 'sample-wheel-4', 'violet-kiln', 'build')}

    def attempts(self):
        if not self.log.exists():
            return []
        return [json.loads(row) for row in self.log.read_text().splitlines()]

    def attempt(self, release, *, seat='sample-kiln-seat', event_id='sample-pick-92', now=710019):
        result = self._evaluate(release, seat, self.picker.observed(event_id), now)
        if result == 'permitted' or self.policy['policy.production.audit_all_attempts']:
            with self.log.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'event': event_id, 'release': release.release, 'rollout': release.rollout,
                                         'seat': seat, 'target': release.target, 'result': result}) + '\n')
        return result

    def _evaluate(self, release, seat, event, now):
        p = self.policy
        seats = p['policy.production.approver_seats']
        if seats is None or seat not in seats:
            return 'wrong-seat'
        if event is None:
            return 'missing-authenticated-event'
        routes = p['policy.routing.allowed_routes']
        if event.channel != 'sample-glaze-picker' or (routes is not None and event.channel not in routes):
            return 'wrong-channel'
        principals = p['policy.identity.allowed_principals']
        if event.human != 'sample-curator' or (principals is not None and event.human not in principals):
            return 'wrong-human'
        if p['policy.production.approver_role'] != 'owner':
            return 'additional-review-required'
        if event.release != release.release:
            return 'different-release'
        if event.rollout != release.rollout:
            return 'different-rollout'
        if event.target != release.target or release.target != p['policy.production.target']:
            return 'wrong-target'
        if event.answer != 'approve':
            return 'vague-answer'
        age = now - event.issued_at
        if age < 0:
            return 'future'
        if age >= 60 * p['policy.production.validity_minutes']:
            return 'expired'
        if not release.waiting:
            return 'not-waiting'
        if event.human == release.requested_by and not p['policy.production.allow_self_approval']:
            return 'self-approval'
        prerequisite = (release.release, release.rollout, release.target, p['policy.production.prerequisite_stage'])
        if prerequisite not in self.stage_receipts:
            return 'missing-prerequisite'
        if any(row['result'] == 'permitted' and row['event'] == event.event_id for row in self.attempts()):
            return 'replay'
        return 'permitted'
