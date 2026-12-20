"""Транзакционные переходы одной Assessment и её фактической истории."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from uuid import UUID, uuid4

from psycopg import DatabaseError

from Api.assessment import clock, storage as db
from Api.assessment import addressing, one_reply_presentation, participant_opening, retirement, submission
from Api.assessment.passport import prepare_input
from Api.assessment.validation import require
from Api.llm.provider_contract import load_provider_contract
from Api.m5_case_runtime import checksum


logger = logging.getLogger(__name__)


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


def pending_turn(c, row, situation):
    if not situation or situation['state'] != 'active':
        return None
    return c.execute('''SELECT id,state FROM assessment_actions
        WHERE assessment_id=%s AND situation_id=%s AND state IN ('pending','failed')
            AND request_json->>'kind' IN ('turn','submit')
        ORDER BY created_at DESC,id DESC LIMIT 1''',
        (row['assessment_id'], situation['situation_id'])).fetchone()


def _transition_error(row, situation):
    if row['status'] not in {'ready', 'between', 'preparing'} or row['continue_requested']:
        return 'ASSESSMENT_START_STATE_INVALID'
    if participant_opening.enabled(row['plan_json']):
        return None if situation and situation['state'] == 'ready' else 'ASSESSMENT_CASE_NOT_READY'
    if situation and situation['state'] not in {'ready', 'preparing'}:
        if row['status'] != 'between' or situation['state'] != 'failed':
            return 'ASSESSMENT_CASE_PREPARATION_FAILED'
    return None


def _participant_actions(c, row, situation, at, timing):
    from Api.assessment import recovery

    if row['status'] == 'collection_closed' or timing['expired_at'] is not None:
        return [], '', None, None

    allowed = ['finish']
    message = ''
    target = None
    pending = pending_turn(c, row, situation)
    preparation = situation and recovery.participant_preparation(row, situation)
    if pending:
        if pending['state'] == 'failed':
            message = 'Ответ сохранён. Обработка не завершилась.'
            target = recovery.participant_target(c, row, situation, pending, at)
        else:
            message = 'Ответ сохранён. Ожидаем обработки.'
    elif row['status'] == 'active' and situation and situation['state'] == 'active':
        if not addressing.one_reply(row['plan_json']):
            allowed.append('turn')
        allowed.append('submit')
        if submission.enabled(row['plan_json']):
            allowed.append('skip')
    elif not _transition_error(row, situation):
        allowed.append('start' if row['position'] == 0 else 'next')

    failed_preparation = situation and situation['state'] == 'failed'
    if preparation and failed_preparation:
        message = 'Материалы ситуации пока не удалось подготовить.'
        target = recovery.participant_target(c, row, situation, pending, at)
    elif preparation and situation['state'] == 'preparing':
        message = 'Готовим материалы ситуации.'
    if target:
        allowed.append('retry')
    return allowed, message, target, pending


def _draft_view(situation):
    draft = situation['draft_json']
    # До У02 версия могла сбрасываться при принятии ответа.
    if draft.get('version', 0) < situation['revision']:
        return {**draft, 'version': situation['revision']}
    return draft


def _draft_after_answer(situation, request, text, recipients):
    previous = _draft_view(situation)
    version = previous.get('version', 0)
    edit_id = request.get('draft_edit_id')
    stored_edit_id = previous.get('edit_id')
    if edit_id is not None and stored_edit_id is not None:
        # PUT с этой правкой мог сохраниться до доставки его ответа браузеру.
        same_edit = str(edit_id) == stored_edit_id
    elif request.get('draft_version') is not None:
        same_edit = request['draft_version'] == version
    else:
        same_edit = edit_id is None and stored_edit_id is None
    choices = previous.get('recipient_choices', {})
    saved_recipients = choices.get(request.get('kind'), previous.get('recipients'))
    consumed = same_edit and text.strip() and text == previous.get('text') and recipients == saved_recipients
    updated = previous
    if consumed:
        updated = {'recipient_choices': choices} if choices else {}
    return {**updated, 'version': version + 1}


def _written_body(row, situation):
    source = situation['input_json']
    generated = situation['generated_json']
    body = generated['body']
    require(addressing.one_reply(row['plan_json']) and addressing.one_reply(source)
            and checksum(source) == situation['input_checksum']
            and checksum(generated) == situation['generated_checksum']
            and body.get('contract') == addressing.ONE_REPLY, 'ASSESSMENT_CASE_CHECKSUM_MISMATCH')
    addressing.fixed_recipient(body)
    materials = [card['id'] for card in body['materials']]
    require(materials and len(materials) == len(set(materials)) and set(materials) == set(generated['items'])
            and materials[-1] == body['reply']['material_id'], 'ASSESSMENT_UNKNOWN_MATERIAL')
    return body


def _written_projection(c, row, situation, presented):
    if not presented:
        return {'materials': [], 'reply_to': None}
    body = _written_body(row, situation)
    visible = visible_items(c, situation, 'participant')
    generated = situation['generated_json']
    require(visible == generated['items'], 'ASSESSMENT_UNKNOWN_MATERIAL')
    reply_material_id = body['reply']['material_id']
    projection = {'reply_to': body['reply']['label'],
                  'materials': [{'title': item['title'], 'text': visible[item['id']],
                                 'question': item['id'] == reply_material_id} for item in body['materials']]}
    source = situation['input_json']
    field = one_reply_presentation.FIELD
    if field in source:
        projection['presentation'] = one_reply_presentation.project(
            source[field], source['passport']['Сценарий'], generated['template']['values'],
            body['materials'], visible, reply_material_id)
    return projection


def _closed_written_view(c, row, situation, accepted_reply):
    view = _written_projection(c, row, situation, True)
    return {
        'situation_id': str(situation['situation_id']),
        'position': situation['position'],
        'state': situation['state'],
        'close_reason': situation['close_reason'],
        'case_id': situation['case_id'],
        'case_version': situation['case_version'],
        'materials': view['materials'],
        **({'presentation': view['presentation']} if 'presentation' in view else {}),
        'accepted_reply': accepted_reply,
    }


def _written_submissions(c, situation_id, limit):
    return c.execute("""SELECT text, payload->'submission' AS submission FROM assessment_history
        WHERE situation_id=%s AND kind='turn' AND author='participant' AND payload->>'submission'='true'
        ORDER BY sequence_no DESC LIMIT %s""", (situation_id, limit)).fetchall()


def _previous_written_situation(c, row):
    previous = c.execute("""SELECT * FROM assessment_situations
        WHERE assessment_id=%s AND position=%s AND state='closed' AND presented_at IS NOT NULL""",
        (row['assessment_id'], row['position'] - 1)).fetchone()
    if previous is None:
        return None
    accepted = _written_submissions(c, previous['situation_id'], 1) if previous['close_reason'] == submission.TEXT else []
    return _closed_written_view(c, row, previous, accepted[0]['text'] if accepted else None)


def _last_presented_situation(c, row):
    composition = row['collection_json']
    require(isinstance(composition, dict) and composition.get('plan_checksum') == row['plan_checksum']
            and checksum(composition) == row['collection_checksum'], 'ASSESSMENT_FINAL_COLLECTION_MISMATCH')
    presented = composition.get('presented')
    require(isinstance(presented, list), 'ASSESSMENT_FINAL_COLLECTION_MISMATCH')
    if not presented:
        return None
    previous_position = -1
    for item in presented:
        require(isinstance(item, dict) and type(item.get('position')) is int and item['position'] > previous_position,
                'ASSESSMENT_FINAL_COLLECTION_MISMATCH')
        previous_position = item['position']

    last = presented[-1]
    situation = c.execute("""SELECT * FROM assessment_situations
        WHERE assessment_id=%s AND situation_id=%s AND position=%s AND state='closed'
            AND presented_at IS NOT NULL AND closed_at IS NOT NULL""",
        (row['assessment_id'], UUID(last['situation_id']), last['position'])).fetchone()
    fields = ('situation_id', 'position', 'case_id', 'case_version', 'close_reason', 'final_checksum')
    require(situation and situation['close_reason'] and situation['final_checksum']
            and db.encoded({field: situation[field] for field in fields}) == {field: last[field] for field in fields},
            'ASSESSMENT_FINAL_SITUATION_MISMATCH')
    # TIMESTAMPTZ values are returned in the current connection's time zone.
    for field in ('presented_at', 'closed_at'):
        recorded = datetime.fromisoformat(last[field])
        current = situation[field]
        require(isinstance(current, datetime) and recorded.utcoffset() is not None and current.utcoffset() is not None
                and recorded.astimezone(timezone.utc) == current.astimezone(timezone.utc),
                'ASSESSMENT_FINAL_SITUATION_MISMATCH')
    return situation


def _final_written_situation(c, row):
    try:
        # Optional presentation must not roll back a closure in the caller's transaction.
        with c.transaction():
            situation = _last_presented_situation(c, row)
            if situation is None:
                return None
            view = _closed_written_view(c, row, situation, None)
            if situation['close_reason'] == submission.TEXT:
                accepted = _written_submissions(c, situation['situation_id'], 2)
                if (len(accepted) == 1 and accepted[0]['submission'] is True
                        and isinstance(accepted[0]['text'], str) and submission.has_answer_text(accepted[0]['text'])):
                    view['accepted_reply'] = accepted[0]['text']
                else:
                    logger.warning('ASSESSMENT_FINAL_SUBMISSION_UNCONFIRMED')
            return view
    except (DatabaseError, ValueError, LookupError, TypeError, AttributeError, OverflowError):
        logger.warning('ASSESSMENT_FINAL_SITUATION_UNAVAILABLE')
        return None


def project(c,row,at):
    if retirement.unavailable(row):
        raise ValueError(retirement.ERROR)
    timing=clock_state(c,row,at)
    explicit_ready = participant_opening.enabled(row['plan_json'])
    retired = retirement.retired(row['plan_json'].get('program'))
    closed_written = explicit_ready and row['status'] == 'collection_closed' and not retired
    # A closed historical report still has a processing screen, never a dialogue.
    situation = None if closed_written or retired else db.current(c,row)
    written = addressing.one_reply(row['plan_json'])
    current=None
    if situation:
        presented=situation['presented_at'] is not None
        current={'situation_id':str(situation['situation_id']),'position':situation['position'],
                 'case_id':situation['case_id'],'case_version':situation['case_version'],
                 'state':situation['state'],'revision':situation['revision'],
                 'close_reason':situation['close_reason'],'admission_status':(situation['admission_json'] or {}).get('status'),
                 'draft':_draft_view(situation) if presented else {}}
        if written:
            current.update(_written_projection(c, row, situation, presented))
        else:
            body=(situation['generated_json'] or {}).get('body',{}) if presented else {}
            options = addressing.recipient_options(situation['input_json'], body)
            current.update(scene=body.get('scene'),assignment=body.get('assignment'),
                actors=addressing.participant_actors(situation['input_json'], body) if body else [],
                default_recipients=options['turn']['default'],recipient_options=options,
                materials=visible_items(c,situation,'participant') if presented else {},
                history=visible_history(c,situation,'participant') if presented else [])
    allowed,message,target,pending=_participant_actions(c,row,situation,at,timing)
    from Api.assessment import incidents, m6_policy
    submission_state = {}
    if submission.enabled(row['plan_json']):
        counts = c.execute("""SELECT count(*) FILTER (WHERE close_reason=%s) AS accepted, count(*) AS closed
            FROM assessment_situations WHERE assessment_id=%s AND state='closed'""",
            (submission.TEXT, row['assessment_id'])).fetchone()
        submission_state = {'submission_contract': submission.CONTRACT, 'accepted_answers': counts['accepted']}
        if explicit_ready:
            submission_state.update(participant_opening=participant_opening.CONTRACT, closed_situations=counts['closed'])
            if row['status'] == 'between':
                submission_state['previous_situation'] = _previous_written_situation(c, row)
            elif closed_written:
                submission_state['final_situation'] = _final_written_situation(c, row)
    return db.encoded({'assessment_id':str(row['assessment_id']),'assignment_id':row['assignment_id'],
        **submission_state,
        **({'execution_contract': addressing.ONE_REPLY, 'timing': row['plan_json']['timing']} if written else {}),
        'problems':incidents.list_active(c,assessment_id=row['assessment_id'],
            omit_m6=m6_policy.starts_after_as(row['plan_json']) and row['status'] != 'collection_closed'),
        'state':row['status'],'position':row['position'],'planned_total':len(row['plan_json']['route']),
        'elapsed_seconds':timing['elapsed_seconds'],'remaining_seconds':timing['remaining_seconds'],
        'calendar_deadline':timing['deadline'],'close_reason':row['close_reason'],
        'current_situation':current,'pending_action':dict(pending) if pending else None,
        'allowed_actions':allowed,'status_message':message,'retry_target':target,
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
    retirement.require_available(row["plan_json"].get("program"))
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
    source = situation['input_json']
    structure = source.get('as_structure')
    if addressing.one_reply(row['plan_json']):
        written = _written_body(row, situation)
        opening = {'items': [item['id'] for item in written['materials']], 'recipients': ['participant']}
        holdings, opening_turns = [], []
    elif structure is None:
        opening = body['opening']
        holdings = [(actor['id'], actor['initial_items']) for actor in body['actors']]
        opening_turns = body['initial_turns']
    else:
        opening = {'items':source['spec']['body']['opening']['order'], 'recipients':['participant']}
        holdings = [(key, role['known']) for key, role in structure['roles'].items()]
        generated_items = situation['generated_json']['items']
        opening_turns = [{'author': slot['actor'], 'recipients': ['participant'], 'refs': [slot['material']],
                          'text': generated_items[slot['material']]} for slot in structure['openings']]
    deliver(c,situation,opening['items'],opening['recipients'],at)
    for actor, materials in holdings:
        deliver(c,situation,materials,[actor],at)
    for turn in opening_turns:
        db.event(c,situation['situation_id'],'turn',at,author=turn['author'],recipients=turn['recipients'],
                 text=turn['text'],payload={'refs':turn['refs'],'initial':True})
    next_position=row['position']+1
    if next_position<len(row['plan_json']['route']):
        prepare_position(c,row,next_position,at)


def close_case(c,row,situation,at,reason,*,submitted_text=None):
    if situation['state']=='closed':return situation['final_json']
    require(situation['presented_at'] is not None,'ASSESSMENT_UNPRESENTED_CASE_CANNOT_CLOSE')
    closing = {'reason': reason}
    if addressing.one_reply(row['plan_json']):
        body = _written_body(row, situation)
        closing.update(event_id=body['end_event'], submission=reason in {submission.TEXT, submission.EMPTY},
                       has_text=bool(submitted_text))
    db.event(c,situation['situation_id'],'closed',at,payload=closing)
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
    if not submission.enabled(row['plan_json']) or reason == submission.TEXT:
        db.enqueue(c,row,kind='m6',key=f"m6:{situation['situation_id']}",situation_id=situation['situation_id'],
            payload={'contract':'assessment-closed-as/1','snapshot':final,'checksum':digest})
    situation.update(state='closed',closed_at=at,close_reason=reason,final_json=final,final_checksum=digest)
    return final


def close_collection(c,row,at,reason):
    if row['status']=='collection_closed':return
    current=db.current(c,row)
    if current and current['presented_at'] and current['state'] not in {'closed','cancelled'}:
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
    composition_checksum=checksum(composition)
    c.execute("""UPDATE assessments SET status='collection_closed',closed_at=%s,close_reason=%s,continue_requested=FALSE,
        elapsed_seconds=%s,collection_json=%s::jsonb,collection_checksum=%s WHERE assessment_id=%s""",
        (at,reason,stats['elapsed_seconds'],db.dump(composition),composition_checksum,row['assessment_id']))
    c.execute("""UPDATE assessment_actions SET state='completed',result_json=%s::jsonb
        WHERE assessment_id=%s AND state IN ('pending','failed')""",
        (db.dump({'assessment_id':str(row['assessment_id']),'state':'collection_closed','accepted':True,'close_reason':reason}),row['assessment_id']))
    row.update(status='collection_closed',closed_at=at,close_reason=reason,elapsed_seconds=stats['elapsed_seconds'],
               collection_json=composition,collection_checksum=composition_checksum)
    from Api.assessment import incidents, problems
    incidents.supersede_collection(c,row['assessment_id'],at)
    cancelled=c.execute("SELECT * FROM assessment_situations WHERE assessment_id=%s AND state='cancelled'",
                        (row['assessment_id'],)).fetchall()
    for situation in cancelled:
        problems.finish_admission(c,row,situation,at,outcome='superseded')


def expire(c,row,at):
    if row['status']=='collection_closed' or retirement.unavailable(row):return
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


def _lock_participant_assessment(c, identity, owner):
    from Api.assessment import recovery

    recovery.lock_purge(c)
    assignment = recovery.assignment_scope(c, identity, owner=owner, lock=True)
    if not recovery.active_assignment(assignment):
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    row = db.assessment(c, identity, owner=owner)
    retirement.require_available(row["plan_json"].get("program"))
    return row


def withdraw_command(c, identity, owner, request_id):
    row = _lock_participant_assessment(c, identity, owner)
    receipt = db.participant_receipt(c, identity, owner, request_id)
    if receipt is None:
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    require(submission.enabled(row['plan_json']), 'ASSESSMENT_WITHDRAWAL_UNAVAILABLE')
    if receipt['accepted'] or receipt.get('withdrawn'):
        return receipt
    # Reserve the original key while holding the same Assessment lock as command().
    # A transport retry that arrives afterward must never submit the old payload.
    db.new_action(c, row, request_id, {'kind': db.WITHDRAWN_ACTION}, state=db.WITHDRAWN_ACTION)
    return {'accepted': False, 'withdrawn': True}


def command(c,identity,owner,request_id,request,*,at=None,text_provided=None):
    kind=request['kind']
    if kind=='retry':
        from Api.assessment import recovery

        return recovery.retry(c,identity,owner,request_id,request,at=at)
    row=_lock_participant_assessment(c,identity,owner)
    new_written = submission.enabled(row['plan_json'])
    if new_written and text_provided is False:
        request = {key: value for key, value in request.items() if key != 'text'}
    elif not new_written and kind == 'finish':
        # Keep the canonical request shape used for receipts before №02.
        request = {key: value for key, value in request.items() if key not in {'draft_version', 'draft_edit_id'}}
    if db.recovery_receipt(c,identity,'participant',owner,request_id):
        raise ValueError('ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT')
    saved=db.receipt(c,row,request_id,request)
    if saved:
        return saved['result_json'] or {'action_id':str(saved['id']),'state':saved['state'],'accepted':True}
    require(kind != 'skip' or new_written, 'ASSESSMENT_SKIP_UNAVAILABLE')
    at=at or db.now(c)
    expire(c,row,at)
    if row['status']=='collection_closed':raise CollectionClosed(project(c,row,at))
    require(request.get('expected_position')==row['position'],'ASSESSMENT_POSITION_CONFLICT')
    situation=db.current(c,row)
    written = addressing.one_reply(row['plan_json'])
    if new_written and kind in submission.CONFIRMATIONS:
        submission.validate_command(row, situation, request, _draft_view(situation) if situation else {})
    if written and kind not in {'turn', 'submit'}:
        require('recipients' not in request, addressing.COMMAND_CODE)
    if kind != 'finish':
        require(not pending_turn(c,row,situation),'ASSESSMENT_ACTION_PENDING')
    if kind in {'turn','submit'}:
        require(row['status']=='active' and situation is not None and situation['state']=='active','ASSESSMENT_CASE_NOT_ACTIVE')
        require(str(request.get('situation_id'))==str(situation['situation_id']),'ASSESSMENT_SITUATION_SCOPE_CONFLICT')
        require(request.get('expected_revision')==situation['revision'],'ASSESSMENT_REVISION_CONFLICT')
        body = _written_body(row, situation) if written else situation['generated_json']['body']
        recipients = addressing.command_recipients(situation['input_json'], body, request)
        text=request.get('text','')
        require(isinstance(text,str) and (bool(text.strip()) or kind=='submit'),'ASSESSMENT_TEXT_REQUIRED')
        if written and (not submission.has_answer_text(text) if new_written else not text.strip()):
            text = ''
    if kind in {'start','next'}:
        error = _transition_error(row,situation)
        require(error is None,error)
        explicit_ready = participant_opening.enabled(row['plan_json'])
        if explicit_ready:
            require(kind == ('start' if row['position'] == 0 else 'next'), 'ASSESSMENT_START_STATE_INVALID')
        if explicit_ready or request.get('situation_id') is not None:
            require(situation and str(request.get('situation_id'))==str(situation['situation_id']),
                'ASSESSMENT_SITUATION_SCOPE_CONFLICT')
        if explicit_ready or request.get('expected_revision') is not None:
            require(situation and request.get('expected_revision')==situation['revision'],'ASSESSMENT_REVISION_CONFLICT')
    action_id=db.new_action(c,row,request_id,request,situation_id=situation['situation_id'] if situation else None)
    if kind in {'start','next'}:
        if situation is None:situation=prepare_position(c,row,row['position'],at)
        if situation['state']=='ready':open_case(c,row,situation,at)
        else:
            c.execute("UPDATE assessments SET status='waiting',continue_requested=TRUE WHERE assessment_id=%s",(row['assessment_id'],))
            row.update(status='waiting',continue_requested=True)
    elif kind in {'turn','submit'}:
        if text:
            turn_id=request.get('turn_id') or str(uuid4())
            db.event(c,situation['situation_id'],'turn',at,author='participant',recipients=recipients,
                     text=text,payload={'request_id':request_id,'submission':kind=='submit'},identity=UUID(turn_id))
        updated_draft = _draft_after_answer(situation, request, text, [] if written else recipients)
        c.execute('UPDATE assessment_situations SET revision=revision+1,draft_json=%s::jsonb WHERE situation_id=%s',
                  (db.dump(updated_draft),situation['situation_id']))
        situation['revision']+=1
        situation['draft_json']=updated_draft
        from Api.assessment.compiled_dialogue import submission_needs_dialogue
        if written:
            reason = submission.EMPTY if new_written and not text else submission.TEXT
            close_case(c, row, situation, at, reason, submitted_text=text)
            advance(c, row, situation, at)
        elif kind=='submit' and not (text.strip() and submission_needs_dialogue(c,situation,recipients)):
            close_case(c,row,situation,at,'explicit_submission')
            advance(c,row,situation,at)
        else:
            c.execute("INSERT INTO assessment_clock_intervals(id,assessment_id,situation_id,kind,operation_id,started_at) VALUES(%s,%s,%s,'blocking',%s,%s)",
                (uuid4(),row['assessment_id'],situation['situation_id'],action_id,at))
            db.enqueue(c,row,kind='dialogue',key=f'dialogue:{action_id}',situation_id=situation['situation_id'],action_id=action_id,
                       payload={'phase':'after_submission' if kind=='submit' else 'after_participant',
                                'recipients':recipients,'text':text})
            return {'action_id':str(action_id),'state':'pending','accepted':True}
    elif kind=='skip':
        require(row['status']=='active' and situation and situation['state']=='active','ASSESSMENT_CASE_NOT_ACTIVE')
        close_case(c, row, situation, at, submission.SKIPPED)
        advance(c, row, situation, at)
    elif kind=='finish':
        close_collection(c,row,at,'participant_finished')
    else:
        raise ValueError('ASSESSMENT_COMMAND_UNKNOWN')
    db.finish_action(c,action_id,{})
    result=project(c,row,at)
    db.finish_action(c,action_id,result)
    return result


def draft(c,identity,owner,situation_id,*,value=None,at=None):
    row=_lock_participant_assessment(c,identity,owner);at=at or db.now(c);expire(c,row,at)
    if row['status']=='collection_closed':raise CollectionClosed(project(c,row,at))
    situation=db.current(c,row)
    require(situation is not None and str(situation['situation_id'])==str(situation_id),'ASSESSMENT_CASE_NOT_CURRENT')
    previous=_draft_view(situation)
    if value is not None:
        require(row['status']=='active' and situation['state']=='active','ASSESSMENT_COLLECTION_CLOSED')
        expected_revision=value.get('expected_revision')
        require(expected_revision==situation['revision'] or
                (expected_revision is None and not submission.enabled(row['plan_json'])),
                'ASSESSMENT_REVISION_CONFLICT')
        version=previous.get('version',0)
        require(value['expected_version']==version,'DRAFT_VERSION_CONFLICT')
        if addressing.one_reply(row['plan_json']):
            require(not value.get('recipients') and not value.get('recipient_choices'), addressing.COMMAND_CODE)
        saved={'version':version+1,'text':value['text'],'recipients':value.get('recipients', [])}
        if 'recipient_choices' in value:
            saved['recipient_choices'] = value['recipient_choices']
        if value.get('edit_id') is not None:
            saved['edit_id']=str(value['edit_id'])
        c.execute('UPDATE assessment_situations SET draft_json=%s::jsonb WHERE situation_id=%s',
                  (db.dump(saved),situation['situation_id']))
        return saved
    return previous
