"""Фоновый М6 v1.9: одна работа и один принятый результат AS×IndicatorID."""
from uuid import UUID, uuid4
from pydantic import ValidationError
from Api.assessment import storage as db
from Api.assessment import m6_input, m6_result, problems
from Api.assessment.validation import require, decode_json
from Api.m5_case_runtime import checksum


def ensure_schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS assessment_m6_pairs (
        id UUID PRIMARY KEY,assessment_id UUID NOT NULL REFERENCES assessments(assessment_id),
        situation_id UUID NOT NULL REFERENCES assessment_situations(situation_id),
        work_id UUID NOT NULL UNIQUE REFERENCES assessment_work(id),ordinal INTEGER NOT NULL CHECK(ordinal>=0),
        indicator_id TEXT NOT NULL,source_checksum TEXT NOT NULL,
        input_json JSONB NOT NULL,input_checksum TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        UNIQUE(situation_id,indicator_id),UNIQUE(situation_id,ordinal))''')
    c.execute('''CREATE TABLE IF NOT EXISTS assessment_m6_results (
        id UUID PRIMARY KEY,pair_id UUID NOT NULL UNIQUE REFERENCES assessment_m6_pairs(id),
        result_json JSONB NOT NULL,result_checksum TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())''')
    for table in ('assessment_m6_pairs','assessment_m6_results'):
        c.execute(f'DROP TRIGGER IF EXISTS immutable_assessment_m6 ON {table}')
        c.execute(f'''CREATE TRIGGER immutable_assessment_m6 BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION protect_assessment_recording()''')


def related_problems(c,situation_id):
    rows = c.execute('''SELECT problem_id,revision,payload FROM assessment_problem_outbox
        WHERE situation_id=%s AND payload->>'phase' IS DISTINCT FROM 'm6' ORDER BY problem_id''', (situation_id,)).fetchall()
    return db.encoded([{'problem_id':x['problem_id'],'revision':x['revision'],
        'phase':x['payload']['phase'],'occurred_at':x['payload']['occurred_at'],'turn_id':x['payload']['turn_id'],
        'finding':x['payload']['finding'],'outcome':x['payload']['outcome']} for x in rows])


def fanout(c,row,root):
    require(root['payload']['contract'] == 'assessment-closed-as/1', 'M6_CLOSE_CONTRACT_INVALID')
    situation = c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s AND assessment_id=%s',
                         (root['situation_id'],row['assessment_id'])).fetchone()
    require(situation is not None and situation['state'] == 'closed', 'M6_AS_NOT_CLOSED')
    final = situation['final_json']
    require(situation['final_checksum'] == root['payload']['checksum'] == checksum(root['payload']['snapshot'])
            and final == root['payload']['snapshot'], 'M6_CLOSED_SOURCE_MISMATCH')
    require(final['source']['targets'] == row['plan_json']['route'][situation['position']]['targets'], 'M6_TARGET_SET_MISMATCH')
    targets = final['source']['targets']
    require(bool(targets) and len({t['indicator_id'] for t in targets}) == len(targets), 'M6_TARGET_SET_MISMATCH')
    criteria = m6_input.resolve_criteria(c,row)
    package = m6_input.prompt_package()
    issues = related_problems(c,situation['situation_id'])
    for ordinal,target in enumerate(targets):
        existing = c.execute('SELECT source_checksum FROM assessment_m6_pairs WHERE situation_id=%s AND indicator_id=%s',
                             (situation['situation_id'],target['indicator_id'])).fetchone()
        if existing:
            require(existing['source_checksum'] == situation['final_checksum'], 'M6_PAIR_SOURCE_CHANGED')
            continue
        require(target['indicator_id'] in criteria, 'M6_CRITERION_NOT_FOUND')
        source = m6_input.build(row,final,situation['final_checksum'],target,criteria[target['indicator_id']],issues,package)
        pair_id = uuid4()
        work = db.enqueue(c,row,kind='m6_indicator',key=f"m6-indicator:{situation['situation_id']}:{target['indicator_id']}",
                          situation_id=situation['situation_id'],payload={'pair_id':str(pair_id)})
        require(work is not None, 'M6_PAIR_WORK_CONFLICT')
        c.execute('''INSERT INTO assessment_m6_pairs(id,assessment_id,situation_id,work_id,ordinal,indicator_id,
            source_checksum,input_json,input_checksum) VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)''',
            (pair_id,row['assessment_id'],situation['situation_id'],work['id'],ordinal,target['indicator_id'],
             situation['final_checksum'],db.dump(source),checksum(source)))
    c.execute("UPDATE assessment_work SET state='completed',finished_at=clock_timestamp(),error_code=NULL WHERE id=%s",(root['id'],))


def fanout_pending(c):
    candidates = c.execute("SELECT id,assessment_id FROM assessment_work WHERE kind='m6' AND state='queued' ORDER BY created_at,id LIMIT 50").fetchall()
    for candidate in candidates:
        row = db.assessment(c,candidate['assessment_id'])
        root = c.execute('SELECT * FROM assessment_work WHERE id=%s FOR UPDATE',(candidate['id'],)).fetchone()
        if root['state'] != 'queued':
            continue
        try:
            with c.transaction():
                fanout(c,row,dict(root))
        except Exception as exc:
            code = str(exc) if isinstance(exc,ValueError) else type(exc).__name__
            c.execute("UPDATE assessment_work SET state='failed',error_code=%s WHERE id=%s",(code,root['id']))
            problems.update_m6(c, row, terminal=True)
        else:
            problems.update_m6(c, row)


def pair(c,job):
    found = c.execute('SELECT * FROM assessment_m6_pairs WHERE work_id=%s',(job['id'],)).fetchone()
    require(found is not None and str(found['id']) == job['payload']['pair_id'], 'M6_PAIR_NOT_FOUND')
    require(checksum(found['input_json']) == found['input_checksum'], 'M6_INPUT_CHECKSUM_MISMATCH')
    require(str(found['assessment_id']) == str(job['assessment_id']) and str(found['situation_id']) == str(job['situation_id']), 'M6_PAIR_OWNER_MISMATCH')
    return dict(found)


def process(connect,job,provider):
    request = None
    response = None
    error = None
    try:
        with connect() as c:
            item = pair(c,job)
            if c.execute('SELECT 1 FROM assessment_m6_results WHERE pair_id=%s',(item['id'],)).fetchone():
                c.execute("UPDATE assessment_work SET state='completed',finished_at=clock_timestamp() WHERE id=%s",(job['id'],))
                return
            request = m6_input.messages(item['input_json'])
        if job['payload'].get('revalidate_attempt_id'):
            with connect() as c:
                prior=c.execute('SELECT messages_json,response_json FROM assessment_llm_attempts WHERE id=%s AND work_id=%s',
                    (UUID(job['payload']['revalidate_attempt_id']),job['id'])).fetchone()
                require(prior is not None and prior['messages_json']==request,'M6_REVALIDATION_SOURCE_CHANGED')
                from copy import deepcopy
                response=deepcopy(prior['response_json'])
                response['replay']={'attempt_id':job['payload']['revalidate_attempt_id'],'network_call':False}
        else:response = provider(request,job)
    except Exception as exc:
        error = str(exc) if isinstance(exc,ValueError) else type(exc).__name__
        response = {'content':getattr(exc,'response_content',None),'provider':getattr(exc,'provider',{}),'sent':getattr(exc,'sent',{})}
    with connect() as c:
        row = db.assessment(c,job['assessment_id'])
        work = c.execute('SELECT * FROM assessment_work WHERE id=%s FOR UPDATE',(job['id'],)).fetchone()
        disposition = 'discarded'
        terminal = False
        if work['state'] == 'running' and work['attempt_token'] == job['attempt_token']:
            try:
                with c.transaction():
                    if error:
                        raise ValueError(error)
                    item = pair(c,job)
                    decoded,alignment=m6_result.align_fragments(decode_json(response['content']),item['input_json'])
                    result = m6_result.validate(decoded,item['input_json'])
                    final = {'contract':'assessment-m6-result/1','assessment_id':str(row['assessment_id']),
                        'as_id':str(item['situation_id']),'case':item['input_json']['as']['case'],
                        'source_checksum':item['source_checksum'],'input_checksum':item['input_checksum'],
                        'criterion_ref':item['input_json']['criterion']['ref'],
                        'mechanism_ref':item['input_json']['mechanism']['ref'],'result':result}
                    if alignment:final['fragment_alignment']=alignment
                    if response.get('replay'):final['accepted_response_ref']=response['replay']
                    c.execute('''INSERT INTO assessment_m6_results(id,pair_id,result_json,result_checksum)
                        VALUES(%s,%s,%s::jsonb,%s) ON CONFLICT(pair_id) DO NOTHING''',
                        (uuid4(),item['id'],db.dump(final),checksum(final)))
                    c.execute("UPDATE assessment_work SET state='completed',finished_at=clock_timestamp(),error_code=NULL WHERE id=%s",(job['id'],))
                disposition = 'applied'
            except Exception as exc:
                error = 'M6_OUTPUT_SCHEMA_INVALID' if isinstance(exc,ValidationError) else str(exc) if isinstance(exc,ValueError) else type(exc).__name__
                terminal = job['attempt'] >= job['payload'].get('max_attempts',3)
                c.execute("UPDATE assessment_work SET state=%s,error_code=%s,lease_until=NULL WHERE id=%s",
                          ('failed' if terminal else 'queued',error,job['id']))
                disposition = 'rejected'
            if disposition == 'applied' or terminal:
                problems.update_m6(c, row, terminal=terminal)
        c.execute('''INSERT INTO assessment_llm_attempts(id,work_id,attempt_token,messages_json,response_json,error_code,disposition)
            VALUES(%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s) ON CONFLICT(work_id,attempt_token) DO NOTHING''',
            (uuid4(),job['id'],job['attempt_token'],db.dump(request or []),db.dump(response),error,disposition))


def retry(c,identity,work_id,*,revalidate=False):
    row = db.assessment(c,identity)
    work = c.execute("SELECT * FROM assessment_work WHERE id=%s AND assessment_id=%s FOR UPDATE",(work_id,row['assessment_id'])).fetchone()
    require(work is not None and work['kind'] in {'m6','m6_indicator'} and work['state'] == 'failed', 'M6_NOT_RETRYABLE')
    payload={'max_attempts':work['attempt']+3}
    if revalidate:
        require(work['kind']=='m6_indicator','M6_NOT_REVALIDATABLE')
        item=pair(c,dict(work))
        prior=c.execute("""SELECT id,messages_json,response_json FROM assessment_llm_attempts
            WHERE work_id=%s AND NOT (response_json ? 'replay') ORDER BY created_at DESC,id DESC LIMIT 1""",(work['id'],)).fetchone()
        require(prior is not None and prior['messages_json']==m6_input.messages(item['input_json']),'M6_REVALIDATION_SOURCE_CHANGED')
        require(isinstance(prior['response_json'],dict) and isinstance(prior['response_json'].get('content'),str),
                'M6_REVALIDATION_RESPONSE_UNAVAILABLE')
        decoded,_=m6_result.align_fragments(decode_json(prior['response_json']['content']),item['input_json'])
        m6_result.validate(decoded,item['input_json'])
        payload.update(revalidate_attempt_id=str(prior['id']),max_attempts=work['attempt']+1)
    c.execute("UPDATE assessment_work SET state='queued',error_code=NULL,payload=(payload-'revalidate_attempt_id')||%s::jsonb WHERE id=%s",
              (db.dump(payload),work['id']))
    problems.update_m6(c, row)
    return {'queued':True,'work_id':str(work['id'])}


def collection(c,identity):
    row = db.assessment(c,identity)
    closed = c.execute("SELECT situation_id,case_id,case_version,final_json,final_checksum FROM assessment_situations WHERE assessment_id=%s AND state='closed' ORDER BY position",(identity,)).fetchall()
    output = []
    total = 0
    accepted = 0
    for situation in closed:
        require(checksum(situation['final_json']) == situation['final_checksum'], 'M6_CLOSED_SOURCE_MISMATCH')
        targets = situation['final_json']['source']['targets']
        total += len(targets)
        rows = c.execute('''SELECT p.id,p.work_id,p.indicator_id,p.source_checksum,p.input_checksum,
            p.input_json->'target' AS target,p.input_json->'criterion' AS criterion,w.state,w.error_code,
            r.result_json,r.result_checksum FROM assessment_m6_pairs p JOIN assessment_work w ON w.id=p.work_id
            LEFT JOIN assessment_m6_results r ON r.pair_id=p.id WHERE p.situation_id=%s ORDER BY p.ordinal''',(situation['situation_id'],)).fetchall()
        require({x['indicator_id'] for x in rows} <= {t['indicator_id'] for t in targets}, 'M6_RESULT_SET_MISMATCH')
        for value in rows:
            require(value['source_checksum'] == situation['final_checksum'], 'M6_PAIR_SOURCE_CHANGED')
            if value['result_json'] is not None:
                require(checksum(value['result_json']) == value['result_checksum'], 'M6_RESULT_CHECKSUM_MISMATCH')
                accepted += 1
        output.append({'as_id':str(situation['situation_id']),'case_id':situation['case_id'],'case_version':situation['case_version'],
            'source_checksum':situation['final_checksum'],'expected_targets':[t['indicator_id'] for t in targets],
            'records':[dict(x) for x in rows], 'problems':related_problems(c,situation['situation_id'])})
    roots = c.execute("SELECT id,state,error_code FROM assessment_work WHERE assessment_id=%s AND kind='m6' ORDER BY created_at,id",(identity,)).fetchall()
    return db.encoded({'contract':'assessment-m6-collection/1','assessment_id':str(identity),
        'plan_checksum':row['plan_checksum'],'collection_checksum':row['collection_checksum'],
        'collection_closed':row['status'] == 'collection_closed','expected_pairs':total,'accepted_pairs':accepted,
        'ready_for_total':row['status'] == 'collection_closed' and total == accepted and all(x['state'] == 'completed' for x in roots),
        'closed_as':output,'close_events':[dict(x) for x in roots]})
