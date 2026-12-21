"""Адресный повтор существующей работы Assessment."""

from uuid import UUID

from Api.assessment import addressing, incidents, participant_opening, passport, retirement, storage as db
from Api.llm.deepseek_gateway import completion_payload
from Api.m5_case_runtime import checksum


_LABELS = {
    'prepare': 'Повторить подготовку',
    'review': 'Повторить рецензирование',
    'dialogue': 'Повторить обработку хода',
    'character': 'Повторить ответ персонажа',
}
_PREPARATION_KINDS = ('prepare', 'review')
_REVIEW_SERIES_FIELDS = ('review_repair', 'review_repair_attempt_token', 'review_transport_retried')
REVIEW_REQUEST_UNCHANGED = 'ASSESSMENT_REVIEW_REQUEST_UNCHANGED'
_STATUSES = {
    'queued': 'Повтор поставлен',
    'running': 'Выполняется',
    'restored': 'Восстановлено',
    'failed_again': 'Новый отказ',
    'obsolete': 'Утратило актуальность',
    'unavailable': 'Повтор недоступен',
}
_REASONS = {
    retirement.ERROR: 'Диалоговая версия программы «Специалист» снята с использования.',
    'ASSESSMENT_NOT_RETRYABLE': 'Для этой ситуации нет однозначной незавершённой работы.',
    'ASSESSMENT_COLLECTION_CLOSED': 'Сбор материала завершён или истекло его время.',
    'ASSESSMENT_ASSIGNMENT_INACTIVE': 'Назначение отозвано или не действует.',
    'ASSESSMENT_RECOVERY_SCOPE_CONFLICT': 'Цель повтора изменилась. Проверьте актуальную карточку.',
    'ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT': 'Этот ключ уже привязан к другому запросу.',
    'ASSESSMENT_RECOVERY_SOURCE_MISSING': 'Сохранённое основание исходной операции недоступно.',
    'ASSESSMENT_RECOVERY_SNAPSHOT_UNAVAILABLE': 'Закреплённый комплект недоступен или несовместим.',
    REVIEW_REQUEST_UNCHANGED: 'Поставщик уже отклонил этот запрос. Повтор станет доступен после исправления запроса.',
}


class Conflict(ValueError):
    def __init__(self, code, **state):
        super().__init__(code)
        self.state = state


def lock_purge(c):
    # Полное удаление организации берёт этот же lock в исключительном режиме.
    c.execute('SELECT pg_advisory_xact_lock_shared(%s)', (8_044_001,))


def assignment_scope(c, identity, *, owner=None, lock=False):
    return c.execute('''SELECT aa.id,aa.organization_id,aa.status,aa.revoked_at
        FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        WHERE a.assessment_id=%s AND (%s::bigint IS NULL
            OR a.owner_user_id=%s AND aa.status='active' AND aa.revoked_at IS NULL)'''
        + (' FOR SHARE OF aa' if lock else ''), (identity, owner, owner)).fetchone()


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _situation(c, row, work):
    return c.execute('''SELECT * FROM assessment_situations
        WHERE situation_id=%s AND assessment_id=%s''',
        (work['situation_id'], row['assessment_id'])).fetchone()


def _work(c, identity, work_id, *, lock=False):
    return c.execute('SELECT * FROM assessment_work WHERE assessment_id=%s AND id=%s'
                     + (' FOR UPDATE' if lock else ''), (identity, work_id)).fetchone()


def _active_scope(c, row, assignment, at):
    from Api.assessment import runtime

    if not active_assignment(assignment):
        return 'ASSESSMENT_ASSIGNMENT_INACTIVE'
    if retirement.retired(row['plan_json'].get('program', {})):
        return retirement.ERROR
    if row['status'] == 'collection_closed' or runtime.clock_state(c, row, at)['expired_at'] is not None:
        return 'ASSESSMENT_COLLECTION_CLOSED'
    return None


def active_assignment(assignment):
    return bool(assignment and assignment['status'] == 'active' and assignment['revoked_at'] is None)


def _snapshot_valid(row, situation):
    source = situation['input_json']
    if not isinstance(source, dict) or checksum(source) != situation['input_checksum']:
        return False
    try:
        plan = row['plan_json']
        position = situation['position']
        entry = plan['route'][position]
        package = source['prompts']
        ref = package['ref']
        if addressing.one_reply(plan):
            original = passport.prepare_input(plan, position, situation['situation_id'])
            return all(source.get(key) == value for key, value in original.items())
        frozen = plan.get('as_prompt_package')
        return (source['operation_id'] == str(situation['situation_id'])
                and source['position'] == position
                and source['case'] == entry['case']
                and source['profile_ref'] == {key: plan['profile'][key] for key in ('id', 'checksum')}
                and source['program'] == plan['program']
                and source['catalog'] == plan['catalog']
                and (ref['version'] not in passport.COMPILED_VERSIONS
                     or source.get('as_structure') == entry.get('as_structure') is not None)
                and (not frozen or ref == frozen)
                and package == passport.prompts(ref['version']))
    except (KeyError, IndexError, TypeError, ValueError, OSError):
        return False


def accepted_work(c, row, situation, work, *, action_state):
    action = c.execute('''SELECT * FROM assessment_actions
        WHERE id=%s AND assessment_id=%s AND situation_id=%s''',
        (work['action_id'], row['assessment_id'], situation['situation_id'])).fetchone()
    if not action or action['state'] != action_state:
        return False
    request = action['request_json']
    if (not isinstance(request, dict) or request.get('kind') not in {'turn', 'submit'}
            or checksum(db.encoded(request)) != action['request_checksum']):
        return False
    turn = c.execute('''SELECT h.sequence_no,h.text,h.recipients FROM assessment_history h
        JOIN assessment_clock_intervals i ON i.assessment_id=%s AND i.situation_id=h.situation_id
            AND i.operation_id=%s AND i.kind='blocking' AND i.ended_at IS NULL
        WHERE h.situation_id=%s AND h.kind='turn' AND h.author='participant'
            AND h.payload->>'request_id'=%s AND h.text<>'' ''',
        (row['assessment_id'], action['id'], situation['situation_id'], action['request_id'])).fetchall()
    if len(turn) != 1 or turn[0]['text'] != request.get('text'):
        return False
    turn = turn[0]
    payload = work['payload']
    source = situation['input_json']
    body = (situation['generated_json'] or {}).get('body')
    if (not isinstance(payload, dict) or not body
            or not addressing.accepted_recipients(source, body, request, turn['recipients'])):
        return False
    if work['kind'] == 'dialogue' and payload.get('phase') in {'after_participant', 'after_submission'}:
        phase = 'after_submission' if request['kind'] == 'submit' else 'after_participant'
        return (payload['phase'] == phase and payload.get('text') == turn['text']
                and payload.get('recipients') == turn['recipients'])
    if request['kind'] != 'turn' or payload.get('trigger_sequence') != turn['sequence_no']:
        return False
    compiled = 'as_structure' in source
    if work['kind'] == 'character':
        if compiled:
            from Api.assessment.compiled_dialogue import valid_character_route

            authorized = valid_character_route(source, payload, turn['recipients'])
        else:
            responders = addressing.legacy_responders(body, turn['recipients'])
            authorized = (isinstance(payload.get('remaining'), list)
                          and all(actor in responders for actor in [payload.get('actor'), *payload['remaining']])
                          and payload.get('recipients') == list(dict.fromkeys(['participant', *turn['recipients']])))
        return (authorized
                and not c.execute('''SELECT 1 FROM assessment_history WHERE situation_id=%s
                    AND kind='turn' AND author=ANY(%s) AND payload->>'action_id'=%s''',
                    (situation['situation_id'], [payload['actor'], *payload['remaining']], str(action['id']))).fetchone())
    if compiled:
        return payload.get('phase') == 'after_responses' and payload.get('recipients') == turn['recipients']
    return (payload.get('phase') == 'after_responses'
            and payload.get('recipients') in (turn['recipients'], list(dict.fromkeys(['participant', *turn['recipients']]))))


def _failed_review_http_400(c, work):
    if work['kind'] != 'review' or work['attempt_token'] is None:
        return None
    attempt = c.execute('''SELECT response_json->'sent' AS sent, response_json->'provider' AS provider
        FROM assessment_llm_attempts WHERE work_id=%s AND attempt_token=%s AND disposition='rejected' ''',
        (work['id'], work['attempt_token'])).fetchone()
    if attempt and incidents.provider_http_status(attempt['provider']) == 400:
        return attempt
    return None


def _review_retry_error(c, source, work):
    from Api.assessment.worker import review_messages

    attempt = _failed_review_http_400(c, work)
    if not attempt:
        return None

    sent = attempt['sent']
    if (not isinstance(sent, dict) or not isinstance(sent.get('messages'), list) or not sent['messages']
            or not all(isinstance(sent.get(key), str) and sent[key] for key in ('provider', 'endpoint', 'model'))):
        return 'ASSESSMENT_RECOVERY_SOURCE_MISSING'
    try:
        previous = completion_payload(sent['model'], sent['messages'], sent['parameters'])
        provider = source['provider']
        messages = review_messages(c, source, work)
        proposed = completion_payload(provider['model'], messages, source['request_parameters'])
    except (KeyError, TypeError, ValueError, OSError):
        return 'ASSESSMENT_RECOVERY_SOURCE_MISSING'
    if (sent['provider'], sent['endpoint'], previous) == (provider['provider'], provider['endpoint'], proposed):
        return REVIEW_REQUEST_UNCHANGED
    return None


def _eligibility(c, row, assignment, situation, work, at):
    stopped = _active_scope(c, row, assignment, at)
    if stopped:
        return stopped
    if (not situation or situation['state'] in {'closed', 'cancelled'} or situation['position'] < row['position']
            or work['state'] != 'failed' or work['attempt'] < 1):
        return 'ASSESSMENT_NOT_RETRYABLE'
    if not isinstance(work['payload'], dict) or not isinstance(situation['input_json'], dict):
        return 'ASSESSMENT_RECOVERY_SOURCE_MISSING'
    if not _snapshot_valid(row, situation):
        return 'ASSESSMENT_RECOVERY_SNAPSHOT_UNAVAILABLE'
    if work['kind'] in _PREPARATION_KINDS:
        if (situation['state'] != 'failed' or situation['presented_at'] is not None or work['action_id'] is not None
                or c.execute('''SELECT 1 FROM assessment_work WHERE situation_id=%s
                    AND kind IN ('prepare','review') AND state IN ('queued','running')''',
                    (situation['situation_id'],)).fetchone()):
            return 'ASSESSMENT_NOT_RETRYABLE'
        if (type(work['payload'].get('generation')) is not int or work['payload']['generation'] < 1
                or (work['kind'] == 'review' and not work['payload'].get('candidate'))):
            return 'ASSESSMENT_RECOVERY_SOURCE_MISSING'
        if work['kind'] == 'review' and work['attempt_token'] is not None:
            return _review_retry_error(c, situation['input_json'], work)
    elif (situation['state'] != 'active' or situation['position'] != row['position']
          or not accepted_work(c, row, situation, work, action_state='failed')):
        return 'ASSESSMENT_RECOVERY_SOURCE_MISSING'
    elif (not situation['generated_json'] or
          checksum(situation['generated_json']) != situation['generated_checksum']):
        return 'ASSESSMENT_RECOVERY_SNAPSHOT_UNAVAILABLE'
    elif c.execute('''SELECT 1 FROM assessment_work WHERE assessment_id=%s AND action_id=%s
        AND state IN ('queued','running')''', (row['assessment_id'], work['action_id'])).fetchone():
        return 'ASSESSMENT_NOT_RETRYABLE'
    return None


def participant_preparation(row, situation):
    if situation['presented_at'] is not None:
        return False
    if participant_opening.enabled(row['plan_json']):
        return row['status'] in {'preparing', 'between'}
    return row['position'] == 0 or row['continue_requested']


def _participant_work(c, row, situation, pending, *, lock=False):
    if pending and pending['state'] == 'failed':
        kinds, action_id = ('dialogue', 'character'), pending['id']
    elif situation['state'] == 'failed' and participant_preparation(row, situation):
        kinds, action_id = _PREPARATION_KINDS, None
    else:
        return None
    candidates = c.execute('''SELECT * FROM assessment_work WHERE assessment_id=%s AND situation_id=%s
        AND kind=ANY(%s) AND state='failed' AND action_id IS NOT DISTINCT FROM %s::uuid ORDER BY id LIMIT 2'''
        + (' FOR UPDATE' if lock else ''),
        (row['assessment_id'], situation['situation_id'], list(kinds), action_id)).fetchall()
    return candidates[0] if len(candidates) == 1 else None


def _retry_error(c, row, assignment, situation, work, at):
    unavailable = _eligibility(c, row, assignment, situation, work, at)
    if unavailable:
        return unavailable
    latest = db.latest_recovery_receipt(c, work['id'])
    if latest and latest['failure_version'] >= work['attempt']:
        return 'ASSESSMENT_NOT_RETRYABLE'
    return None


def participant_target(c, row, situation, pending, at):
    work = _participant_work(c, row, situation, pending)
    if work:
        assignment = assignment_scope(c, row['assessment_id'])
        if not _retry_error(c, row, assignment, situation, work, at):
            return _target(work)
    return None


def _matches(scope, row, work):
    return (scope.get('incident_version') and scope.get('phase') == work['kind']
            and scope.get('assessment_id') == str(row['assessment_id'])
            and scope.get('assignment_id') == row['assignment_id']
            and scope.get('organization_id') == row['organization_id']
            and scope.get('situation_id') == str(work['situation_id'])
            and scope.get('finding', {}).get('evidence', {}).get('operation') == str(work['id']))


def _target(work):
    return db.encoded({'work_id': work['id'], 'situation_id': work['situation_id'],
                       'action_id': work['action_id'], 'failure_version': work['attempt']})


def _status(state, reason=None):
    value = {'state': state, 'label': _STATUSES[state]}
    if reason:
        value['reason'] = reason
    return value


def _live_status(c, work, receipt):
    if work['state'] == 'queued':
        delayed = c.execute('''SELECT 1 FROM preparation_observations WHERE source='assessment_incident'
            AND stage='queue' AND scope_json->>'assessment_id'=%s AND scope_json->>'outcome'='failed'
            AND scope_json->'finding'->'evidence'->>'operation'=%s''',
            (str(work['assessment_id']), str(work['id']))).fetchone()
        return _status('queued', 'Очередь задерживает обработку.' if delayed else None)
    if work['state'] == 'running':
        late = work['lease_until'] is not None and work['lease_until'] <= db.now(c)
        return _status('running', 'Срок обработки истёк, очередь проверяет работу.' if late else None)
    if work['state'] == 'completed' and receipt and work['attempt'] > receipt['failure_version']:
        return _status('restored')
    if work['state'] == 'failed' and receipt and work['attempt'] > receipt['failure_version']:
        return _status('failed_again', incidents.failure_reason(work['error_code']))
    if work['state'] in {'completed', 'cancelled'}:
        return _status('obsolete')
    return None


def operator_projection(c, scope, reference):
    kind = scope.get('phase')
    if kind not in _LABELS:
        return {}
    work_id = _uuid(scope.get('finding', {}).get('evidence', {}).get('operation'))
    identity = _uuid(scope.get('assessment_id'))
    work = _work(c, identity, work_id) if identity and work_id else None
    if not work:
        return {'recovery': _status('unavailable', _REASONS['ASSESSMENT_RECOVERY_SOURCE_MISSING'])}
    try:
        row = db.assessment(c, identity, lock=False)
    except (PermissionError, ValueError):
        return {'recovery': _status('unavailable', _REASONS['ASSESSMENT_RECOVERY_SNAPSHOT_UNAVAILABLE'])}
    if not _matches(scope, row, work):
        return {'recovery': _status('unavailable', _REASONS['ASSESSMENT_RECOVERY_SOURCE_MISSING'])}
    situation = _situation(c, row, work)
    assignment = assignment_scope(c, identity)
    at = db.now(c)
    latest = db.latest_recovery_receipt(c, work_id)
    state = _live_status(c, work, latest)
    if state and state['state'] == 'restored':
        return {'recovery': state}
    stopped = _active_scope(c, row, assignment, at)
    if stopped or (situation and situation['state'] in {'closed', 'cancelled'}):
        return {'recovery': _status('obsolete', _REASONS.get(stopped))}
    if state and state['state'] != 'failed_again':
        return {'recovery': state}
    unavailable = _eligibility(c, row, assignment, situation, work, at)
    if unavailable or scope.get('outcome') != 'failed':
        reason = _REASONS[unavailable or 'ASSESSMENT_NOT_RETRYABLE']
        if state:
            return {'recovery': _status(state['state'], ' '.join(filter(None, (state.get('reason'), reason))))}
        return {'recovery': _status('unavailable', reason)}
    action = {
        'method': 'POST', 'path': f'/users/assessment/{identity}/work/{work_id}/retry', 'label': _LABELS[kind],
        'target': {'problem_reference': reference, **_target(work)},
    }
    warnings = []
    last_failure = next((event for event in reversed(scope.get('history') or [])
                         if isinstance(event, dict) and event.get('outcome') == 'failed'), {})
    diagnostic = last_failure.get('diagnostic') or {}
    if (work['attempt_token'] is not None and diagnostic.get('attempt_token') == str(work['attempt_token'])
            and diagnostic.get('http_status') in (401, 403)):
        warnings.append('Последняя попытка получила отказ в доступе у поставщика. Проверьте доступ перед повтором.')
    if work['action_id']:
        warnings.append('После успешной обработки текущей операции время может продолжить расходоваться.')
    elif situation['position'] == row['position'] and row['continue_requested']:
        warnings.append('После успешного допуска будет выполнен уже запрошенный переход.')
    if warnings:
        action['warning'] = ' '.join(warnings)
    return {'operator_actions': [action], **({'recovery': state} if state else {})}


def retry(c, identity, actor_id, request_id, request, *, problem_reference=None, path_work_id=None, at=None):
    """Проверить и поставить повтор в транзакции вызывающего адаптера."""
    from Api.assessment import problems, runtime

    operator = problem_reference is not None
    actor_kind = 'operator' if operator else 'participant'
    lock_purge(c)
    assignment = assignment_scope(c, identity, owner=None if operator else actor_id, lock=True)
    if assignment is None:
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    row = db.assessment(c, identity, owner=None if operator else actor_id)
    if retirement.retired(row['plan_json'].get('program', {})):
        raise Conflict(retirement.ERROR, recovery=_status('obsolete', _REASONS[retirement.ERROR]))
    at = at or db.now(c)

    def conflict(code, card=None):
        if operator:
            view = operator_projection(c, card['scope_json'], problem_reference) if card else {}
            raise Conflict(code, recovery=view.get('recovery') or _status('unavailable', _REASONS.get(code)))
        raise Conflict(code, runtime=runtime.project(c, row, at))

    def result(receipt):
        projection = {} if operator else runtime.project(c, row, at)
        return {**projection, 'recovery_receipt': receipt}

    fingerprint = checksum(db.encoded([problem_reference, path_work_id, request]))
    previous = db.recovery_receipt(c, identity, actor_kind, actor_id, request_id)
    if previous:
        if previous['request_fingerprint'] != fingerprint:
            conflict('ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT')
        return result(previous['receipt_json'])
    if not operator:
        try:
            legacy = db.receipt(c, row, request_id, request)
        except ValueError:
            conflict('ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT')
        if legacy:
            return legacy['result_json'] or {'action_id': str(legacy['id']), 'state': legacy['state'], 'accepted': True}

    stopped = _active_scope(c, row, assignment, at)
    if stopped:
        conflict(stopped)
    card = None
    if operator:
        card = problems.read(c, problem_reference)
        work = _work(c, identity, path_work_id or _uuid(request.get('work_id')), lock=True)
        if not card or not work or work['kind'] not in _LABELS or not _matches(card['scope_json'], row, work):
            conflict('ASSESSMENT_RECOVERY_SCOPE_CONFLICT')
        if card['scope_json'].get('outcome') != 'failed':
            conflict('ASSESSMENT_NOT_RETRYABLE', card)
        situation = _situation(c, row, work)
        required_fields = _target(work)
    else:
        situation = db.current(c, row)
        if not situation or request.get('expected_position') != row['position']:
            conflict('ASSESSMENT_POSITION_CONFLICT')
        scoped = participant_opening.enabled(row['plan_json'])
        if ((scoped or 'situation_id' in request)
                and str(request.get('situation_id')) != str(situation['situation_id'])):
            conflict('ASSESSMENT_SITUATION_SCOPE_CONFLICT')
        if (scoped or 'expected_revision' in request) and request.get('expected_revision') != situation['revision']:
            conflict('ASSESSMENT_REVISION_CONFLICT')
        work = _participant_work(c, row, situation, runtime.pending_turn(c, row, situation), lock=True)
        if work is None:
            conflict('ASSESSMENT_NOT_RETRYABLE')
        explicit = {'work_id', 'action_id', 'failure_version'}.intersection(request)
        required_fields = _target(work) if scoped or explicit else {}
    if any(db.encoded(request.get(key)) != value for key, value in required_fields.items()):
        conflict('ASSESSMENT_RECOVERY_SCOPE_CONFLICT', card)
    unavailable = _retry_error(c, row, assignment, situation, work, at)
    if unavailable:
        conflict(unavailable, card)

    target = _target(work)
    receipt = {'request_id': request_id, 'assessment_id': str(identity), **target, 'queued_at': at.isoformat(),
               'status': 'queued'}
    db.save_recovery_receipt(c, assessment_id=identity, work_id=work['id'], failure_version=work['attempt'],
                             organization_id=row['organization_id'], actor_kind=actor_kind, actor_user_id=actor_id,
                             request_id=request_id, request_fingerprint=fingerprint, receipt=receipt, at=at)
    # После HTTP 400 продолжаем ту же стадию рецензии, включая её основание коррекции.
    # Иначе сброс отправит первичный запрос и снова приведёт к отклонённой коррекции.
    cleared = _REVIEW_SERIES_FIELDS
    if work['payload'].get('review_repair') and _failed_review_http_400(c, work):
        cleared = ('review_transport_retried',)
    series = {'max_attempts': work['attempt'] + 3}
    c.execute('''UPDATE assessment_work SET state='queued',error_code=NULL,lease_until=NULL,attempt_token=NULL,
        payload=(payload-%s::text[])||%s::jsonb WHERE id=%s''',
        (list(cleared), db.dump(series), work['id']))
    if work['kind'] in _PREPARATION_KINDS:
        c.execute("UPDATE assessment_situations SET state='preparing' WHERE situation_id=%s", (work['situation_id'],))
    elif work['action_id']:
        c.execute("UPDATE assessment_actions SET state='pending' WHERE id=%s", (work['action_id'],))
    incidents.work_state(c, work, 'recovering', situation=situation, at=at)
    return result(receipt)
