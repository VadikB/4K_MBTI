"""Надёжная доставка фактов AS в существующий реестр «Проблемы»."""
from datetime import datetime
import re
from uuid import UUID, uuid4
from Api.assessment import incidents, retirement, storage as db
from Api import preparation_observation as observations

_M6_CAUSE_KEY = 'assessment:m6-terminal'


def record(c,row,situation,cause,*,phase,at,turn_id=None,outcome='pending',source_checksum=None):
    if cause['cause_key'] == _M6_CAUSE_KEY and phase != 'm6':
        raise ValueError('ASSESSMENT_PROBLEM_KEY_RESERVED')
    payload=db.encoded({'assessment_id':row['assessment_id'],'assignment_id':row['assignment_id'],
        'organization_id':row['organization_id'],'situation_id':situation['situation_id'],
        'case_id':situation['case_id'],'case_version':situation['case_version'],'position':situation['position'],
        'phase':phase,'occurred_at':at,'turn_id':turn_id,'finding':cause,'outcome':outcome,
        'plan_checksum':row['plan_checksum'],'source_checksum':source_checksum or situation['input_checksum']})
    previous=c.execute('SELECT payload FROM assessment_problem_outbox WHERE situation_id=%s AND cause_key=%s',(situation['situation_id'],cause['cause_key'])).fetchone()
    payload['history']=[*((previous['payload'].get('history') or []) if previous else []),dict(payload)]
    recorded=c.execute('''INSERT INTO assessment_problem_outbox(problem_id,situation_id,cause_key,payload)
        VALUES(%s,%s,%s,%s::jsonb) ON CONFLICT(situation_id,cause_key) DO UPDATE
        SET payload=EXCLUDED.payload,revision=assessment_problem_outbox.revision+1 RETURNING problem_id,revision''',
        (uuid4(),situation['situation_id'],cause['cause_key'],db.dump(payload))).fetchone()
    actual=c.execute('SELECT state FROM assessment_situations WHERE situation_id=%s',(situation['situation_id'],)).fetchone()
    if actual['state']!='closed':
        db.event(c,situation['situation_id'],'problem',at,payload={'problem_id':str(recorded['problem_id']),'cause_key':cause['cause_key'],'revision':recorded['revision'],'phase':phase,'turn_id':turn_id})


# Only known diagnostic codes cross into the operator projection. Exceptions
# and malformed model output remain in the protected work/attempt diagnostics.
_M6_PUBLIC_ERRORS = {
    'M6_AS_NOT_CLOSED', 'M6_CLOSED_SOURCE_MISMATCH', 'M6_CLOSE_CONTRACT_INVALID',
    'M6_CRITERIA_CHECKSUM_MISMATCH', 'M6_CRITERIA_NOT_PUBLISHED',
    'M6_CRITERIA_PUBLICATION_UNRESOLVED', 'M6_CRITERION_NOT_FOUND',
    'M6_FRAGMENT_QUOTE_AMBIGUOUS', 'M6_OUTPUT_JSON_INVALID', 'M6_PROVIDER_FAILED',
    'M6_PROVIDER_TEMPORARY', 'M6_REPAIR_CHANGED_LEVEL', 'M6_REPAIR_DROPPED_FRAGMENT',
    'M6_REPAIR_DROPPED_OPPORTUNITY_REFERENCE', 'M6_REPAIR_CHANGED_L0_BASIS', 'M6_REPAIR_SOURCE_CHANGED',
    'M6_FRAGMENT_DUPLICATE', 'M6_FRAGMENT_NOT_PARTICIPANT_TURN',
    'M6_FRAGMENT_QUOTE_MISMATCH', 'M6_INPUT_CHECKSUM_MISMATCH',
    'M6_ACTION_UNSUPPORTED', 'M6_ACTION_OBJECT_UNSUPPORTED', 'M6_ACTION_OBJECT_UNIDENTIFIED', 'M6_EPISODE_DECISION_CONFLICT',
    'M6_OPPORTUNITY_REFERENCE_INVALID', 'M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN',
    'M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS',
    'M6_OUTPUT_SCHEMA_INVALID', 'M6_OPENING_DELIVERY_UNCONFIRMED',
    'M6_PAIR_NOT_FOUND', 'M6_PAIR_OWNER_MISMATCH', 'M6_PROMPT_CHECKSUM_MISMATCH',
    'M6_RECORDING_INCOMPLETE', 'M6_RECORDING_OR_PROCESSING_INCOMPLETE',
    'M6_TARGET_IDENTITY_MISMATCH', 'M6_TARGET_SET_MISMATCH', 'M6_PAIR_INPUT_CHANGED',
    'M6_PAIR_SOURCE_CHANGED', 'M6_ACCEPTED_SOURCE_MISMATCH', 'M6_PRESENTED_SOURCE_MISMATCH',
}
_M6_LABELS = {
    'failed': 'Подготовка результата М6 остановилась',
    'recovering': 'Восстановление М6 в очереди или выполняется',
    'resolved': 'Обработка М6 восстановлена',
}


def update_m6(c, row, *, terminal=False):
    """Последовательно обновить одну проблему, не блокируя строку Assessment."""
    c.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
              (_M6_CAUSE_KEY, str(row['assessment_id'])))
    cause_key = _M6_CAUSE_KEY
    # The first immutable closed AS anchors the existing AS outbox identity.
    anchor = c.execute("""SELECT s.situation_id, s.case_id, s.case_version, s.position,
        s.input_checksum, s.final_checksum, o.payload AS problem
        FROM assessment_situations s
        LEFT JOIN assessment_problem_outbox o ON o.situation_id=s.situation_id AND o.cause_key=%s
        WHERE s.assessment_id=%s AND s.state='closed'
        ORDER BY s.position LIMIT 1""", (cause_key, row['assessment_id'])).fetchone()
    if not anchor:
        return
    previous = anchor['problem']
    if not previous and not terminal:
        return
    tracked = {
        UUID(work['work_id']): work
        for work in previous['finding']['evidence']['work']
    } if previous and previous['outcome'] != 'resolved' else {}
    works = c.execute("""SELECT w.id, w.situation_id, w.kind, w.state,
            w.error_code, w.attempt, p.indicator_id, s.case_id, s.case_version, s.position, s.final_checksum,
            p.input_json #> '{mechanism,ref}' AS package
        FROM assessment_work w
        JOIN assessment_situations s ON s.situation_id=w.situation_id
        LEFT JOIN assessment_m6_pairs p ON p.work_id=w.id
        WHERE w.assessment_id=%s AND w.kind IN ('m6','m6_indicator')
          AND (w.state='failed' OR w.id=ANY(%s::uuid[]))
        ORDER BY s.position,w.kind,p.ordinal,w.id""", (row['assessment_id'], list(tracked))).fetchall()
    if not works:
        return
    states = {work['state'] for work in works}
    outcome = 'failed' if 'failed' in states else 'recovering' if states & {'queued', 'running'} else 'resolved'
    evidence = {'work': [{
        'work_id': str(work['id']), 'situation_id': str(work['situation_id']),
        'kind': work['kind'], 'case_id': work['case_id'], 'indicator_id': work['indicator_id'],
        'case_version': work['case_version'], 'position_number': work['position'] + 1,
        'attempt': work['attempt'] if work['state'] == 'failed' else tracked.get(work['id'], {}).get('attempt'),
        'package': work['package'], 'source_checksum': work['final_checksum'],
        'state': 'queued' if work['state'] == 'running' else work['state'],
        'error_code': (work['error_code'] if work['error_code'] in _M6_PUBLIC_ERRORS
                       else 'M6_PROCESSING_FAILED') if work['state'] == 'failed' else tracked.get(work['id'], {}).get('error_code'),
    } for work in works]}
    if previous and previous['outcome'] == outcome and previous['finding']['evidence'] == evidence:
        return
    cause = {'cause_key': cause_key, 'kind': 'technical_defect',
             'requirement': 'Завершить М6 по всем закрытым ситуациям оценки',
             'premise': _M6_LABELS[outcome],
             'consequence': ('Обработка М6 продолжена' if outcome == 'resolved'
                             else 'Ответы сохранены. Для расчёта нужны результаты М6'),
             'sources_checked': ['assessment_work', 'assessment_m6_pairs'],
             'evidence': evidence}
    record(c, row, anchor, cause, phase='m6', at=db.now(c),
           outcome=outcome, source_checksum=anchor['final_checksum'])


def finish_admission(c,row,situation,at,*,outcome='resolved'):
    active=c.execute("""SELECT payload FROM assessment_problem_outbox WHERE situation_id=%s
        AND payload->>'phase'='admission' AND payload->>'outcome'='repair_required'""",
        (situation['situation_id'],)).fetchall()
    for entry in active:
        record(c,row,situation,entry['payload']['finding'],phase='admission',at=at,outcome=outcome)


def _is_resolved(scope):
    phase, outcome = scope['phase'], scope['outcome']
    return ((phase == 'm6' and outcome == 'resolved') or
            (phase == 'admission' and outcome in {'resolved','superseded','admitted_with_context_issue'}))


def discover_failed_m6_without_problem(c):
    historical = c.execute(f"""SELECT DISTINCT w.assessment_id
        FROM assessment_work w JOIN assessment_situations s ON s.situation_id=w.situation_id
        JOIN assessments a ON a.assessment_id=w.assessment_id
        WHERE w.state='failed' AND w.kind IN ('m6','m6_indicator') AND s.state='closed'
          AND ({retirement.active_sql('a')})
          AND NOT EXISTS (SELECT 1 FROM assessment_situations prior
              JOIN assessment_problem_outbox o ON o.situation_id=prior.situation_id
              WHERE prior.assessment_id=w.assessment_id AND o.cause_key=%s)
        ORDER BY w.assessment_id LIMIT 50""", (_M6_CAUSE_KEY,)).fetchall()
    for item in historical:
        identity = item['assessment_id']
        locked = c.execute("SELECT assessment_id FROM assessments WHERE assessment_id=%s FOR UPDATE SKIP LOCKED",
                           (identity,)).fetchone()
        if locked:
            update_m6(c, incidents.assessment_scope(c, identity), terminal=True)


def reconcile(c):
    available=c.execute("SELECT to_regclass('assessment_problem_outbox') IS NOT NULL AS ok").fetchone()
    if not available or not available['ok']:return
    discover_failed_m6_without_problem(c)
    incidents.deliver(c)
    # Claim the outbox row before changing its projection. Another writer
    # can hold that row while it saves a new revision of the same problem.
    rows = c.execute('''SELECT * FROM assessment_problem_outbox WHERE delivered_revision < revision
        ORDER BY problem_id LIMIT 50 FOR UPDATE SKIP LOCKED''').fetchall()
    for row in rows:
        try:
            with c.transaction():
                c.execute('''INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,scope_json)
                    VALUES('alarm',%s,'alarm','assessment_case','checking',%s,%s::jsonb)
                    ON CONFLICT(source,operation_id,attempt_token) DO UPDATE
                    SET scope_json=EXCLUDED.scope_json,status=EXCLUDED.status,stage_started_at=clock_timestamp()''',
                    (str(row['problem_id']), 'resolved' if _is_resolved(row['payload']) else 'alarm', db.dump(row['payload'])))
                c.execute('UPDATE assessment_problem_outbox SET delivered_revision=%s,last_error=NULL WHERE problem_id=%s',
                          (row['revision'],row['problem_id']))
        except Exception as exc:
            c.execute('UPDATE assessment_problem_outbox SET last_error=%s WHERE problem_id=%s',
                      (type(exc).__name__,row['problem_id']))


def list_rows(c,*,before=None,organization_id=None,limit=50,history=False):
    return c.execute('''SELECT id*3 AS cursor,operation_id,scope_json,stage_started_at AS updated_at,
        'assessment_case' AS kind FROM preparation_observations WHERE source='alarm' AND kind='assessment_case' AND status=%s
        AND (%s::bigint IS NULL OR id*3<%s) AND (%s::bigint IS NULL OR (scope_json->>'organization_id')::bigint=%s)
        ORDER BY id DESC LIMIT %s''',('resolved' if history else 'alarm',before,before,organization_id,organization_id,limit)).fetchall()


def read(c,reference):
    return c.execute('''SELECT id*3 AS cursor,operation_id,scope_json,stage_started_at AS updated_at,
        'assessment_case' AS kind FROM preparation_observations WHERE source='alarm' AND kind='assessment_case'
        AND ('P4K-' || upper(substr(encode(sha256(convert_to('alarm:' || operation_id,'UTF8')),'hex'),1,24)))=%s''',
        (reference,)).fetchone()


_ADMISSION_LABELS = {
    'repair_required': 'Требуется исправление кандидата',
    'admitted_with_context_issue': 'Ситуация допущена с замечанием к контексту',
    'resolved': 'Допуск восстановлен',
    'superseded': 'Проверка допуска завершена',
}
_REPORTED_LABELS = {
    'reported': 'Проблема зарегистрирована',
    'reported_after_close': 'Проблема зарегистрирована после закрытия ситуации',
    'pending': 'Требуется внимание',
}


def _identifier(value, pattern):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def _timestamp(value):
    try:
        return datetime.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def _m6_work(scope):
    evidence = scope['finding'].get('evidence')
    rows = evidence.get('work') if isinstance(evidence, dict) else None
    if not isinstance(rows, list):
        return []
    works = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            work_id = str(UUID(row['work_id']))
            situation_id = str(UUID(row['situation_id']))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        state = row.get('state')
        error_code = row.get('error_code')
        position = incidents._position(row.get('position_number'))
        attempt = incidents._position(row.get('attempt'))
        ref = row.get('package')
        package = None
        if isinstance(ref, dict) and ref.get('id') == 'assessment-m6':
            version = _identifier(ref.get('version'), r'[0-9]+\.[0-9]+\.[0-9]+')
            checksum = _identifier(ref.get('checksum'), r'[a-f0-9]{64}')
            if version and checksum:
                package = {'id': ref['id'], 'version': version, 'checksum': checksum}
        works.append({
            'work_id': work_id,
            'situation_id': situation_id,
            'kind': row.get('kind') if row.get('kind') in ('m6', 'm6_indicator') else None,
            'state': state if state in ('failed', 'queued', 'completed', 'cancelled') else None,
            'case_id': _identifier(row.get('case_id'), r'[A-Z][A-Z0-9._-]{0,62}'),
            'case_version': _identifier(row.get('case_version'), r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}'),
            'position_number': position or None,
            'attempt': attempt or None,
            'package': package,
            'indicator_id': _identifier(row.get('indicator_id'), r'K\d+\.I\d+'),
            'source_checksum': _identifier(row.get('source_checksum'), r'[a-f0-9]{64}'),
            'error_code': error_code if isinstance(error_code, str)
            and error_code in _M6_PUBLIC_ERRORS | {'M6_PROCESSING_FAILED'} else None,
        })
    return works


def _registered_problem(scope):
    phase = scope['phase']
    if phase == 'm6':
        return 'М6', _M6_LABELS, {
            'reason': _M6_LABELS[scope['outcome']],
            'saved': 'Ответы сохранены',
            'consequence': ('Обработка М6 продолжена' if scope['outcome'] == 'resolved'
                            else 'Для расчёта нужны результаты М6'),
        }
    if phase == 'admission':
        return 'Допуск', _ADMISSION_LABELS, {
            'reason': 'Рецензент зарегистрировал замечание к AS',
            'consequence': _ADMISSION_LABELS.get(scope['outcome']),
        }
    return 'Ситуация', _REPORTED_LABELS, {'reason': 'Зарегистрирована проблема ситуации'}


def project(row, *, connection, detail=False):
    scope = row['scope_json']
    phase, outcome = scope['phase'], scope['outcome']
    assessment_id = scope['assessment_id']
    value = {
        'kind': 'assessment_case', 'status': 'alarm', 'state': 'alarm',
        'reference': observations.reference('alarm', row['operation_id']),
        'organization_id': scope['organization_id'], 'assignment_id': scope['assignment_id'],
        'assessment_id': assessment_id, 'situation_id': scope.get('situation_id'),
        'case_id': scope.get('case_id'), 'case_version': scope.get('case_version'),
        'position': scope.get('position'), 'outcome': outcome,
        'last_confirmed_at': row['updated_at'].isoformat(),
    }
    if scope.get('incident_version'):
        state = incidents.summary(scope, row['operation_id'])
        diagnosis = incidents.diagnose(connection, scope, detail=detail)
        history = diagnosis.pop('history', [])
        for field in ('situation_id', 'case_id', 'case_version', 'position',
                      'position_number', 'route_length', 'current_position_number'):
            value[field] = diagnosis.pop(field)
        value.update(stage_label='Допуск' if phase == 'review' else state['stage_label'],
                     outcome_label=incidents._OUTCOMES[outcome],
                     active=outcome not in incidents._INACTIVE, allowed_actions=state['allowed_actions'])
        if detail:
            from Api.assessment import recovery

            value.update(recovery.operator_projection(connection, scope, value['reference']))
        if outcome == 'failed' and phase in ('report', 'calculation'):
            endpoint, label = ('report', 'Повторить формирование отчёта') if phase == 'report' else (
                'total', 'Повторить расчёт')
            value['operator_actions'] = [{'method': 'POST',
                                          'path': f'/users/assessment/{assessment_id}/{endpoint}/retry',
                                          'label': label}]
        evidence = {'error_code': diagnosis['error_code']}
        operation = scope['finding'].get('evidence', {}).get('operation')
        if phase in ('assignment', 'profile') and operation == 'prepare':
            evidence['operation'] = operation
        elif diagnosis.get('work_id'):
            evidence['operation'] = diagnosis['work_id']
    else:
        stage_label, labels, diagnosis = _registered_problem(scope)
        diagnosis['occurred_at'] = _timestamp(scope.get('occurred_at'))
        value.update(incidents.route_positions(connection, scope), stage_label=stage_label,
                     outcome_label=labels.get(outcome, 'Требуется внимание'), active=not _is_resolved(scope))
        history = [{
            'occurred_at': _timestamp(event.get('occurred_at')),
            'outcome': event['outcome'],
            'outcome_label': labels[event['outcome']],
            'position_number': value['position_number'],
        } for event in (scope.get('history') or [scope])
            if detail and isinstance(event, dict) and event.get('outcome') in labels]
        evidence = {}
        if phase == 'm6':
            # Координаты общей записи служат ключом доставки. Источники
            # отказа принадлежат конкретным работам и приведены в диагнозе.
            for field in ('situation_id', 'case_id', 'case_version', 'position', 'position_number'):
                value[field] = None
            for event in history:
                event['position_number'] = None
        if phase == 'm6' and detail:
            works = _m6_work(scope)
            diagnosis['work'] = evidence['work'] = works
            if outcome == 'failed':
                value['operator_actions'] = [{
                    'method': 'POST',
                    'path': f"/users/assessment/{assessment_id}/m6/{work['work_id']}/retry",
                    'label': ' · '.join(filter(None, ['Повторить М6', work['case_id'], work['indicator_id']])),
                } for work in works if work['state'] == 'failed']
    value.update(diagnosis=diagnosis, summary=diagnosis['reason'] if value['active'] else value['outcome_label'])
    if detail:
        value.update(
            finding={'premise': diagnosis['reason'], 'consequence': diagnosis.get('consequence'), 'evidence': evidence},
            history=history,
            receipt={field: _identifier(scope.get(field), r'[a-f0-9]{64}')
                     for field in ('source_checksum', 'plan_checksum')},
        )
    return value
