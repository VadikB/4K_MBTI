"""Жизненный цикл операционных проблем нового Assessment поверх существующего реестра."""
from Api.assessment import storage as db
from Api import preparation_observation as observations
from Api.m5_case_runtime import checksum

_SOURCE = 'assessment_incident'

STAGES = {
    'assignment': ('Назначение', 'Не удалось подготовить назначение оценки', 'contact_support'),
    'profile': ('Профиль М4', 'Не удалось закрепить подтверждённый профиль', 'retry_preparation'),
    'prepare': ('Подготовка AS', 'Не удалось подготовить ситуацию', 'retry_saved_step'),
    'review': ('Рецензирование AS', 'Не удалось завершить допуск ситуации', 'retry_saved_step'),
    'dialogue': ('Диалог', 'Ответ сохранён. Не удалось завершить обработку хода', 'retry_saved_step'),
    'character': ('Ответ персонажа', 'Ответ сохранён. Не удалось получить реакцию персонажа', 'retry_saved_step'),
    'transition': ('Переход', 'Не удалось продолжить сохранённый маршрут', 'retry_saved_step'),
    'clock': ('Время', 'Не удалось подтвердить состояние времени оценки', 'contact_support'),
    'closure': ('Закрытие', 'Не удалось завершить сбор ответов', 'contact_support'),
    'queue': ('Очередь', 'Обработка задерживается или потеряна обязательная работа', 'contact_support'),
    'calculation': ('Расчёт', 'Ответы сохранены. Не удалось рассчитать результат', 'contact_support'),
    'report': ('Отчёт', 'Результаты сохранены. Не удалось сформировать отчёт', 'contact_support'),
    'report_access': ('Выдача отчёта', 'Сохранённый отчёт временно недоступен', 'retry_download'),
    'pdf': ('PDF', 'Отчёт сохранён. Не удалось подготовить PDF', 'retry_download'),
}
_INACTIVE = {'resolved', 'superseded'}
_OUTCOMES = {'failed': 'Требуется внимание', 'recovering': 'Обработка возобновлена',
             'resolved': 'Восстановлено', 'superseded': 'Проблема больше не блокирует маршрут'}
_WORK_KINDS = {'prepare', 'review', 'dialogue', 'character', 'report'}
_CODES = {
    'AS_COMPILED_PREMATURE_DISCLOSURE', 'AS_COMPILED_CONTENT_MISSING', 'AS_MATERIAL_RECIPIENT_FORBIDDEN', 'AS_REPAIR_EXHAUSTED', 'AS_REVIEW_SCHEMA_INVALID', 'AS_REVIEW_JSON_INVALID',
    'AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID', 'AS_REVIEW_SUBSTANTIVE_UNCONFIRMED',
    'AS_REVIEW_SUBSTANTIVE_INSUFFICIENT', 'AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH',
    'AS_REVIEW_QUOTE_NOT_FOUND', 'AS_REVIEW_REFERENCE_UNKNOWN', 'AS_REVIEW_PROVIDER_FAILED',
    'ASSESSMENT_PROFILE_SCOPE_MISMATCH', 'ASSESSMENT_PROGRAM_SCOPE_MISMATCH', 'ASSESSMENT_ROUTE_INVALID',
    'ASSESSMENT_PROGRAM_CHECKSUM_MISMATCH', 'ASSESSMENT_CASE_ROLE_MISMATCH',
    'ASSESSMENT_PLAN_CHECKSUM_MISMATCH', 'ASSESSMENT_CATALOG_CHECKSUM_MISMATCH',
    'ASSESSMENT_PLAN_NOT_READY_OR_CHANGED', 'ASSESSMENT_PROMPT_CHECKSUM_MISMATCH',
    'AS_INPUT_CHECKSUM_MISMATCH', 'TOTAL_COLLECTION_CHANGED', 'TOTAL_INPUT_CHANGED',
    'ASSESSMENT_RESULT_CHECKSUM_MISMATCH', 'M8_REPORT_SOURCE_CHANGED',
    'ASSESSMENT_LEASE_EXPIRED', 'ASSESSMENT_WORK_DELAYED', 'ASSESSMENT_WORK_MISSING',
}


def assessment_scope(c, identity, *, owner=None):
    """Allow diagnostics even when the broken plan cannot be read."""
    return c.execute("""SELECT a.assessment_id,a.assignment_id,a.program_checksum,a.plan_checksum,
        a.status,a.position,aa.organization_id
        FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        WHERE a.assessment_id=%s AND (%s::bigint IS NULL OR a.owner_user_id=%s)
          AND (%s::bigint IS NULL OR aa.status='active' AND aa.revoked_at IS NULL)""",
        (identity, owner, owner, owner)).fetchone()


def profile_scope(c, assignment_id, owner):
    from Api.assessment.assignment import schema_available

    if not schema_available(c):
        return None
    return c.execute("""SELECT a.assessment_id,a.assignment_id,a.program_checksum,a.plan_checksum,aa.organization_id
        FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        WHERE a.assignment_id=%s AND a.owner_user_id=%s AND aa.status='active' AND aa.revoked_at IS NULL""",
        (assignment_id,owner)).fetchone()


def assignment_intake_scope(c, assignment_id, owner):
    from Api.assessment.assignment import schema_available, supports_program
    if not schema_available(c):
        return None
    row = c.execute("""SELECT aa.id AS assignment_id,aa.organization_id,aa.assignment_ref,
        program.definition_checksum AS program_checksum,program.source_refs_json
        FROM organization_assessment_assignments aa
        JOIN organization_assessment_program_connections link
          ON link.organization_id=aa.organization_id AND link.is_current
        JOIN assessment_program_definitions program
          ON program.id=link.program_definition_id AND program.assignment_ref=aa.assignment_ref
        WHERE aa.id=%s AND aa.recipient_user_id=%s AND aa.status='active' AND aa.revoked_at IS NULL
          AND EXISTS(SELECT 1 FROM organization_assessment_source_bindings b WHERE b.assignment_id=aa.id)""",
        (assignment_id,owner)).fetchone()
    return row if row and supports_program(row) else None


def _lock_incident_owner(c, scope, work_id):
    # Keep the non-FK observation behind the row its writer already owns.
    # Purge locks that row before its final scan of observations. Going back
    # from a locked Assessment or job to the assignment would invert the order.
    assessment_id = scope.get('assessment_id')
    if work_id is not None:
        return c.execute("""SELECT 1 FROM assessment_work w
            JOIN assessments a ON a.assessment_id=w.assessment_id
            JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
            WHERE w.id=%s AND a.assessment_id=%s AND aa.id=%s AND aa.organization_id=%s
            FOR KEY SHARE OF w""",
            (work_id, assessment_id, scope['assignment_id'], scope['organization_id'])).fetchone()
    if assessment_id is not None:
        return c.execute("""SELECT 1 FROM assessments a
            JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
            WHERE a.assessment_id=%s AND aa.id=%s AND aa.organization_id=%s
            FOR KEY SHARE OF a""",
            (assessment_id, scope['assignment_id'], scope['organization_id'])).fetchone()
    return c.execute("""SELECT 1 FROM organization_assessment_assignments
        WHERE id=%s AND organization_id=%s FOR KEY SHARE""",
        (scope['assignment_id'], scope['organization_id'])).fetchone()


def transition(c, scope, stage, operation, outcome, *, code=None, situation=None, at=None, work_id=None):
    if not scope:
        return
    when = at or db.now(c)
    version = (scope.get('program_checksum') if stage in {'profile','assignment'} else
               scope.get('plan_checksum')) or scope.get('program_checksum')
    operation = str(operation)
    key = checksum([scope['assignment_id'], str(scope.get('assessment_id')), stage, operation, version])
    if outcome == 'failed':
        if not _lock_incident_owner(c, scope, work_id):
            return
        # The unique key also serializes creation by concurrent producers.
        c.execute("""INSERT INTO preparation_observations
            (source,operation_id,attempt_token,kind,stage,status,stage_started_at)
            VALUES(%s,%s,'alarm','assessment_incident',%s,'pending',%s)
            ON CONFLICT(source,operation_id,attempt_token) DO NOTHING""", (_SOURCE,key,stage,when))
    prior = c.execute("""SELECT scope_json FROM preparation_observations
        WHERE source=%s AND operation_id=%s AND attempt_token='alarm' FOR UPDATE""", (_SOURCE,key)).fetchone()
    if not prior:
        return
    previous = prior['scope_json']
    if previous.get('outcome') in _INACTIVE and outcome != 'failed':
        return
    old_error = previous.get('finding',{}).get('evidence',{}).get('error_code')
    error = (code if code in _CODES else f'ASSESSMENT_{stage.upper()}_FAILED') if outcome=='failed' else old_error
    if previous.get('outcome') == outcome and old_error == error:
        return
    label, message, action = STAGES[stage]
    situation = situation or {}
    event = {'outcome':outcome,'occurred_at':when,'error_code':error}
    payload = db.encoded({
        'assessment_id':scope.get('assessment_id'),'assignment_id':scope['assignment_id'],
        'organization_id':scope['organization_id'],'situation_id':situation.get('situation_id'),
        'case_id':situation.get('case_id'),'case_version':situation.get('case_version'),
        'position':situation.get('position'),'phase':stage,'incident_version':1,'outcome':outcome,
        'plan_checksum':scope.get('plan_checksum'),'source_checksum':version,
        'finding':{'cause_key':stage,'kind':'technical_defect','requirement':label,
                   'premise':message if outcome == 'failed' else _OUTCOMES[outcome],
                   'consequence':_OUTCOMES[outcome],'sources_checked':[stage],
                   'evidence':{'operation':operation,'error_code':error}},
        'allowed_actions':[action] if outcome == 'failed' else [],
        'history':[*previous.get('history',[]),event],
    })
    c.execute("""UPDATE preparation_observations SET scope_json=%s::jsonb,status='pending',stage_started_at=%s
        WHERE source=%s AND operation_id=%s AND attempt_token='alarm'""", (db.dump(payload),when,_SOURCE,key))


def work_state(c, work, outcome, *, at=None, code=None, situation=None):
    if work['kind'] not in _WORK_KINDS:
        return
    scope = assessment_scope(c,work['assessment_id'])
    transition(c, scope, work['kind'], work['id'], outcome, code=code, situation=situation, at=at,
               work_id=work['id'])


def supersede_collection(c, identity, at):
    rows = c.execute("""SELECT scope_json FROM preparation_observations WHERE source=%s
        AND scope_json->>'assessment_id'=%s AND stage IN ('prepare','review','dialogue','character','transition','queue')
        AND scope_json->>'outcome' IN ('failed','recovering')""", (_SOURCE,str(identity))).fetchall()
    scope = assessment_scope(c,identity)
    for row in rows:
        item=row['scope_json']
        operation=item['finding']['evidence']['operation']
        if item['phase']=='queue' and operation.startswith(('missing:m6:', 'missing:report:')):
            continue
        if item['phase']=='queue' and c.execute("""SELECT 1 FROM assessment_work
            WHERE id::text=%s AND kind IN ('m6','m6_indicator','report')""",(operation,)).fetchone():
            continue
        transition(c,scope,item['phase'],operation,'superseded',situation=item,at=at)


def deliver(c):
    # Organization purge locks incident sources before their alarm projections, too.
    rows = c.execute("""SELECT operation_id,scope_json,stage_started_at FROM preparation_observations
        WHERE source=%s AND status='pending'
        ORDER BY (error_category IS NOT NULL),id LIMIT 50 FOR UPDATE SKIP LOCKED""", (_SOURCE,)).fetchall()
    for row in rows:
        scope = row['scope_json']
        try:
            with c.transaction():
                c.execute("""INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,
                    scope_json,stage_started_at) VALUES('alarm',%s,'alarm','assessment_case',%s,%s,%s::jsonb,%s)
                    ON CONFLICT(source,operation_id,attempt_token) DO UPDATE SET scope_json=EXCLUDED.scope_json,
                    status=EXCLUDED.status,stage_started_at=EXCLUDED.stage_started_at""",
                    (row['operation_id'],scope['phase'],'resolved' if scope['outcome'] in _INACTIVE else 'alarm',
                     db.dump(scope),row['stage_started_at']))
                c.execute("""UPDATE preparation_observations SET status='delivered',error_category=NULL
                    WHERE source=%s AND operation_id=%s AND attempt_token='alarm'""", (_SOURCE,row['operation_id']))
        except Exception:
            c.execute("""UPDATE preparation_observations SET error_category='ASSESSMENT_INCIDENT_DELIVERY_FAILED'
                WHERE source=%s AND operation_id=%s AND attempt_token='alarm'""", (_SOURCE,row['operation_id']))


def summary(scope, operation_id, *, administrator=False):
    stage = scope['phase']
    label = ('М6' if stage == 'm6' else STAGES[stage][0])
    outcome = scope['outcome']
    actions = scope.get('allowed_actions', ['contact_support'] if outcome == 'failed' else [])
    value = {'reference':observations.reference('alarm',operation_id),'stage':stage,'stage_label':label,
             'state':outcome,'message':scope['finding']['premise'],
             'allowed_actions':['escalate_to_platform_support'] if administrator and actions else actions}
    if administrator:
        value.update(assessment_id=scope['assessment_id'],assignment_id=scope['assignment_id'],
                     error_code=scope['finding'].get('evidence',{}).get('error_code'))
    return value


def list_active(c, *, assessment_id=None, organization_id=None):
    rows=c.execute("""SELECT operation_id,scope_json FROM preparation_observations
        WHERE source='alarm' AND kind='assessment_case' AND status='alarm'
          AND (scope_json ? 'incident_version' OR scope_json->>'phase'='m6')
          AND (%s::text IS NULL OR scope_json->>'assessment_id'=%s)
          AND (%s::text IS NULL OR scope_json->>'organization_id'=%s)
        ORDER BY stage_started_at DESC,id DESC LIMIT 50""",
        (None if assessment_id is None else str(assessment_id),None if assessment_id is None else str(assessment_id),
         None if organization_id is None else str(organization_id),None if organization_id is None else str(organization_id))).fetchall()
    return [summary(row['scope_json'],row['operation_id'],administrator=organization_id is not None) for row in rows]


def report_delivery(c, report_id, stage, failed):
    from Api.assessment.results import report_scope
    bound = report_scope(c,report_id)
    if bound:
        transition(c,assessment_scope(c,bound['assessment_id']),stage,report_id,'failed' if failed else 'resolved')


def watchdog(c):
    """Project expired leases and delayed/missing jobs without changing business state."""
    delay = observations.delay_seconds()
    queued = c.execute("""SELECT w.id,w.assessment_id,w.state FROM assessment_work w
        JOIN assessments a ON a.assessment_id=w.assessment_id
        WHERE (a.status<>'collection_closed' OR w.kind IN ('m6','m6_indicator','report'))
          AND ((w.state='running' AND w.lease_until<=clock_timestamp())
            OR (w.state='queued' AND COALESCE(w.lease_until,w.created_at)<=clock_timestamp()
                AND GREATEST(w.created_at, COALESCE(w.finished_at,w.created_at),
                    COALESCE((SELECT max(t.created_at) FROM assessment_llm_attempts t WHERE t.work_id=w.id),
                             w.created_at)) <= clock_timestamp() - %s * interval '1 second'
                AND NOT EXISTS (SELECT 1 FROM assessment_m6_pairs p
                    JOIN assessment_m6_pairs p0 ON p0.situation_id=p.situation_id AND p0.ordinal<p.ordinal
                    JOIN assessment_work prior ON prior.id=p0.work_id AND prior.state IN ('queued','running')
                    WHERE p.work_id=w.id)))
          AND NOT EXISTS (SELECT 1 FROM preparation_observations o WHERE o.source='assessment_incident'
               AND o.stage='queue' AND o.scope_json->>'outcome'='failed'
               AND o.scope_json->>'assessment_id'=w.assessment_id::text
               AND o.scope_json->'finding'->'evidence'->>'operation'=w.id::text
               AND o.scope_json->'finding'->'evidence'->>'error_code'=CASE WHEN w.state='running'
                   THEN 'ASSESSMENT_LEASE_EXPIRED' ELSE 'ASSESSMENT_WORK_DELAYED' END)
        ORDER BY w.created_at,w.id LIMIT 50 FOR UPDATE OF w SKIP LOCKED""", (delay,)).fetchall()
    for work in queued:
        transition(c,assessment_scope(c,work['assessment_id']),'queue',work['id'],'failed',
                   code='ASSESSMENT_LEASE_EXPIRED' if work['state']=='running' else 'ASSESSMENT_WORK_DELAYED',
                   work_id=work['id'])
    missing = c.execute("""SELECT * FROM (
        SELECT s.assessment_id,s.created_at,'missing:prepare:'||s.situation_id AS operation
          FROM assessment_situations s WHERE s.state='preparing'
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id
                AND w.kind IN ('prepare','review') AND w.state IN ('queued','running','failed'))
        UNION ALL
        SELECT s.assessment_id,s.closed_at,'missing:m6:'||s.situation_id FROM assessment_situations s
          WHERE s.state='closed'
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id AND w.kind='m6')
        UNION ALL
        SELECT a.assessment_id,a.created_at,'missing:dialogue:'||a.id FROM assessment_actions a
          WHERE a.state='pending' AND a.request_json->>'kind'='turn'
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.action_id=a.id
                AND w.state IN ('queued','running','failed'))
        UNION ALL
        SELECT r.assessment_id,v.created_at,'missing:report:'||v.id FROM m8_results r
          JOIN m8_result_revisions v ON v.results_id=r.id WHERE r.assessment_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.work_key='report:'||v.id::text)
            AND NOT EXISTS (SELECT 1 FROM m8_reports p WHERE p.result_revision_id=v.id AND p.audience='assessee')
        ) missing(assessment_id,at,operation)
        WHERE at <= clock_timestamp() - %s * interval '1 second'
          AND NOT EXISTS (SELECT 1 FROM preparation_observations o WHERE o.source='assessment_incident'
               AND o.stage='queue' AND o.scope_json->>'outcome'='failed'
               AND o.scope_json->>'assessment_id'=missing.assessment_id::text
               AND o.scope_json->'finding'->'evidence'->>'operation'=missing.operation)
        ORDER BY at,operation LIMIT 50""", (delay,)).fetchall()
    for item in missing:
        scope = c.execute("SELECT assessment_id FROM assessments WHERE assessment_id=%s FOR UPDATE SKIP LOCKED",
                          (item['assessment_id'],)).fetchone()
        if not scope:
            continue
        _,kind,identifier=item['operation'].split(':',2)
        still_missing = {
            'prepare': """SELECT 1 FROM assessment_situations s WHERE s.situation_id=%s AND s.state='preparing'
                AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id
                AND w.kind IN ('prepare','review') AND w.state IN ('queued','running','failed'))""",
            'm6': """SELECT 1 FROM assessment_situations s WHERE s.situation_id=%s AND s.state='closed'
                AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id AND w.kind='m6')""",
            'dialogue': """SELECT 1 FROM assessment_actions a WHERE a.id=%s AND a.state='pending'
                AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.action_id=a.id AND w.state IN ('queued','running','failed'))""",
            'report': """SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM assessment_work WHERE work_key='report:'||%s::text)
                AND NOT EXISTS(SELECT 1 FROM m8_reports WHERE result_revision_id=%s AND audience='assessee')""",
        }
        args = (identifier,identifier) if kind=='report' else (identifier,)
        if c.execute(still_missing[kind],args).fetchone():
            transition(c,assessment_scope(c,item['assessment_id']),'queue',item['operation'],'failed',
                       code='ASSESSMENT_WORK_MISSING')


def enqueued(c, row, work):
    scope = {'prepare': work['situation_id'], 'dialogue': work['action_id'], 'm6': work['situation_id'],
             'report': work['payload'].get('results_revision_id')}
    kind = work['kind']
    if kind in scope and scope[kind]:
        transition(c,row,'queue',f'missing:{kind}:{scope[kind]}','resolved')
