"""One explicit Emissary pass over durable royalty records. No background loop."""
import hashlib
import json
import re
import uuid

from .records import Conflict, RecordError, StaleGeneration, routing_metadata
from .conductor import prepare_message, prepare_session


REVISION = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})\Z')


def identity(kind, value):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'monarchy:' + kind + ':' + value))


def answer_operation_id(decision_id, revision):
    return identity('answer-operation', decision_id + ':' + str(revision))


def has_outstanding_worker_work(records):
    """Evaluate the original route under the installation pin's write lock."""
    db = records._connection
    royalty = Royalty(records)
    tasks = db.execute("""SELECT task_id, generation, json_extract(metadata,'$.execution_mode') AS mode
        FROM tasks WHERE json_type(metadata,'$.binding')='object'""")
    for task in tasks:
        action = royalty.status(task['task_id'])['next_action']
        if action not in {'report_result', 'continue_assignment'}:
            return True
        if action == 'continue_assignment' and task['mode'] == 'read-only':
            key = task['task_id'] + ':' + str(task['generation'])
            if db.execute("SELECT 1 FROM operations WHERE operation_id=? AND state='confirmed'",
                          (identity('dispatch-operation', key),)).fetchone():
                return True
    return False


def agent_name(descriptor):
    """Make a readable display name; task and native session identities stay intact."""
    if not isinstance(descriptor, str):
        raise RecordError('00 Agent name must be a nonempty text descriptor')
    value = descriptor.strip().lower()
    if value.startswith('00-'):
        value = value[3:]
    value = re.sub(r'[\W_]+', '-', value).strip('-')
    if not value:
        raise RecordError('00 Agent name needs a purpose descriptor')
    return '00-' + value


def _revision(value):
    if not isinstance(value, str) or not REVISION.fullmatch(value):
        raise RecordError('a full source revision is required')
    return value


class Royalty:
    def __init__(self, records, transport=None):
        self.records = records
        self.transport = transport

    def tick(self, task_id, *, actor='secretary', limit=100):
        """Persist each disposition before consuming its exact claimed event."""
        from .issue_parent import require_portable_transport
        require_portable_transport(self.records)
        actor = 'secretary' if actor == 'emissary' else actor
        claim = self.records.claim_events(actor, task_id, limit=limit)
        if claim is None:
            return {'task_id': task_id, 'consumed': 0}
        consumed = 0
        for event in claim['events']:
            if event['processed_at'] is not None:
                continue
            payload = event['payload']
            kind = event['kind']
            routine = (kind == 'progress' and payload.get('routine') is True
                       and set(payload) <= {'summary', 'routine', 'evidence', 'next_action', 'status'})
            if not routine:
                outcome = {'kind': kind,
                           'generation': event['generation'], 'source_event': event['event_id'],
                           'report': payload}
                if kind == 'decision':
                    # Old obligations survive reassignment and need explicit disposition.
                    decision_id = identity('decision', event['event_id'])
                    question = payload.get('question')
                    if not isinstance(question, str) or not question.strip():
                        outcome['kind'] = 'malformed_report'
                    else:
                        self.records.open_decision(decision_id, task_id, {
                            'generation': event['generation'], 'question': question,
                            'recommendation': payload.get('recommendation'),
                            'source_event': event['event_id']})
                        outcome['decision_id'] = decision_id
                recipient = 'queen' if 'decision_id' in outcome else 'secretary'
                self.records.record_outcome(identity('triage', event['event_id']), task_id, outcome,
                                            recipient=recipient)
            self.records.ack_events(claim['claim_id'], actor, [event['event_id']])
            consumed += 1
        return {'task_id': task_id, 'consumed': consumed}

    def ingest(self, task_id, native_event_id):
        """Receive a report using native identity, never shared checkout files."""
        from .issue_parent import require_portable_transport
        # The bounded native read and its receipt use the same write lock as profile selection.
        with self.records._transaction():
            require_portable_transport(self.records)
            if self.transport is None:
                raise RecordError('a native transport is required')
            task = self.records.get_task(task_id)
            meta = routing_metadata(task['metadata'])
            binding = meta['binding']
            member = {**binding, 'royalty_id': meta['royalty_id'], 'task_id': task_id,
                      'attempt_id': str(task['generation']), 'role': 'worker'}
            result = self.transport.accept_report(native_event_id, meta['royalty_id'],
                                                   meta['emissary_binding'], {task['owner']: member})
            envelope = result['envelope']
            report = envelope['report']
            from .conversation import effective_config, lint_text
            lint_text(report['summary'], effective_config(self.records, task['repository']), 'reports')
            kind = 'completed' if report['status'] == 'complete' else report['status']
            return self.records._record_event(envelope['report_id'], task_id, task['generation'],
                                              task['owner'], kind, report)

    def inbox(self, *, actor='queen', limit=100):
        # Presentation is not processing. Reopening shows the same pending batch.
        return self.records.present_outcomes('secretary' if actor == 'emissary' else actor, limit=limit)

    @staticmethod
    def notification_policy(prompt_state):
        if prompt_state not in {'open', 'closed', 'unknown'}:
            raise RecordError('prompt state must be open, closed, or unknown')
        return 'available' if prompt_state == 'closed' else 'hold'

    def _outcomes(self, task_id):
        rows = []
        offset = 0
        while True:
            page = self.records.list_outcomes(task_id=task_id, limit=100, offset=offset)
            rows.extend(page)
            if len(page) < 100:
                return rows
            offset += len(page)
            if offset >= 10000:
                raise RecordError('task history exceeds this pass budget; compact with reviewed migration')

    def _all(self, method, **filters):
        rows = []
        for offset in range(0, 10000, 100):
            page = method(limit=100, offset=offset, **filters)
            rows.extend(page)
            if len(page) < 100:
                return rows
        raise RecordError('task history exceeds this pass budget')

    def status(self, task_id):
        task = self.records.get_task(task_id)
        decisions = self._all(self.records.list_decisions, task_id=task_id)
        by_id = {d['decision_id']: d for d in decisions}
        operations = self._all(self.records.list_operations, task_id=task_id)
        active = []
        for operation in operations:
            request = operation['request']
            if operation['state'] in {'prepared', 'failed'}:
                if request.get('generation') != task['generation']:
                    continue
                decision = by_id.get(request.get('decision_id'))
                if decision and request.get('decision_revision') != decision['revision']:
                    continue
            active.append(operation)
        states = {o['state'] for o in active}
        confirmed = {(o['operation_id'], o['request'].get('decision_id'), o['request'].get('decision_revision'))
                     for o in operations if o['state'] == 'confirmed' and o['kind'] == 'send_message'}
        undelivered = [d for d in decisions if d['state'] == 'answered' and
                       (answer_operation_id(d['decision_id'], d['revision']), d['decision_id'],
                        d['revision']) not in confirmed]
        complete = False
        if any(d['state'] == 'pending' for d in decisions):
            next_action, owner = 'owner_decision', 'queen'
        elif states & {'in_flight', 'unknown'}:
            next_action, owner = 'reconcile_delivery', 'secretary'
        elif 'prepared' in states:
            next_action, owner = 'deliver_prepared_operation', 'secretary'
        elif 'failed' in states:
            next_action, owner = 'resolve_failed_delivery', 'secretary'
        elif undelivered:
            stale = any(d['payload'].get('generation') != task['generation'] for d in undelivered)
            next_action = 'reconcile_prior_answer' if stale else 'deliver_answer'
            owner = 'secretary'
        elif self.records.list_events(task_id=task_id, processed=False, limit=1):
            next_action, owner = 'triage_events', 'secretary'
        else:
            outcomes = [o for o in self._outcomes(task_id)
                        if o['payload'].get('generation') == task['generation']]
            latest = outcomes[-1]['payload'] if outcomes else {}
            if latest.get('kind') == 'verified':
                next_action, owner, complete = 'report_result', 'queen', True
            elif latest.get('kind') == 'completed':
                next_action, owner = 'verify_result', 'secretary'
            elif latest.get('kind') in {'blocked', 'failed', 'malformed_report'}:
                next_action, owner = 'resolve_blocker', 'secretary'
            else:
                next_action, owner = 'continue_assignment', task['owner']
        return {'task_id': task_id, 'generation': task['generation'], 'complete': complete,
                'next_action': next_action, 'owner': owner}

    def answer(self, decision_id, answer, *, expected_revision, owner_message):
        """The caller must obtain authority from the host's trusted owner channel.

        This journal records that authority reference; it cannot authenticate a
        person from an arbitrary native CLI userMessage or from a worker report.
        """
        return self.records.answer_decision(decision_id, answer,
                                            expected_revision=expected_revision,
                                            owner_message=owner_message)

    def prepare_dispatch(self, task_id, *, new_session=False, backlog_snapshot=None, idle_source=None):
        with self.records._transaction():
            return self._prepare_dispatch(task_id,new_session=new_session,backlog_snapshot=backlog_snapshot,
                                          idle_source=idle_source)

    def _prepare_dispatch(self, task_id, *, new_session=False, backlog_snapshot=None, idle_source=None):
        task = self.records.get_task(task_id)
        from .issue_parent import require_portable_transport
        require_portable_transport(self.records)
        meta = task['metadata']
        binding = meta['binding']
        from .preferences import admission_check
        admission_check(self.records, task)
        if binding['session_id'] != task['owner'] or binding['repo'] != task['repository']:
            raise Conflict('00 Agent binding differs from the current assignment')
        if not meta.get('authority_ref'):
            raise RecordError('dispatch requires the original user authority reference')
        brief = meta['standing_orders'] + '\n\n' + meta['brief'] if meta.get('standing_orders') else meta['brief']
        key = task_id + ':' + str(task['generation'])
        ids = {'operation_id': identity('dispatch-operation', key),
               'message_id': identity('dispatch-message', key)}
        if new_session:
            operation = prepare_session(task_id, binding['workspace_id'], binding['repo'],
                                        binding['profile'], agent_name(meta.get('agent_name', task_id)), brief,
                                        session_id=binding['session_id'], **ids)
        else:
            operation = prepare_message(task_id, binding, brief, **ids)
        operation['request']['generation'] = task['generation']
        from .backlog import dispatch_fields
        operation['request'].update(dispatch_fields(task))
        if new_session:
            # A stored launch is immutable. A branding change must not replace
            # its original intent or prevent reconciliation of an uncertain send.
            try:
                previous = self.records.get_operation(operation['operation_id'])
            except RecordError:
                previous = None
            if previous is not None and previous['kind'] == operation['kind']:
                comparable = {**previous['request'], 'name': operation['request']['name']}
                if comparable == operation['request']:
                    operation['request'] = previous['request']
        return self.records._prepare_operation(operation['operation_id'], task_id,
                                               operation['kind'], operation['request'],
                                               backlog_snapshot=backlog_snapshot,idle_source=idle_source)

    def prepare_answer(self, decision_id, *, current_head=None):
        decision = self.records.get_decision(decision_id)
        task = self.records.get_task(decision['task_id'])
        if decision['state'] != 'answered':
            raise Conflict('decision has no recorded answer')
        if (decision.get('answered_by') or '').startswith('grant:'):
            from .delegation import Delegation
            Delegation(self.records)._authorize(decision, decision['answer'],
                decision['answered_by'][6:], current_head=current_head)
        if decision['payload']['generation'] != task['generation']:
            raise StaleGeneration('answer belongs to an earlier 00 Agent assignment')
        binding = task['metadata']['binding']
        if binding['session_id'] != task['owner'] or binding['repo'] != task['repository']:
            raise Conflict('00 Agent binding differs from the current assignment')
        key = decision_id + ':' + str(decision['revision'])
        text = json.dumps({'kind': 'monarchy.answer', 'task_id': task['task_id'],
                           'generation': task['generation'], 'decision_id': decision_id,
                           'revision': decision['revision'], 'answer': decision['answer'],
                           'owner_message': decision['owner_message'],
                           'answered_by': decision['answered_by']}, sort_keys=True)
        operation = prepare_message(task['task_id'], binding, text,
                                    operation_id=answer_operation_id(decision_id, decision['revision']),
                                    message_id=identity('answer-message', key))
        operation['request'].update(generation=task['generation'], decision_id=decision_id,
                                    decision_revision=decision['revision'])
        # Preserve an already journaled owner delivery across the provenance
        # migration. New deliveries always serialize answered_by explicitly.
        if decision['answered_by'] == 'owner':
            try:
                previous = self.records.get_operation(operation['operation_id'])
            except RecordError:
                previous = None
            if previous is not None:
                old_request = previous['request']
                try:
                    old_message = json.loads(old_request['text'])
                    if ('answered_by' not in old_message
                            and {**old_message, 'answered_by': 'owner'} == json.loads(text)
                            and {**old_request, 'text': text} == operation['request']):
                        operation['request'] = old_request
                except (KeyError, TypeError, ValueError):
                    pass
        return self.records.prepare_operation(operation['operation_id'], operation['task_id'],
                                               operation['kind'], operation['request'], current_head=current_head)

    def deliver(self, operation_id, *, current_head=None, backlog_snapshot=None):
        from .issue_parent import require_portable_transport
        require_portable_transport(self.records)
        if self.transport is None:
            raise RecordError('a native transport is required')
        operation = self.records.get_operation(operation_id)
        task = self.records.get_task(operation['task_id'])
        request = operation['request']
        if operation['state'] == 'prepared':
            if request.get('route') == 'queen-forward':
                from .conversation import validate_forward
                validate_forward(self.records, operation)
            elif (request.get('generation') != task['generation']
                    or request['binding']['session_id'] != task['owner']):
                raise StaleGeneration('delivery belongs to an earlier 00 Agent assignment')
        if operation['state'] == 'prepared' and 'decision_id' in request:
            decision = self.records.get_decision(request['decision_id'])
            if decision['revision'] != request['decision_revision'] or decision['state'] != 'answered':
                raise Conflict('delivery belongs to a superseded or unanswered decision')
        expected_state = operation['state']
        def persist(value):
            nonlocal expected_state
            saved = self.records.set_operation_state(operation_id, value['state'],
                expected_state=expected_state, result=value['result'], current_head=current_head,
                backlog_snapshot=backlog_snapshot)
            expected_state = value['state']
            return saved
        if operation['kind'] == 'create_session':
            return self.transport.create_session(operation, persist)
        return self.transport.send_message(operation, persist)

    def verify(self, task_id, *, source_revision, observed_revision, reviewer, evidence):
        """Record an independently obtained review tied to the current source.

        The caller supplies actual repository readback and review evidence; this
        function does not invent a review or treat a worker's claim as proof.
        """
        from .issue_parent import require_portable_transport
        require_portable_transport(self.records)
        _revision(source_revision)
        _revision(observed_revision)
        task = self.records.get_task(task_id)
        if source_revision != observed_revision or reviewer == task['owner']:
            raise Conflict('review must be independent and match the current source')
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise RecordError('reviewer identity is required')
        if not isinstance(evidence, dict) or not evidence.get('checks'):
            raise RecordError('verification requires check evidence')
        if self.status(task_id)['next_action'] != 'verify_result':
            raise Conflict('task has unfinished obligations or no current completion report')
        latest = [o for o in self._outcomes(task_id)
                  if o['payload'].get('generation') == task['generation']][-1]['payload']
        if latest['report'].get('source_revision') != source_revision:
            raise Conflict('completion report and review refer to different source revisions')
        payload = {'kind': 'verified', 'generation': task['generation'],
                   'source_revision': source_revision, 'reviewer': reviewer, 'evidence': evidence}
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        return self.records.record_outcome(identity('verification', task_id + ':' + digest), task_id, payload)


# Existing integrations may still import the original coordinator name.
Court = Royalty
