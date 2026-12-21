"""Доставка зарегистрированной ревизии в существующий сервис отчёта."""
from uuid import uuid4
from Api.assessment import incidents, storage as db
from Api.assessment.validation import require
from Api.m8_input_policy import TERMINAL_ERRORS, POLICY


def record_transport(c, *, work_id, attempt_token, work_attempt, revision_id, receipts, error=None):
    if not receipts:
        return
    record = {'policy': POLICY, 'results_revision_id': revision_id,
              'work_attempt': work_attempt, 'requests': receipts}
    c.execute("""INSERT INTO assessment_llm_attempts
        (id,work_id,attempt_token,messages_json,response_json,error_code,disposition)
        VALUES(%s,%s,%s,'[]'::jsonb,%s::jsonb,%s,'report_transport')
        ON CONFLICT(work_id,attempt_token) DO NOTHING""",
        (uuid4(), work_id, attempt_token, db.dump(record), error if error in TERMINAL_ERRORS else None))


def process(connect,job,*,gateway=None):
    from Api.m8_results import create_report_detached

    error = None
    receipts = []
    try:
        with connect() as c:
            row=db.assessment(c,job['assessment_id'],lock=False)
        create_report_detached(results_revision_id=job['payload']['results_revision_id'],audience='assessee',
            key=f"assessment-report:{job['payload']['results_revision_id']}",target_profile=None,
            created_by=row['owner_user_id'],gateway=gateway,connection_factory=connect,
            claim_work_id=job['id'],claim_work_token=job['attempt_token'],
            expected_assessment_id=job['assessment_id'],receipts=receipts)
    except Exception as exc:
        error=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
    with connect() as c:
        c.execute('SELECT 1 FROM assessments WHERE assessment_id=%s FOR UPDATE',(job['assessment_id'],))
        terminal = error in TERMINAL_ERRORS
        if error is None:
            state = 'completed'
        elif terminal or job['attempt'] >= job['payload'].get('max_attempts', 3):
            state = 'failed'
        else:
            state = 'queued'
        if error is not None:
            record_transport(c, work_id=job['id'], attempt_token=job['attempt_token'], work_attempt=job['attempt'],
                             revision_id=job['payload']['results_revision_id'], receipts=receipts, error=error)
        # Expiration preserves the old token and lease while requeuing. A new
        # claim replaces the token. A manual retry has no expired lease.
        applied = c.execute('''UPDATE assessment_work SET state=%s,error_code=%s,finished_at=clock_timestamp(),lease_until=NULL
            WHERE id=%s AND attempt_token=%s
              AND (state='running' OR (%s AND state='queued' AND lease_until<=clock_timestamp()))
            RETURNING id''', (state,error,job['id'],job['attempt_token'],terminal)).fetchone()
        if applied and state != 'queued':
            if terminal:
                incidents.transition(c, incidents.assessment_scope(c, job['assessment_id']),
                                     'queue', job['id'], 'resolved')
            status = None
            if terminal and receipts and receipts[-1]['transport_attempts']:
                status = receipts[-1]['transport_attempts'][-1].get('http_status')
            incidents.work_state(c, job, 'failed' if state == 'failed' else 'resolved',
                                 code=error, http_status=status)


def transport_receipts(c, identity):
    """Квитанции обработчика, доступные через операторский маршрут."""
    rows = c.execute("""SELECT a.response_json, a.error_code FROM assessment_llm_attempts a
        JOIN assessment_work w ON w.id=a.work_id
        WHERE w.assessment_id=%s AND w.kind='report' AND a.disposition='report_transport'
        ORDER BY a.created_at,a.id""", (identity,)).fetchall()
    return [{**row['response_json'], 'error_code': row['error_code']} for row in rows]


def retry(c,identity):
    row=db.assessment(c,identity)
    job=c.execute("SELECT * FROM assessment_work WHERE assessment_id=%s AND kind='report' FOR UPDATE",(row['assessment_id'],)).fetchone()
    require(job is not None and job['state']=='failed','ASSESSMENT_REPORT_NOT_RETRYABLE')
    c.execute("UPDATE assessment_work SET state='queued',error_code=NULL,payload=payload||%s::jsonb WHERE id=%s",
              (db.dump({'max_attempts':job['attempt']+3}),job['id']))
    incidents.work_state(c,job,'recovering')
    return {'queued':True,'work_id':str(job['id'])}
