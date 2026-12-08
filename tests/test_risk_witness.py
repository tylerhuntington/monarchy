"""Individually runnable offline acceptance cases. No native transport is available here."""
from dataclasses import replace
import tempfile
import unittest

from risk_witness import MockPicker, PickerEvent, Release, Witness, sample_policy


class WitnessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.event = PickerEvent()
        self.release = Release()
        self.witness = Witness(temp.name, sample_policy(), MockPicker(self.event))

    def check(self, expected, **attempt):
        self.assertEqual(self.witness.attempt(self.release, **attempt), expected)
        self.assertEqual(self.witness.attempts()[-1]['result'], expected)

    def picker(self, **changes):
        self.witness.picker = MockPicker(replace(self.event, **changes))

    def test_permitted_logged_attempt(self):
        self.check('permitted')
        self.assertEqual(len(self.witness.attempts()), 1)
        row = self.witness.attempts()[0]
        self.assertEqual((row['event'], row['release'], row['rollout'], row['target'], row['seat']),
                         (self.event.event_id, self.release.release, self.release.rollout,
                          self.release.target, 'sample-kiln-seat'))

    def test_replay(self):
        self.check('permitted')
        self.check('replay')
        self.assertEqual(len(self.witness.attempts()), 2)

    def test_wrong_seat(self):
        self.check('wrong-seat', seat='sample-potter-seat')

    def test_missing_authenticated_event(self):
        self.witness.picker = MockPicker(None)
        self.check('missing-authenticated-event')

    def test_wrong_channel(self):
        self.picker(channel='sample-updates')
        self.check('wrong-channel')

    def test_wrong_human(self):
        self.picker(human='sample-visitor')
        self.check('wrong-human')

    def test_different_release(self):
        self.picker(release='sample-ceramic-9')
        self.check('different-release')

    def test_different_rollout(self):
        self.picker(rollout='sample-wheel-5')
        self.check('different-rollout')

    def test_vague_answer(self):
        self.picker(answer='looks promising')
        self.check('vague-answer')

    def test_expired(self):
        self.check('expired', now=self.event.issued_at + 17 * 60)

    def test_future(self):
        self.check('future', now=self.event.issued_at - 1)

    def test_wrong_target(self):
        self.picker(target='amber-kiln')
        self.release = replace(self.release, target='amber-kiln')
        self.check('wrong-target')

    def test_not_waiting(self):
        self.release = replace(self.release, waiting=False)
        self.check('not-waiting')

    def test_self_approval(self):
        self.release = replace(self.release, requested_by=self.event.human)
        self.check('self-approval')

    def test_missing_prerequisite(self):
        self.witness.stage_receipts.clear()
        self.check('missing-prerequisite')
