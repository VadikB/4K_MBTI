"""Транзакционные переходы одной Assessment и её фактической истории."""
from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

from Api.assessment import clock, research, storage as db
from Api.assessment import addressing
from Api.assessment.passport import prepare_input
from Api.assessment.validation import require
from Api.llm.provider_contract import load_provider_contract
from Api.m5_case_runtime import checksum


class CollectionClosed(ValueError):
    def __init__(self,result):
        super().__init__('ASSESSMENT_COLLECTION_CLOSED')
        self.result=result


def intervals(c,row):
    return c.execute('SELECT * FROM assessment_clock_intervals WHERE assessment_id=%s ORDER BY started_at,id',
                      (row['assessment_id'],)).fetchall()


def clock_state(c,row,at):
    return clock.inspect(row,intervals(c,row),at)


def visible_items(c,situation,recipient):
    rows=c.execute('''SELECT h.payload FROM assessment_material_deliveries d JOIN assessment_history h ON h.id=d.history_id
        WHERE d.situation_id=%s AND d.recipient=%s ORDER BY h.sequence_no''', (situation['situation_id'],recipient)).fetchall()
    result={}
    for row in rows:
        fact=row['payload'];key=fact['material_id']
        if fact.get('complete',True):result[key]=fact['text']
        elif key not in result:result[key]=fact['text']
        elif fact['text'] not in result[key]:result[key]+='\n'+fact['text']
    return result



def visible_history(c,situation,recipient):
    return [x for x in db.history(c,situation['situation_id'])
            if x['kind'] in {'turn','material'} and (recipient in x['recipients'] or x['author']==recipient)]


def project(c,row,at):
    timing=clock_state(c,row,at)
    research_on=research.enabled(row)
    situation=db.current(c,row)
    current=None
    if situation:
        presented=situation['presented_at'] is not None
        body=(situation['generated_json'] or {}).get('body',{}) if presented else {}
        current={'situation_id':str(situation['situation_id']),'position':situation['position'],
                 'case_id':situation['case_id'],'case_version':situation['case_version'],
                 'state':situation['state'],'revision':situation['revision'],
                 'close_reason':situation['close_reason'],'admission_status':None if research_on else (situation['admission_json'] or {}).get('status'),
                 'scene':body.get('scene'),'assignment':body.get('assignment'),
                 'actors':[{k:a[k] for k in ('id','name','active')} for a in body.get('actors',[])],
                 'default_recipients':body.get('default_recipients',[]),
                 'materials':visible_items(c,situation,'participant') if presented else {},
                 'history':visible_history(c,situation,'participant') if presented else [],
                 'draft':situation['draft_json'] if presented else {}}
    pending=c.execute("""SELECT id,state FROM assessment_actions WHERE assessment_id=%s AND state IN ('pending','failed')
        ORDER BY created_at DESC LIMIT 1""",(row['assessment_id'],)).fetchone()
    from Api.assessment import incidents
    return db.encoded({'assessment_id':str(row['assessment_id']),'assignment_id':row['assignment_id'],
        'problems':[] if research_on else incidents.list_active(c,assessment_id=row['assessment_id']),
        **({'research':True} if research_on else {}),
        'state':row['status'],'position':row['position'],'planned_total':len(row['plan_json']['route']),
        'elapsed_seconds':timing['elapsed_seconds'],'remaining_seconds':timing['remaining_seconds'],
        'calendar_deadline':timing['deadline'],'close_reason':row['close_reason'],
        'current_situation':current,'pending_action':dict(pending) if pending else None,
        'waiting_for_result':row['status']=='collection_closed'})


def deliver(c,situation,material_ids,recipients,at,*,actor='system',event_id=None):
    if addressing.policy(situation['input_json']):
        event = next((rule for rule in situation['generated_json']['body']['events'] if rule['id'] == event_id), None)
        addressing.check(situation['input_json'], event, material_ids, recipients)
    known=set(situation['generated_json']['items'])
    require(set(material_ids)<=known,'ASSESSMENT_UNKNOWN_MATERIAL')
    for material_id in material_ids:
        for recipient in recipients:
            prior=c.execute('''SELECT 1 FROM assessment_material_deliveries
                WHERE situation_id=%s AND material_id=%s AND recipient=%s''',
                (situation['situation_id'],material_id,recipient)).fetchone()
            if prior and visible_items(c,situation,recipient).get(material_id)==situation['generated_json']['items'][material_id]:continue
            eid=db.event(c,situation['situation_id'],'material',at,author=actor,recipients=[recipient],
                payload={'material_id':material_id,'text':situation['generated_json']['items'][material_id],'event_id':event_id,'complete':True})
            c.execute('INSERT INTO assessment_material_deliveries VALUES(%s,%s,%s,%s)',
                (situation['situation_id'],material_id,recipient,UUID(eid)))


def deliver_fragment(c,situation,material_id,text,recipients,at,*,actor,event_id,basis):
    if addressing.policy(situation['input_json']):
        event = next((rule for rule in situation['generated_json']['body']['events'] if rule['id'] == event_id), None)
        addressing.check(situation['input_json'], event, [material_id], recipients)
    for recipient in recipients:
        eid=db.event(c,situation['situation_id'],'material',at,author=actor,recipients=[recipient],
            payload={'material_id':material_id,'text':text,'event_id':event_id,'complete':False,'basis':basis})
        c.execute('INSERT INTO assessment_material_deliveries VALUES(%s,%s,%s,%s)',
                  (situation['situation_id'],material_id,recipient,UUID(eid)))


def prepare_position(c,row,position,at):
    existing=c.execute('SELECT * FROM assessment_situations WHERE assessment_id=%s AND position=%s',
                        (row['assessment_id'],position)).fetchone()
    if existing:return dict(existing)
    identity=uuid4()
    source=prepare_input(row['plan_json'],position,str(identity))
    source['provider']=load_provider_contract()
    source['request_parameters']={'temperature':0.3,'timeout_seconds':source['provider']['defaults']['timeout_seconds'],'max_tokens':source['provider']['defaults']['max_tokens'],'thinking':source['provider']['thinking'],'response_format':{'type':'json_object'}}
    c.execute('''INSERT INTO assessment_situations(situation_id,assessment_id,position,case_id,case_version,state,input_json,input_checksum)
        VALUES(%s,%s,%s,%s,%s,'preparing',%s::jsonb,%s)''',
        (identity,row['assessment_id'],position,source['case']['id'],source['case']['version'],db.dump(source),checksum(source)))
    db.enqueue(c,row,kind='prepare',key=f'prepare:{identity}:initial',payload={'generation':1},situation_id=identity)
    return dict(c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s',(identity,)).fetchone())


def prepare(c,identity,owner,*,at=None):
    row=db.assessment(c,identity,owner=owner)
    at=at or db.now(c)
    expire(c,row,at)
    if row['status']=='planned':
        prepare_position(c,row,row['position'],at)
        c.execute("UPDATE assessments SET status='preparing' WHERE assessment_id=%s",(row['assessment_id'],))
        row['status']='preparing'
    return project(c,row,at)


def open_case(c,row,situation,at):
    require(situation['state']=='ready','ASSESSMENT_CASE_NOT_READY')
    require(row['status']!='collection_closed','ASSESSMENT_COLLECTION_CLOSED')
    if row['started_at'] is None:
        c.execute('''UPDATE assessments SET started_at=%s,elapsed_offset_seconds=elapsed_seconds
            WHERE assessment_id=%s''',(at,row['assessment_id']))
        row['started_at']=at;row['elapsed_offset_seconds']=row['elapsed_seconds']
    c.execute("UPDATE assessments SET status='active',continue_requested=FALSE WHERE assessment_id=%s",(row['assessment_id'],))
    row['status']='active';row['continue_requested']=False
    c.execute("UPDATE assessment_situations SET state='active',presented_at=%s WHERE situation_id=%s",(at,situation['situation_id']))
    situation.update(state='active',presented_at=at)
    c.execute("INSERT INTO assessment_clock_intervals(id,assessment_id,situation_id,kind,started_at) VALUES(%s,%s,%s,'active',%s)",
        (uuid4(),row['assessment_id'],situation['situation_id'],at))
    body=situation['generated_json']['body']
    db.event(c,situation['situation_id'],'opened',at,payload={'position':situation['position']})
    deliver(c,situation,body['opening']['items'],body['opening']['recipients'],at)
    for actor in body['actors']:
        deliver(c,situation,actor['initial_items'],[actor['id']],at)
    for turn in body['initial_turns']:
        db.event(c,situation['situation_id'],'turn',at,author=turn['author'],recipients=turn['recipients'],
                 text=turn['text'],payload={'refs':turn['refs'],'initial':True})
    next_position=row['position']+1
    if next_position<len(row['plan_json']['route']):
        prepare_position(c,row,next_position,at)


def close_case(c,row,situation,at,reason):
    if situation['state']=='closed':return situation['final_json']
    require(situation['presented_at'] is not None,'ASSESSMENT_UNPRESENTED_CASE_CANNOT_CLOSE')
    db.event(c,situation['situation_id'],'closed',at,payload={'reason':reason})
    c.execute('''UPDATE assessment_clock_intervals SET ended_at=%s
        WHERE assessment_id=%s AND situation_id=%s AND ended_at IS NULL''',
        (at,row['assessment_id'],situation['situation_id']))
    problems=c.execute('SELECT problem_id,cause_key,payload FROM assessment_problem_outbox WHERE situation_id=%s ORDER BY problem_id',
                        (situation['situation_id'],)).fetchall()
    final=db.encoded({'schema_version':1,'assessment_id':str(row['assessment_id']),
        'situation_id':str(situation['situation_id']),'position':situation['position'],
        'plan_checksum':row['plan_checksum'],'source':situation['input_json'],
        'generated':situation['generated_json'],'admission':situation['admission_json'],
        'history':db.history(c,situation['situation_id']),'runtime':situation['runtime_json'],
        'draft':situation['draft_json'],'problems':problems,'presented_at':situation['presented_at'],
        'closed_at':at,'close_reason':reason})
    digest=checksum(final)
    c.execute("""UPDATE assessment_situations SET state='closed',closed_at=%s,close_reason=%s,final_json=%s::jsonb,
        final_checksum=%s WHERE situation_id=%s""",(at,reason,db.dump(final),digest,situation['situation_id']))
    db.enqueue(c,row,kind='m6',key=f"m6:{situation['situation_id']}",situation_id=situation['situation_id'],
        payload={'contract':'assessment-closed-as/1','snapshot':final,'checksum':digest})
    situation.update(state='closed',closed_at=at,close_reason=reason,final_json=final,final_checksum=digest)
    return final


def skip_case(c,row,situation,at,reason):
    key=situation['situation_id']
    db.event(c,key,'skipped',at,payload={'reason':reason})
    c.execute("""UPDATE assessment_clock_intervals SET ended_at=%s
        WHERE situation_id=%s AND ended_at IS NULL""", (at,key))
    c.execute("""UPDATE assessment_work SET state='cancelled',finished_at=%s
        WHERE situation_id=%s AND state IN ('queued','running','failed')""", (at,key))
    c.execute("""UPDATE assessment_actions SET state='completed',result_json=%s::jsonb
        WHERE situation_id=%s AND state IN ('pending','failed')""",
        (db.dump({'accepted':True,'state':'skipped'}),key))
    c.execute("""UPDATE assessment_situations SET state='cancelled',close_reason=%s
        WHERE situation_id=%s""", (reason,key))
    from Api.assessment import problems
    problems.finish_admission(c,row,situation,at,outcome='superseded')


def close_collection(c,row,at,reason):
    if row['status']=='collection_closed':return
    current=db.current(c,row)
    if current and current['presented_at'] and current['state'] not in {'closed','cancelled'}:
        if research.marked(row):
            skip_case(c,row,current,at,'research_not_submitted')
        else:
            close_case(c,row,current,at,reason)
    c.execute("""UPDATE assessment_work SET state='cancelled',finished_at=%s
        WHERE assessment_id=%s AND kind NOT IN ('m6','m6_indicator') AND state IN ('queued','running','failed')""",(at,row['assessment_id']))
    c.execute("""UPDATE assessment_situations SET state='cancelled' WHERE assessment_id=%s
        AND presented_at IS NULL AND state<>'cancelled'""",(row['assessment_id'],))
    stats=clock_state(c,row,at)
    composition=db.encoded({'plan':row['plan_json'],'plan_checksum':row['plan_checksum'],
        'presented':c.execute('''SELECT situation_id,position,case_id,case_version,presented_at,closed_at,close_reason,final_checksum
            FROM assessment_situations WHERE assessment_id=%s AND presented_at IS NOT NULL ORDER BY position''',
            (row['assessment_id'],)).fetchall(),'closed_at':at,'reason':reason})
    c.execute("""UPDATE assessments SET status='collection_closed',closed_at=%s,close_reason=%s,continue_requested=FALSE,
        elapsed_seconds=%s,collection_json=%s::jsonb,collection_checksum=%s WHERE assessment_id=%s""",
        (at,reason,stats['elapsed_seconds'],db.dump(composition),checksum(composition),row['assessment_id']))
    c.execute("""UPDATE assessment_actions SET state='completed',result_json=%s::jsonb
        WHERE assessment_id=%s AND state IN ('pending','failed')""",
        (db.dump({'assessment_id':str(row['assessment_id']),'state':'collection_closed','accepted':True,'close_reason':reason}),row['assessment_id']))
    row.update(status='collection_closed',closed_at=at,close_reason=reason,elapsed_seconds=stats['elapsed_seconds'])
    from Api.assessment import incidents, problems
    incidents.supersede_collection(c,row['assessment_id'],at)
    cancelled=c.execute("SELECT * FROM assessment_situations WHERE assessment_id=%s AND state='cancelled'",
                        (row['assessment_id'],)).fetchall()
    for situation in cancelled:
        problems.finish_admission(c,row,situation,at,outcome='superseded')


def expire(c,row,at):
    if row['status']=='collection_closed':return
    state=clock_state(c,row,at)
    if state['expired_at'] is not None:
        close_collection(c,row,state['expired_at'],state['reason'])
    elif state['elapsed_seconds']>row['elapsed_seconds']:
        c.execute('UPDATE assessments SET elapsed_seconds=%s WHERE assessment_id=%s',
                  (state['elapsed_seconds'],row['assessment_id']))
        row['elapsed_seconds']=state['elapsed_seconds']


def read(c,identity,owner,*,at=None):
    row=db.assessment(c,identity,owner=owner)
    at=at or db.now(c)
    expire(c,row,at)
    return project(c,row,at)


def advance(c,row,situation,at):
    next_position=situation['position']+1
    c.execute("UPDATE assessments SET position=%s,status='between',continue_requested=FALSE WHERE assessment_id=%s",
              (next_position,row['assessment_id']))
    row.update(position=next_position,status='between',continue_requested=False)
    if next_position==len(row['plan_json']['route']):close_collection(c,row,at,'route_completed')


def command(c,identity,owner,request_id,request,*,at=None):
    row=db.assessment(c,identity,owner=owner)
    saved=db.receipt(c,row,request_id,request)
    at=at or db.now(c)
    if saved:
        return saved['result_json'] or {'action_id':str(saved['id']),'state':saved['state'],'accepted':True}
    expire(c,row,at)
    if row['status']=='collection_closed':raise CollectionClosed(project(c,row,at))
    require(request.get('expected_position')==row['position'],'ASSESSMENT_POSITION_CONFLICT')
    situation=db.current(c,row)
    kind=request['kind']
    pending=c.execute("SELECT 1 FROM assessment_actions WHERE assessment_id=%s AND state IN ('pending','failed')",
                       (row['assessment_id'],)).fetchone()
    require(not pending or kind in {'retry','finish','skip'},'ASSESSMENT_ACTION_PENDING')
    action_id=db.new_action(c,row,request_id,request,situation_id=situation['situation_id'] if situation else None)
    if kind in {'start','next'}:
        require(row['status'] in {'ready','between','waiting','preparing'},'ASSESSMENT_START_STATE_INVALID')
        if situation is None:situation=prepare_position(c,row,row['position'],at)
        if situation['state']=='ready':open_case(c,row,situation,at)
        else:
            require(situation['state']=='preparing','ASSESSMENT_CASE_PREPARATION_FAILED')
            c.execute("UPDATE assessments SET status='waiting',continue_requested=TRUE WHERE assessment_id=%s",(row['assessment_id'],))
            row.update(status='waiting',continue_requested=True)
    elif kind in {'turn','submit'}:
        require(situation is not None and situation['state']=='active','ASSESSMENT_CASE_NOT_ACTIVE')
        require(str(request.get('situation_id'))==str(situation['situation_id']),'ASSESSMENT_SITUATION_SCOPE_CONFLICT')
        require(request.get('expected_revision')==situation['revision'],'ASSESSMENT_REVISION_CONFLICT')
        body=situation['generated_json']['body']
        recipients=request['recipients'] if 'recipients' in request else body['default_recipients']
        allowed={'participant'}|{a['id'] for a in body['actors']}
        require(isinstance(recipients,list) and set(recipients)<=allowed,'ASSESSMENT_AUDIENCE_INVALID')
        text=request.get('text','')
        require(isinstance(text,str) and (bool(text.strip()) or kind=='submit'),'ASSESSMENT_TEXT_REQUIRED')
        if text:
            turn_id=request.get('turn_id') or str(uuid4())
            db.event(c,situation['situation_id'],'turn',at,author='participant',recipients=recipients,
                     text=text,payload={'request_id':request_id,'submission':kind=='submit'},identity=UUID(turn_id))
        c.execute("UPDATE assessment_situations SET revision=revision+1,draft_json=CASE WHEN %s THEN '{}'::jsonb ELSE draft_json END WHERE situation_id=%s",
                  (bool(text),situation['situation_id']))
        situation['revision']+=1
        if text:situation['draft_json']={}
        from Api.assessment.compiled_dialogue import submission_needs_dialogue
        if kind=='submit' and not (text.strip() and submission_needs_dialogue(c,situation,recipients)):
            close_case(c,row,situation,at,'explicit_submission')
            advance(c,row,situation,at)
        else:
            c.execute("INSERT INTO assessment_clock_intervals(id,assessment_id,situation_id,kind,operation_id,started_at) VALUES(%s,%s,%s,'blocking',%s,%s)",
                (uuid4(),row['assessment_id'],situation['situation_id'],action_id,at))
            db.enqueue(c,row,kind='dialogue',key=f'dialogue:{action_id}',situation_id=situation['situation_id'],action_id=action_id,
                       payload={'phase':'after_submission' if kind=='submit' else 'after_participant',
                                'recipients':recipients,'text':text})
            return {'action_id':str(action_id),'state':'pending','accepted':True}
    elif kind=='finish':
        close_collection(c,row,at,'participant_finished')
    elif kind=='skip':
        require(research.enabled(row) and situation is not None,'ASSESSMENT_SKIP_UNAVAILABLE')
        require(str(request.get('situation_id'))==str(situation['situation_id']),'ASSESSMENT_SITUATION_SCOPE_CONFLICT')
        failed=c.execute("SELECT 1 FROM assessment_actions WHERE situation_id=%s AND state='failed'",
                         (situation['situation_id'],)).fetchone()
        require(situation['state']=='failed' or failed,'ASSESSMENT_SKIP_UNAVAILABLE')
        skip_case(c,row,situation,at,'research_participant_skipped')
        advance(c,row,situation,at)
    elif kind=='retry':
        require(situation is not None,'ASSESSMENT_CASE_NOT_FOUND')
        failed=c.execute("""SELECT * FROM assessment_work WHERE assessment_id=%s AND state='failed'
            AND kind NOT IN ('m6','m6_indicator') AND (NOT %s OR situation_id=%s)
            ORDER BY (situation_id=%s) DESC NULLS LAST,created_at LIMIT 1""", (row['assessment_id'],research.enabled(row),
              situation['situation_id'],situation['situation_id'])).fetchone()
        require(failed is not None,'ASSESSMENT_NOT_RETRYABLE')
        c.execute("""UPDATE assessment_work SET state='queued',error_code=NULL,lease_until=NULL,
            payload=(payload-ARRAY['review_repair','review_repair_attempt_token','review_transport_retried'])||%s::jsonb WHERE id=%s""",
                  (db.dump({'max_attempts':failed['attempt']+3}),failed['id']))
        from Api.assessment import incidents
        incidents.work_state(c,failed,'recovering',situation=situation,at=at)
        if situation['state']=='failed':
            c.execute("UPDATE assessment_situations SET state='preparing' WHERE situation_id=%s",(situation['situation_id'],))
            c.execute("UPDATE assessments SET status='preparing' WHERE assessment_id=%s",(row['assessment_id'],))
            row['status']='preparing'
        if failed['action_id']:
            c.execute("UPDATE assessment_actions SET state='pending' WHERE id=%s",(failed['action_id'],))
    else:
        raise ValueError('ASSESSMENT_COMMAND_UNKNOWN')
    db.finish_action(c,action_id,{})
    result=project(c,row,at)
    db.finish_action(c,action_id,result)
    return result


def draft(c,identity,owner,situation_id,*,value=None,at=None):
    row=db.assessment(c,identity,owner=owner);at=at or db.now(c);expire(c,row,at)
    if row['status']=='collection_closed':raise CollectionClosed(project(c,row,at))
    situation=db.current(c,row)
    require(situation is not None and str(situation['situation_id'])==str(situation_id),'ASSESSMENT_CASE_NOT_CURRENT')
    if value is not None:
        require(row['status']=='active' and situation['state']=='active','ASSESSMENT_COLLECTION_CLOSED')
        previous=situation['draft_json'];version=previous.get('version',0)
        require(value['expected_version']==version,'DRAFT_VERSION_CONFLICT')
        saved={'version':version+1,'text':value['text'],'recipients':value['recipients']}
        c.execute('UPDATE assessment_situations SET draft_json=%s::jsonb WHERE situation_id=%s',
                  (db.dump(saved),situation['situation_id']))
        return saved
    return situation['draft_json']
