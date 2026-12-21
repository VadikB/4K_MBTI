"""Фоновый М6 v1.9: одна работа и один принятый результат AS×IndicatorID."""
from datetime import timedelta
from json import JSONDecodeError
from uuid import UUID, uuid4
from pydantic import ValidationError
from Api.assessment import storage as db
from Api.assessment import addressing, m6_binding, m6_input, m6_policy, m6_result, m6_retry, problems, retirement, submission
from Api.assessment.m6_policy import waiting as _waiting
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
    # Прямой вызов мог получить устаревшие данные до закрытия сбора.
    early = m6_policy.starts_after_as(row['plan_json'])
    row = db.assessment(c, row['assessment_id'], lock=not early)
    if _waiting(row):
        return
    require(root['assessment_id'] == row['assessment_id'] and root['kind'] == 'm6', 'M6_PAIR_OWNER_MISMATCH')
    require(root['payload']['contract'] == 'assessment-closed-as/1', 'M6_CLOSE_CONTRACT_INVALID')
    situation = c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s AND assessment_id=%s',
                         (root['situation_id'],row['assessment_id'])).fetchone()
    require(situation is not None and situation['state'] == 'closed', 'M6_AS_NOT_CLOSED')
    if early:
        m6_binding.verify_closed_as(row, situation)
    if addressing.one_reply(row['plan_json']) and row['status'] == 'collection_closed':
        m6_binding.verify_situation(row, situation)
    final = situation['final_json']
    require(situation['final_checksum'] == root['payload']['checksum'] == checksum(root['payload']['snapshot'])
            and final == root['payload']['snapshot'], 'M6_CLOSED_SOURCE_MISMATCH')
    require(final['source']['targets'] == row['plan_json']['route'][situation['position']]['targets'], 'M6_TARGET_SET_MISMATCH')
    if submission.enabled(row['plan_json']):
        require(final['close_reason'] == submission.TEXT and m6_input.recording(final, [])['has_text'],
                'M6_UNEXPECTED_WORK_FOR_CLOSED_AS')
    targets = final['source']['targets']
    require(bool(targets) and len({t['indicator_id'] for t in targets}) == len(targets), 'M6_TARGET_SET_MISMATCH')
    criteria = m6_input.resolve_criteria(c,row)
    mechanism = row['plan_json'].get('m6_mechanism')
    package = m6_input.prompt_package(mechanism['version'] if mechanism else m6_input.LEGACY_VERSION)
    require(not mechanism or package['ref'] == mechanism, 'M6_PROMPT_CHECKSUM_MISMATCH')
    issues = related_problems(c,situation['situation_id'])
    for ordinal,target in enumerate(targets):
        existing = c.execute('SELECT * FROM assessment_m6_pairs WHERE situation_id=%s AND indicator_id=%s',
                             (situation['situation_id'],target['indicator_id'])).fetchone()
        if existing:
            require(existing['source_checksum'] == situation['final_checksum'], 'M6_PAIR_SOURCE_CHANGED')
            if addressing.one_reply(row['plan_json']):
                accepted = c.execute('SELECT * FROM assessment_m6_results WHERE pair_id=%s',
                                     (existing['id'],)).fetchone()
                m6_binding.verify_pair(c, row, existing, criterion=criteria[target['indicator_id']], accepted=accepted)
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


def fanout_pending(c, *, limit=50):
    candidates = c.execute(f"""SELECT w.id,w.assessment_id,a.plan_json FROM assessment_work w
        JOIN assessments a ON a.assessment_id=w.assessment_id
        WHERE w.kind='m6' AND w.state='queued'
          AND ({retirement.active_sql('a')})
          AND (a.status='collection_closed' OR NOT {m6_policy.deferred_sql('a')})
        ORDER BY w.created_at,w.id LIMIT %s""", (limit,)).fetchall()
    for candidate in candidates:
        early = m6_policy.starts_after_as(candidate['plan_json'])
        row = db.assessment(c,candidate['assessment_id'],lock=not early)
        root = c.execute("""SELECT * FROM assessment_work WHERE id=%s AND state='queued'
            FOR UPDATE SKIP LOCKED""", (candidate['id'],)).fetchone()
        if root is None:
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


def decode_result(response, source, previous=None, *, wire_audit=None):
    content = response.get('content')
    if not isinstance(content, str):
        raise JSONDecodeError('Expected JSON content', '', 0)
    version = source['mechanism']['ref']['version']
    key_audit = []
    if version in {m6_result.IDENTICAL_KEYS_VERSION,m6_result.FRAGMENT_REFERENCE_VERSION,*m6_result.DECISION_VERSIONS}:
        from Api.assessment.wire_projection import collapse_identical_json_keys
        if version in m6_result.RECOVERY_VERSIONS:
            value, key_audit = m6_retry.decode_wire(content)
        else:
            value, key_audit = collapse_identical_json_keys(content)
    else:
        value = decode_json(content)
    if m6_input.is_addressable(source):
        if version in {m6_result.PROJECTED_WIRE_VERSION,m6_result.IDENTICAL_KEYS_VERSION,m6_result.FRAGMENT_REFERENCE_VERSION,*m6_result.DECISION_VERSIONS}:
            from Api.assessment.wire_projection import remove_redundant_fields
            schema = {m6_result.FRAGMENT_REFERENCE_VERSION: m6_result.ReferencedEpisodeWireResult,
                      m6_result.FRAGMENT_DECISION_VERSION: m6_result.ReferencedDecisionWireResult,
                      **dict.fromkeys(m6_result.RANGE_VERSIONS, m6_result.ReferencedDecisionWireResult)}.get(
                          version, m6_result.EpisodeWireResult)
            value, removed = remove_redundant_fields(value, schema)
            if wire_audit is not None:
                wire_audit.extend([*key_audit,*removed])
        return m6_result.canonicalize(value, source, previous), []
    decoded, alignment = m6_result.align_fragments(value, source)
    return m6_result.validate(decoded, source), alignment


def repair_context(c, work_id, repair):
    if not repair:
        return None, None
    prior = c.execute(
        "SELECT response_json FROM assessment_llm_attempts WHERE work_id=%s AND attempt_token=%s",
        (work_id, UUID(repair['m6_repair_attempt_token']))).fetchone()
    require(prior is not None, 'M6_REPAIR_SOURCE_MISSING')
    content = prior['response_json'].get('content')
    try:
        if content and 'previous_decision' in repair['m6_repair']:
            from Api.assessment.wire_projection import collapse_identical_json_keys
            value, _ = collapse_identical_json_keys(content)
        else:
            value = decode_json(content) if content else None
    except ValueError:
        value = None
    return content, value


def replay_context(c, work_id, prior, source):
    repair = prior['response_json'].get('m6_repair_request')
    content, value = repair_context(c, work_id, repair)
    request = m6_input.messages(source, repair=repair['m6_repair'] if repair else None, previous=content)
    require(prior['messages_json'] == request, 'M6_REVALIDATION_SOURCE_CHANGED')
    return request, m6_retry.previous_wire(source, repair, value)


def process(connect,job,provider):
    request = None
    response = None
    error = None
    feedback = None
    addressable = factual = False
    repair = None
    previous_value = None
    try:
        with connect() as c:
            row = db.assessment(c, job['assessment_id'], lock=False)
            if _waiting(row) or not c.execute("""SELECT 1 FROM assessment_work
                WHERE id=%s AND state='running' AND attempt_token=%s""",
                (job['id'], job['attempt_token'])).fetchone():
                return
            item = pair(c,job)
            saved = c.execute('SELECT * FROM assessment_m6_results WHERE pair_id=%s',(item['id'],)).fetchone()
            m6_binding.verify_pair(c, row, item, accepted=saved)
            if saved:
                c.execute("""UPDATE assessment_work SET state='completed',finished_at=clock_timestamp(),error_code=NULL
                    WHERE id=%s AND state='running' AND attempt_token=%s""", (job['id'], job['attempt_token']))
                return
            source = item['input_json']
            addressable = m6_input.is_addressable(source)
            factual = m6_input.uses_factual_episode(source)
            repair = None
            if addressable and job['payload'].get('m6_repair'):
                repair = {key: job['payload'][key] for key in ('m6_repair', 'm6_repair_attempt_token')}
            previous_output, previous_value = repair_context(c, job['id'], repair)
            previous_value = m6_retry.previous_wire(source, repair, previous_value)
            if isinstance(previous_value, m6_result.VerifiedRepairDecision):
                repair['m6_repair'] = {**repair['m6_repair'], 'previous_decision': dict(previous_value)}
            request = m6_input.messages(source, repair=repair['m6_repair'] if repair else None,
                                        previous=previous_output)
        if job['payload'].get('revalidate_attempt_id'):
            with connect() as c:
                prior=c.execute('SELECT messages_json,response_json FROM assessment_llm_attempts WHERE id=%s AND work_id=%s',
                    (UUID(job['payload']['revalidate_attempt_id']),job['id'])).fetchone()
                require(prior is not None, 'M6_REVALIDATION_SOURCE_CHANGED')
                request, previous_value = replay_context(c, job['id'], prior, source)
                from copy import deepcopy
                response=deepcopy(prior['response_json'])
                response['replay']={'attempt_id':job['payload']['revalidate_attempt_id'],'network_call':False}
        else:
            try:
                response = provider(request,job)
            except Exception as exc:
                if addressable:
                    feedback = m6_retry.provider_feedback(exc, source)
                raise
    except Exception as exc:
        error = str(exc) if isinstance(exc,ValueError) else type(exc).__name__
        response = {'content':getattr(exc,'response_content',None),'provider':getattr(exc,'provider',{}),'sent':getattr(exc,'sent',{})}
    if repair:
        response = {**response, 'm6_repair_request': repair}
    with connect() as c:
        try:
            row = db.assessment(c,job['assessment_id'])
        except PermissionError:
            return  # The assessment was physically removed while the provider was running.
        work = c.execute('SELECT * FROM assessment_work WHERE id=%s FOR UPDATE',(job['id'],)).fetchone()
        disposition = 'discarded'
        terminal = False
        if (work['state'] == 'running' and work['attempt_token'] == job['attempt_token']
                and not retirement.unavailable(row)):
            try:
                with c.transaction():
                    if error:
                        raise ValueError(error)
                    item = pair(c,job)
                    if m6_policy.starts_after_as(row['plan_json']):
                        m6_binding.verify_pair(c, row, item)
                    wire_audit = []
                    try:
                        result, alignment = decode_result(response, item['input_json'], previous_value, wire_audit=wire_audit)
                    except ValueError as exc:
                        if addressable:
                            feedback = m6_retry.response_feedback(exc, response.get('content'), source)
                        if wire_audit:
                            response = {**response, 'wire_normalization': wire_audit}
                        raise
                    if wire_audit:
                        response = {**response,'wire_normalization':wire_audit}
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
                next_payload, delayed = job['payload'], False
                if addressable:
                    if factual:
                        feedback = m6_retry.factual_feedback(feedback, response.get('content'), source)
                    if feedback:
                        error = feedback['code']
                        response = {**response, 'm6_feedback': feedback}
                    candidate, delayed = m6_retry.next_attempt(job['payload'], feedback, job['attempt_token'])
                    terminal = terminal or candidate is None or bool(job['payload'].get('revalidate_attempt_id'))
                    if not terminal:
                        next_payload = candidate
                retry_after = db.now(c) + timedelta(seconds=2) if delayed and not terminal else None
                c.execute("UPDATE assessment_work SET state=%s,error_code=%s,lease_until=%s,payload=%s::jsonb WHERE id=%s",
                          ('failed' if terminal else 'queued',error,retry_after,db.dump(next_payload),job['id']))
                disposition = 'rejected'
            if disposition == 'applied' or terminal:
                problems.update_m6(c, row, terminal=terminal)
        c.execute('''INSERT INTO assessment_llm_attempts(id,work_id,attempt_token,messages_json,response_json,error_code,disposition)
            VALUES(%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s) ON CONFLICT(work_id,attempt_token) DO NOTHING''',
            (uuid4(),job['id'],job['attempt_token'],db.dump(request or []),db.dump(response),error,disposition))


def retry(c,identity,work_id,*,revalidate=False):
    row = db.assessment(c,identity)
    require(not retirement.unavailable(row), retirement.ERROR)
    work = c.execute("SELECT * FROM assessment_work WHERE id=%s AND assessment_id=%s FOR UPDATE",(work_id,row['assessment_id'])).fetchone()
    require(work is not None and work['kind'] in {'m6','m6_indicator'} and work['state'] == 'failed', 'M6_NOT_RETRYABLE')
    payload={'max_attempts':work['attempt']+3}
    if revalidate:
        require(work['kind']=='m6_indicator','M6_NOT_REVALIDATABLE')
        item=pair(c,dict(work))
        prior=c.execute("""SELECT id,messages_json,response_json FROM assessment_llm_attempts
            WHERE work_id=%s AND NOT (response_json ? 'replay') ORDER BY created_at DESC,id DESC LIMIT 1""",(work['id'],)).fetchone()
        require(prior is not None, 'M6_REVALIDATION_SOURCE_CHANGED')
        _, previous = replay_context(c,work['id'],prior,item['input_json'])
        require(isinstance(prior['response_json'],dict) and isinstance(prior['response_json'].get('content'),str),
                'M6_REVALIDATION_RESPONSE_UNAVAILABLE')
        decode_result(prior['response_json'],item['input_json'],previous)
        payload.update(revalidate_attempt_id=str(prior['id']),max_attempts=work['attempt']+1)
    c.execute("""UPDATE assessment_work SET state='queued',error_code=NULL,lease_until=clock_timestamp(),
        payload=(payload-ARRAY['revalidate_attempt_id','m6_repair','m6_repair_attempt_token','m6_transport_retried'])||%s::jsonb WHERE id=%s""",
              (db.dump(payload),work['id']))
    problems.update_m6(c, row)
    return {'queued':True,'work_id':str(work['id'])}


def recover_missing_results(c, row):
    """Reuse the original input and an accepted response when available."""
    works = c.execute("""SELECT w.* FROM assessment_work w
        JOIN assessment_m6_pairs p ON p.work_id=w.id
        LEFT JOIN assessment_m6_results r ON r.pair_id=p.id
        WHERE w.assessment_id=%s AND w.kind='m6_indicator' AND w.state='completed' AND r.id IS NULL
        FOR UPDATE OF w""", (row['assessment_id'],)).fetchall()
    for work in works:
        item = pair(c, work)
        m6_binding.verify_pair(c, row, item)
        prior = c.execute("""SELECT id,messages_json,response_json FROM assessment_llm_attempts
            WHERE work_id=%s AND disposition='applied' ORDER BY created_at DESC LIMIT 1""", (work['id'],)).fetchone()
        payload = {'max_attempts': work['attempt'] + 3}
        if prior:
            source = item['input_json']
            _, previous = replay_context(c, work['id'], prior, source)
            decode_result(prior['response_json'], source, previous)
            payload.update(revalidate_attempt_id=str(prior['id']), max_attempts=work['attempt'] + 1)
        c.execute("""UPDATE assessment_work SET state='queued',error_code=NULL,lease_until=clock_timestamp(),
            payload=(payload-ARRAY['revalidate_attempt_id','m6_repair','m6_repair_attempt_token',
                                   'm6_transport_retried'])||%s::jsonb WHERE id=%s""",
            (db.dump(payload), work['id']))


def collection(c,identity):
    row = db.assessment(c,identity,lock=False)
    early = m6_policy.starts_after_as(row['plan_json'])
    closed = c.execute("""SELECT situation_id,position,case_id,case_version,final_json,final_checksum,
        presented_at,closed_at,close_reason FROM assessment_situations
        WHERE assessment_id=%s AND state='closed' ORDER BY position""", (identity,)).fetchall()
    written = addressing.one_reply(row['plan_json']) and row['status'] == 'collection_closed'
    current_contract = submission.enabled(row['plan_json'])
    if written:
        require([str(s['situation_id']) for s in closed] ==
                [item['situation_id'] for item in m6_binding.presented(row)], 'M6_PRESENTED_SOURCE_MISMATCH')
    roots = c.execute("""SELECT id,situation_id,state,error_code FROM assessment_work
        WHERE assessment_id=%s AND kind='m6' ORDER BY created_at,id""", (identity,)).fetchall()
    if row['status'] != 'collection_closed':
        # Следующая AS могла закрыться между двумя чтениями. Её работа
        # попадёт в следующий снимок, а окончательный состав проверяется целиком.
        closed_ids = {item['situation_id'] for item in closed}
        roots = [root for root in roots if root['situation_id'] in closed_ids]
    root_states = {root['situation_id']: root['state'] for root in roots}
    expected_roots = set()
    output = []
    criteria = None
    total = 0
    accepted = 0
    for situation in closed:
        if early:
            m6_binding.verify_closed_as(row, situation)
        if written:
            m6_binding.verify_situation(row, situation)
        final = situation['final_json']
        require(checksum(final) == situation['final_checksum'], 'M6_CLOSED_SOURCE_MISMATCH')
        targets = final['source']['targets']
        target_ids = [target['indicator_id'] for target in targets]
        excluded = None
        if current_contract:
            require(targets == row['plan_json']['route'][situation['position']]['targets']
                    and len(target_ids) == len(set(target_ids)), 'M6_TARGET_SET_MISMATCH')
            recording = m6_input.recording(final, [])
            require(recording['has_text'] == (final['close_reason'] == submission.TEXT), 'M6_SUBMISSION_MISMATCH')
            if recording['has_text']:
                expected_roots.add(situation['situation_id'])
            else:
                excluded = submission.absence_reason(final['close_reason'])
        expected = [] if excluded else target_ids
        total += len(expected)
        rows = c.execute('''SELECT p.id,p.work_id,p.indicator_id,p.source_checksum,p.input_checksum,
            p.assessment_id,p.situation_id,p.ordinal,p.input_json,p.input_json->'target' AS target,p.input_json->'criterion' AS criterion,w.state,w.error_code,
            r.result_json,r.result_checksum FROM assessment_m6_pairs p JOIN assessment_work w ON w.id=p.work_id
            LEFT JOIN assessment_m6_results r ON r.pair_id=p.id WHERE p.situation_id=%s ORDER BY p.ordinal''',(situation['situation_id'],)).fetchall()
        found = [record['indicator_id'] for record in rows]
        require(set(found) <= set(expected), 'M6_RESULT_SET_MISMATCH')
        if current_contract and root_states.get(situation['situation_id']) == 'completed':
            require(found == expected, 'M6_RESULT_SET_MISMATCH')
        for value in rows:
            require(value['source_checksum'] == situation['final_checksum'], 'M6_PAIR_SOURCE_CHANGED')
            if current_contract:
                require(value['state'] != 'completed' or value['result_json'] is not None, 'M6_ACCEPTED_RESULT_MISSING')
                require(value['result_json'] is None or value['state'] == 'completed', 'M6_RESULT_SET_MISMATCH')
            if value['result_json'] is not None:
                require(checksum(value['result_json']) == value['result_checksum'], 'M6_RESULT_CHECKSUM_MISMATCH')
                if early:
                    if criteria is None:
                        criteria = m6_input.resolve_criteria(c, row)
                    m6_binding.verify_pair(c, row, value, criterion=criteria[value['indicator_id']], accepted=value)
                accepted += 1
        output.append({'as_id':str(situation['situation_id']),'case_id':situation['case_id'],'case_version':situation['case_version'],
            'source_checksum':situation['final_checksum'],'expected_targets':expected,
            'records':[{k: v for k, v in x.items()
                        if k not in {'assessment_id','situation_id','ordinal','input_json'}} for x in rows], 'problems':related_problems(c,situation['situation_id']),
            **({'unassessed_targets': [submission.unassessed(key, excluded) for key in target_ids]} if excluded else {})})
    if current_contract:
        require(len(roots) == len(expected_roots) and root_states.keys() == expected_roots, 'M6_RESULT_SET_MISMATCH')
        require(not c.execute('''SELECT 1 FROM assessment_work w
            LEFT JOIN assessment_m6_pairs p ON p.work_id=w.id
            WHERE w.assessment_id=%s AND w.kind='m6_indicator'
              AND (p.id IS NULL OR p.assessment_id<>w.assessment_id OR p.situation_id<>w.situation_id)
            LIMIT 1''', (identity,)).fetchone(), 'M6_RESULT_SET_MISMATCH')
    return db.encoded({'contract':'assessment-m6-collection/1','assessment_id':str(identity),
        'plan_checksum':row['plan_checksum'],'collection_checksum':row['collection_checksum'],
        'collection_closed':row['status'] == 'collection_closed','expected_pairs':total,'accepted_pairs':accepted,
        'ready_for_total':row['status'] == 'collection_closed' and total == accepted and all(x['state'] == 'completed' for x in roots),
        'closed_as':output,'close_events':[{k: x[k] for k in ('id', 'state', 'error_code')} for x in roots]})
