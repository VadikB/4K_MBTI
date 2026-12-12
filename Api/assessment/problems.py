"""Надёжная доставка фактов AS в существующий реестр «Проблемы»."""
from uuid import uuid4
from Api.assessment import storage as db
from Api import preparation_observation as observations


def record(c,row,situation,cause,*,phase,at,turn_id=None,outcome='pending'):
    payload=db.encoded({'assessment_id':row['assessment_id'],'assignment_id':row['assignment_id'],
        'organization_id':row['organization_id'],'situation_id':situation['situation_id'],
        'case_id':situation['case_id'],'case_version':situation['case_version'],'position':situation['position'],
        'phase':phase,'occurred_at':at,'turn_id':turn_id,'finding':cause,'outcome':outcome,
        'plan_checksum':row['plan_checksum'],'source_checksum':situation['input_checksum']})
    previous=c.execute('SELECT payload FROM assessment_problem_outbox WHERE situation_id=%s AND cause_key=%s',(situation['situation_id'],cause['cause_key'])).fetchone()
    payload['history']=[*((previous['payload'].get('history') or []) if previous else []),dict(payload)]
    recorded=c.execute('''INSERT INTO assessment_problem_outbox(problem_id,situation_id,cause_key,payload)
        VALUES(%s,%s,%s,%s::jsonb) ON CONFLICT(situation_id,cause_key) DO UPDATE
        SET payload=EXCLUDED.payload,revision=assessment_problem_outbox.revision+1 RETURNING problem_id,revision''',
        (uuid4(),situation['situation_id'],cause['cause_key'],db.dump(payload))).fetchone()
    actual=c.execute('SELECT state FROM assessment_situations WHERE situation_id=%s',(situation['situation_id'],)).fetchone()
    if actual['state']!='closed':
        db.event(c,situation['situation_id'],'problem',at,payload={'problem_id':str(recorded['problem_id']),'cause_key':cause['cause_key'],'revision':recorded['revision'],'phase':phase,'turn_id':turn_id})


def reconcile(c):
    available=c.execute("SELECT to_regclass('assessment_problem_outbox') IS NOT NULL AS ok").fetchone()
    if not available or not available['ok']:return
    # Claim the outbox row before changing its projection. Another writer
    # can hold that row while it saves a new revision of the same problem.
    rows = c.execute('''SELECT * FROM assessment_problem_outbox WHERE delivered_revision < revision
        ORDER BY problem_id LIMIT 50 FOR UPDATE SKIP LOCKED''').fetchall()
    for row in rows:
        try:
            with c.transaction():
                c.execute('''INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,scope_json)
                    VALUES('alarm',%s,'alarm','assessment_case','checking','alarm',%s::jsonb)
                    ON CONFLICT(source,operation_id,attempt_token) DO UPDATE
                    SET scope_json=EXCLUDED.scope_json,stage_started_at=clock_timestamp()''',
                    (str(row['problem_id']),db.dump(row['payload'])))
                c.execute('UPDATE assessment_problem_outbox SET delivered_revision=%s,last_error=NULL WHERE problem_id=%s',
                          (row['revision'],row['problem_id']))
        except Exception as exc:
            c.execute('UPDATE assessment_problem_outbox SET last_error=%s WHERE problem_id=%s',
                      (type(exc).__name__,row['problem_id']))


def list_rows(c,*,before=None,organization_id=None,limit=50,history=False):
    if history:return []
    return c.execute('''SELECT id*3 AS cursor,operation_id,scope_json,stage_started_at AS updated_at,
        'assessment_case' AS kind FROM preparation_observations WHERE source='alarm' AND kind='assessment_case'
        AND (%s::bigint IS NULL OR id*3<%s) AND (%s::bigint IS NULL OR (scope_json->>'organization_id')::bigint=%s)
        ORDER BY id DESC LIMIT %s''',(before,before,organization_id,organization_id,limit)).fetchall()


def read(c,reference):
    return c.execute('''SELECT id*3 AS cursor,operation_id,scope_json,stage_started_at AS updated_at,
        'assessment_case' AS kind FROM preparation_observations WHERE source='alarm' AND kind='assessment_case'
        AND ('P4K-' || upper(substr(encode(sha256(convert_to('alarm:' || operation_id,'UTF8')),'hex'),1,24)))=%s''',
        (reference,)).fetchone()


def project(row,*,detail=False):
    scope=row['scope_json'];finding=scope['finding']
    value={'kind':'assessment_case','status':'alarm','state':'alarm','reference':observations.reference('alarm',row['operation_id']),
        'organization_id':scope['organization_id'],'assignment_id':scope['assignment_id'],
        'assessment_id':scope['assessment_id'],'situation_id':scope['situation_id'],
        'case_id':scope['case_id'],'case_version':scope['case_version'],'position':scope['position'],
        'summary':finding['premise'],'outcome':scope['outcome'],'outcome_label':scope['outcome'],
        'last_confirmed_at':row['updated_at'].isoformat(),'stage_label':scope['phase'],'active':True}
    if detail:value.update(finding=finding,history=[scope],receipt={'source_checksum':scope['source_checksum'],'plan_checksum':scope['plan_checksum']})
    return value
