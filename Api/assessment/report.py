"""Доставка зарегистрированной ревизии в существующий сервис отчёта."""
from uuid import UUID
from Api.assessment import incidents, storage as db
from Api.assessment.validation import require


def process(connect,job,*,gateway=None):
    from Api.m8_descriptive_report import DescriptionInputTooLarge
    from Api.m8_results import create_report_detached

    error = None
    request_size = None
    try:
        with connect() as c:
            row=db.assessment(c,job['assessment_id'],lock=False)
        create_report_detached(results_revision_id=job['payload']['results_revision_id'],audience='assessee',
            key=f"assessment-report:{job['payload']['results_revision_id']}",target_profile=None,
            created_by=row['owner_user_id'],gateway=gateway,connection_factory=connect,
            claim_work_id=job['id'],claim_work_token=job['attempt_token'],
            expected_assessment_id=job['assessment_id'])
    except DescriptionInputTooLarge as exc:
        error = str(exc)
        request_size = exc.request_size
    except Exception as exc:
        error=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
    with connect() as c:
        c.execute('SELECT 1 FROM assessments WHERE assessment_id=%s FOR UPDATE',(job['assessment_id'],))
        if error is None:
            state = 'completed'
        elif request_size is not None or job['attempt'] >= job['payload'].get('max_attempts', 3):
            state = 'failed'
        else:
            state = 'queued'
        applied = c.execute('''UPDATE assessment_work SET state=%s,error_code=%s,finished_at=clock_timestamp(),lease_until=NULL
            WHERE id=%s AND state='running' AND attempt_token=%s RETURNING id''',
            (state,error,job['id'],job['attempt_token'])).fetchone()
        if applied and state!='queued':
            incidents.work_state(c, job, 'failed' if state == 'failed' else 'resolved',
                                 code=error, request_size=request_size)


def retry(c,identity):
    row=db.assessment(c,identity)
    job=c.execute("SELECT * FROM assessment_work WHERE assessment_id=%s AND kind='report' FOR UPDATE",(row['assessment_id'],)).fetchone()
    require(job is not None and job['state']=='failed','ASSESSMENT_REPORT_NOT_RETRYABLE')
    c.execute("UPDATE assessment_work SET state='queued',error_code=NULL,payload=payload||%s::jsonb WHERE id=%s",
              (db.dump({'max_attempts':job['attempt']+3}),job['id']))
    incidents.work_state(c,job,'recovering')
    return {'queued':True,'work_id':str(job['id'])}
