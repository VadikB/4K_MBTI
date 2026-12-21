"""Один provider request на durable шаг. Закрытый AS передаётся М6, но не исполняется здесь."""
from __future__ import annotations
import json
import logging
import threading
from datetime import timedelta
from time import monotonic
from uuid import uuid4
from Api.assessment import storage as db, runtime, problems, as_review, llm_retry, incidents, addressing, compiled_as, compiled_dialogue, m6_observation, substantive_review
from Api.assessment.recovery import accepted_work, active_assignment, assignment_scope, lock_purge
from Api.assessment.passport import messages
from Api.assessment import one_reply_templates, participant_opening, retirement
from Api.assessment.validation import require, validate_generated, review, evidence, nonempty, decode_json
from Api.config import settings
from Api import database
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.llm.priority import shared_slots, reserved_slot, using_priority
from Api.m5_case_runtime import checksum

logger=logging.getLogger(__name__)
KINDS=('prepare','review','dialogue','character','m6_indicator','report')
MAX_ATTEMPTS=3


def _eligible_work_sql():
    from Api.assessment.one_reply import permitted_sql
    # Приостановленные работы остаются в БД. Для закрытых оценок продолжается
    # только обработка уже собранного материала и выпуск отчёта.
    return f"""EXISTS (SELECT 1 FROM assessments a WHERE a.assessment_id=w.assessment_id
        AND {permitted_sql('a')}
        AND (NOT ({retirement.retired_sql('a')})
             OR (a.status='collection_closed' AND w.kind IN ('m6','m6_indicator','report'))))"""


class UnprovenDialogueWork(ValueError):
    pass


def review_messages(c, source, job):
    payload = job['payload']
    repair = payload.get('review_repair')
    previous = None
    if repair and as_review.uses_catalog(source):
        prior = c.execute(
            "SELECT response_json FROM assessment_llm_attempts WHERE work_id=%s AND attempt_token=%s",
            (job['id'], payload['review_repair_attempt_token'])).fetchone()
        require(prior is not None, 'AS_REVIEW_REPAIR_SOURCE_MISSING')
        previous = prior['response_json'].get('content')
    return messages(source, 'review', candidate=payload['candidate'], previous_error=payload.get('repair'),
                    review_repair=repair, previous_output=previous)


def context(c,job):
    lock_purge(c)
    assignment = assignment_scope(c, job['assessment_id'], lock=True)
    row=db.assessment(c,job['assessment_id'])
    if retirement.retired(row['plan_json'].get('program', {})):
        raise PermissionError(retirement.ERROR)
    if not c.execute('''SELECT 1 FROM assessment_work WHERE id=%s AND state='running'
        AND attempt_token=%s FOR UPDATE''', (job['id'],job['attempt_token'])).fetchone():
        return None
    runtime.expire(c,row,db.now(c))
    situation=c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s',(job['situation_id'],)).fetchone()
    situation=dict(situation)
    if row['status']=='collection_closed' or situation['state'] in {'closed','cancelled'}:return None
    if not active_assignment(assignment):
        runtime.close_collection(c,row,db.now(c),'assignment_revoked')
        return None
    source=situation['input_json'];kind=job['kind'];payload=job['payload']
    require(checksum(source)==situation['input_checksum'],'AS_INPUT_CHECKSUM_MISMATCH')
    if kind in {'dialogue','character'} and not accepted_work(c,row,situation,job,action_state='pending'):
        raise UnprovenDialogueWork(addressing.COMMAND_CODE)
    if kind=='prepare':
        return messages(source,'generation',previous_error=payload.get('repair'),
                        content_patch=payload.get('content_patch'))
    if kind=='review':
        return review_messages(c, source, job)
    if kind=='dialogue':
        if compiled_as.enabled(source):
            return messages(source,'dialogue',action=compiled_dialogue.context(
                source,situation,db.history(c,situation['situation_id']),payload),previous_error=payload.get('repair'))
        body=situation['generated_json']['body']
        constraints={'participant_id':'participant',
            'recipient_ids':['participant',*[a['id'] for a in body['actors']]],
            'respondent_ids_already_completed':payload.get('responded',[]),
            'eligible_respondent_ids':[actor for actor in addressing.legacy_responders(body,payload.get('recipients',[]))
                if actor not in payload.get('responded',[])],
            'event_bindings':[{'id':e['id'],'kind':e['kind'],'actor':e['actor'],
                'audience':e['audience'],'recipients':e['recipients'],'items':e['items'],
                'fragments':{} if e['kind']=='reveal' else 'exact_actual_transferred_text_only'} for e in body['events']]}
        return messages(source,'dialogue',candidate=situation['generated_json'],
            history=db.history(c,situation['situation_id']),action={**payload,'execution_constraints':constraints},previous_error=payload.get('repair'))
    if compiled_as.enabled(source):
        actor_id = payload['actor']
        role = source['as_structure']['roles'][actor_id]
        actor = {'id': actor_id, 'name': role['name'], 'role': role['name']}
        history, items = compiled_dialogue.character_context(c,situation,payload)
        reply = payload['replies'][actor_id]
        action = {'recipients': payload['recipients'], 'reply_rule': reply['rule'],
                  'allowed_material_refs': list(items),
                  'allowed_visible_turn_refs': [entry['id'] for entry in history]}
        if reply.get('trial'):
            trigger = next((entry for entry in history if entry['author'] == 'participant'
                            and entry['sequence_no'] == payload.get('trigger_sequence')), None)
            trial = m6_observation.trial_fact(reply['trial'], trigger)
            if trial:
                action['observation_turn_ref'] = trial['turn_id']
        if reply['mode'] == 'transfer_reply':
            transfer = compiled_dialogue.received_information(c, situation, job)
            if transfer:
                action['received_information'] = {'turn_ref': transfer['payload']['trigger_turn_id'],
                                                  'text': transfer['text']}
        return messages(source,'character',actor=actor,
                        history=history,visible_items=items,
                        action=action,
                        previous_error=payload.get('repair'))
    actor=next(a for a in situation['generated_json']['body']['actors'] if a['id']==payload['actor'])
    return messages(source,'character',actor={k:actor[k] for k in ('id','name','role')},
        history=runtime.visible_history(c,situation,actor['id']),visible_items=runtime.visible_items(c,situation,actor['id']),action={'recipients':payload['recipients']},previous_error=payload.get('repair'))


def finish_operation(c,row,situation,job,at):
    c.execute("UPDATE assessment_clock_intervals SET ended_at=%s WHERE operation_id=%s AND ended_at IS NULL",(at,job['action_id']))
    db.finish_action(c,job['action_id'],{})
    db.finish_action(c,job['action_id'],runtime.project(c,row,at))


def director(c,row,situation,job,value,at):
    require(isinstance(value,dict) and set(value)=={'intent','basis','events','respondents','state'},'AS_DIRECTOR_FIELDS_INVALID')
    require(value['intent'] in {'continue','submit','clarify','alternative'} and isinstance(value['state'],dict),'AS_DIRECTOR_INTENT_INVALID')
    history=db.history(c,situation['situation_id']);body=situation['generated_json']['body'];payload=job['payload']
    if value['intent']!='continue':
        facts=evidence(history,value['basis'])
        if value['intent'] in {'submit','clarify'}:require(any(x['author']=='participant' and x['kind']=='turn' for x in facts),'AS_PARTICIPANT_INTENT_REQUIRED')
    require(isinstance(value['respondents'],list) and len(set(value['respondents']))==len(value['respondents']),'AS_RESPONDENTS_INVALID')
    eligible = addressing.legacy_responders(body, payload.get('recipients',[]))
    require(all(actor in eligible for actor in value['respondents']),'AS_UNADDRESSED_RESPONSE')
    applied=list(situation['runtime_json'].get('events',[]))
    require(isinstance(value['events'],list),'AS_EVENTS_INVALID')
    for event in value['events']:
        require(isinstance(event,dict) and set(event)=={'id','author','recipients','items','basis','fragments'},'AS_EVENT_FIELDS_INVALID')
        rule=next((x for x in body['events'] if x['id']==event['id']),None)
        require(rule is not None,'AS_UNKNOWN_EVENT')
        addressing.check(situation['input_json'], rule, event['items'], event['recipients'],
                         actual=payload.get('recipients', ()))
        evidence(history,event['basis'])
        actor=event['author']
        require(actor in (rule['actor'] if isinstance(rule['actor'],list) else [rule['actor']]),'AS_EVENT_AUTHOR_CHANGED')
        require(rule['repeatable'] or rule['id'] not in applied,'AS_EVENT_ALREADY_APPLIED')
        require((event['recipients']==rule['recipients'] if rule['audience']=='fixed' else bool(event['recipients']) and set(event['recipients'])<=set(rule['recipients'])) and set(event['items'])<=set(rule['items']),'AS_EVENT_BINDING_CHANGED')
        require(isinstance(event['fragments'],dict) and set(event['fragments'])<=set(event['items']),'AS_FRAGMENT_INVALID')
        if value['intent'] in {'submit','alternative'} and rule['kind']=='reveal':
            require(not rule['items'],'AS_NEW_MATERIAL_AFTER_END_FORBIDDEN')
        if rule['kind']=='transfer':
            known=runtime.visible_items(c,situation,actor)
            require(set(rule['items'])<=set(known),'AS_TRANSFER_NOT_KNOWN')
            if actor=='participant':
                own=[h for h in evidence(history,event['basis']) if h['author']=='participant' and h['kind']=='turn']
                require(any(set(event['recipients'])<=set(h['recipients']) for h in own),'AS_TRANSFER_NOT_ADDRESSED')
        if rule['kind']=='transfer':
            facts=evidence(history,event['basis'])
            authored=[h for h in facts if h['kind']=='turn' and h['author']==actor and set(event['recipients'])<=set(h['recipients'])]
            for material_id in event['items']:
                fragment=event['fragments'].get(material_id)
                if fragment is None:
                    require(any(situation['generated_json']['items'][material_id] in h['text'] for h in authored),'AS_FULL_TRANSFER_NOT_ACTUAL')
                    runtime.deliver(c,situation,[material_id],event['recipients'],at,actor=actor,event_id=rule['id'])
                else:
                    require(nonempty(fragment) and any(fragment in h['text'] for h in authored),'AS_FRAGMENT_NOT_ACTUAL')
                    runtime.deliver_fragment(c,situation,material_id,fragment,event['recipients'],at,actor=actor,event_id=rule['id'],basis=event['basis'])
        else:
            require(event['items']==rule['items'] and not event['fragments'],'AS_REVEAL_BINDING_CHANGED')
            runtime.deliver(c,situation,rule['items'],event['recipients'],at,actor=actor,event_id=rule['id'])
            if actor not in {'system','participant'} and addressing.policy(situation['input_json']) is None:
                runtime.deliver(c,situation,rule['items'],[actor],at,actor='system',event_id=rule['id'])
        db.event(c,situation['situation_id'],'event',at,author=actor,recipients=event['recipients'],payload=event)
        applied.append(rule['id'])
    state={'events':applied,'participant_state':value['state']}
    c.execute('UPDATE assessment_situations SET runtime_json=%s::jsonb WHERE situation_id=%s',(db.dump(state),situation['situation_id']))
    situation['runtime_json']=state
    if value['intent']=='alternative':
        alternative=body['completion']['alternative'];require(alternative is not None,'AS_ALTERNATIVE_NOT_ALLOWED')
        facts=evidence(history,value['basis'])
        require(any(x['author']=='participant' and x['kind']=='turn' for x in facts),'AS_ALTERNATIVE_OWN_ACTION_MISSING')
        needed=value['state'].get('required_respondents')
        require(isinstance(needed,list) and set(needed)<=set(alternative['required_respondents']),'AS_ALTERNATIVE_RESPONDENTS_INVALID')
        require(all(any(x['author']==actor and x['kind']=='turn' for x in facts) for actor in needed),'AS_ALTERNATIVE_RESPONSES_MISSING')
        runtime.close_case(c,row,situation,at,'passport_alternative');runtime.advance(c,row,situation,at)
        finish_operation(c,row,situation,job,at);return
    if value['intent']=='submit':
        runtime.close_case(c,row,situation,at,'clear_submission');runtime.advance(c,row,situation,at)
        finish_operation(c,row,situation,job,at);return
    if value['intent']=='clarify':
        db.event(c,situation['situation_id'],'turn',at,author='system',recipients=['participant'],text=body['completion']['intent_clarification'],payload={'intent_clarification':True})
    respondents=value['respondents']
    require(not set(respondents)&set(payload.get('responded',[])),'AS_DUPLICATE_CHARACTER_RESPONSE')
    if respondents:
        trigger=max(h['sequence_no'] for h in history if h['author']=='participant' and h['kind']=='turn')
        remaining=respondents[1:]
        db.enqueue(c,row,kind='character',key=f"character:{job['action_id']}:{respondents[0]}",
            situation_id=situation['situation_id'],action_id=job['action_id'],payload={
                'actor':respondents[0],'remaining':remaining,'trigger_sequence':trigger,'recipients':list(dict.fromkeys(['participant',*payload['recipients']])),'responded':payload.get('responded',[])})
    else:finish_operation(c,row,situation,job,at)


def apply(c,row,situation,job,value,at,*,previous_review=None):
    kind=job['kind'];payload=job['payload'];source=situation['input_json']
    if kind=='prepare':
        if one_reply_templates.enabled(source):
            value = one_reply_templates.assemble(source, value, payload.get('content_patch'))
        elif compiled_as.enabled(source):
            if compiled_as.addressable_content(source):
                value = compiled_as.complete_content(source,value,payload.get('content_patch'))
            value = compiled_as.assemble(source,value)
        else:
            validate_generated(source,value)
        db.enqueue(c,row,kind='review',key=f"review:{job['id']}:{job['attempt']}",situation_id=situation['situation_id'],
                   payload={'candidate':value,'generation':payload['generation']})
    elif kind=='review':
        candidate=payload['candidate']
        if one_reply_templates.enabled(source):
            one_reply_templates.validate_generated(source, candidate)
        else:
            validate_generated(source, candidate)
        addressed_review = substantive_review.enabled(source)
        catalog_review = as_review.uses_catalog(source)
        if addressed_review:
            result = substantive_review.evaluate(source,candidate,value,payload.get('review_repair'))
        elif catalog_review:
            result = as_review.evaluate(source,candidate,value,previous_review)
        else:
            result = review(source,candidate,value)
        for finding in result['issues']:
            if catalog_review or addressed_review:
                public=as_review.registry_finding(finding,job['id'],result['catalog_checksum'])
            else:
                public={'cause_key':'legacy-admission:'+checksum(finding['cause_key'])[:24],'kind':finding['kind'],
                        'requirement':'Допуск AS','premise':'Рецензент зарегистрировал замечание к AS',
                        'consequence':result['status'],'sources_checked':['review'],
                        'evidence':{'work_id':str(job['id'])}}
            problems.record(c,row,situation,public,phase='admission',at=at,outcome=result['status'])
        if not result['admitted']:
            if (catalog_review or addressed_review) and payload['generation']>=MAX_ATTEMPTS:
                c.execute("UPDATE assessment_situations SET state='failed' WHERE situation_id=%s",
                          (situation['situation_id'],))
                return 'AS_REPAIR_EXHAUSTED'
            require(payload['generation']<MAX_ATTEMPTS,'AS_REPAIR_EXHAUSTED')
            repair = {'generation':payload['generation']+1,'repair':result}
            if addressed_review:
                repair['content_patch'] = substantive_review.repair_content(candidate,result)
            db.enqueue(c,row,kind='prepare',key=f"repair:{job['id']}",situation_id=situation['situation_id'],
                       payload=repair)
            return
        # A command from before admission cannot open the ready revision on delivery or replay.
        revision_increment = int(situation['state'] == 'preparing' and participant_opening.enabled(row['plan_json']))
        c.execute("""UPDATE assessment_situations SET state='ready',generated_json=%s::jsonb,generated_checksum=%s,
            admission_json=%s::jsonb,revision=revision+%s WHERE situation_id=%s""",
            (db.dump(candidate),checksum(candidate),db.dump(result),revision_increment,situation['situation_id']))
        situation.update(state='ready',generated_json=candidate,generated_checksum=checksum(candidate),admission_json=result)
        if revision_increment:
            situation['revision'] += revision_increment
        problems.finish_admission(c,row,situation,at)
        if situation['position']==row['position']:
            if row['continue_requested']:runtime.open_case(c,row,situation,at)
            elif row['status']=='preparing':c.execute("UPDATE assessments SET status='ready' WHERE assessment_id=%s",(row['assessment_id'],))
    elif kind=='dialogue':
        if compiled_as.enabled(source):
            compiled_dialogue.apply(c,row,situation,job,value,at,finish_operation)
        else:
            director(c,row,situation,job,value,at)
    elif compiled_as.enabled(source):
        compiled_dialogue.save_character(c,row,situation,job,value,at)
    else:
        require(isinstance(value,dict) and set(value)=={'text','refs'} and nonempty(value['text']) and isinstance(value['refs'],list),'AS_CHARACTER_RESPONSE_INVALID')
        require(set(value['refs'])<=set(runtime.visible_items(c,situation,payload['actor'])),'AS_CHARACTER_HIDDEN_SOURCE')
        db.event(c,situation['situation_id'],'turn',at,author=payload['actor'],recipients=payload['recipients'],text=value['text'],payload={'refs':value['refs'],'action_id':str(job['action_id'])})
        remaining=payload['remaining']
        if remaining:
            db.enqueue(c,row,kind='character',key=f"character:{job['action_id']}:{remaining[0]}",situation_id=situation['situation_id'],action_id=job['action_id'],
                       payload={**payload,'actor':remaining[0],'remaining':remaining[1:],'responded':[*payload.get('responded',[]),payload['actor']]})
        else:
            db.enqueue(c,row,kind='dialogue',key=f"after-responses:{job['id']}",situation_id=situation['situation_id'],action_id=job['action_id'],
                       payload={'phase':'after_responses','trigger_sequence':payload['trigger_sequence'],'recipients':payload['recipients'],'responded':[*payload.get('responded',[]),payload['actor']]})


def process(connect,job,provider,*,at=None):
    if job['kind']=='report':
        from Api.assessment import report
        report.process(connect,job)
        return
    """Внешний вызов между транзакциями; исходный ответ фиксируется даже после отмены."""
    if job['kind']=='m6_indicator':
        from Api.assessment import m6
        m6.process(connect,job,provider)
        return
    preflight_error = None
    context_error = None
    with connect() as c:
        try:
            request = context(c,job)
        except PermissionError:
            return
        except UnprovenDialogueWork as exc:
            request = None
            preflight_error = str(exc)
        except substantive_review.SnapshotMismatch as exc:
            request = None
            context_error = exc
    response = {} if context_error else None
    error = preflight_error
    provider_error = None
    payload = job['payload']
    reply = None
    if request is not None and job['kind'] == 'character':
        replies = payload.get('replies')
        if isinstance(replies, dict):
            reply = replies.get(payload.get('actor'))
    if isinstance(reply, dict) and (reply.get('mode')=='forward' or reply.get('delivery_status_rule')):
        response={'content':'{}','execution':'server_delivery_status' if reply.get('delivery_status_rule')
                  else 'server_forward_acknowledgement'}
        request=[]
    elif request == [] and job['kind'] == 'prepare':
        response = {'content': '{}', 'execution': 'server_fixed_materials'}
    elif request is not None:
        try:response=provider(request,job)
        except Exception as exc:
            provider_error = exc
            error=type(exc).__name__
            response={'content':getattr(exc,'response_content',None),'provider':getattr(exc,'provider',{}),'sent':getattr(exc,'sent',{})}
    with connect() as c:
        try:
            lock_purge(c)
            assignment = assignment_scope(c, job['assessment_id'], lock=True)
            row = db.assessment(c,job['assessment_id'])
        except PermissionError:
            return  # The assessment was physically removed while the provider was running.
        when=at or db.now(c)
        work=c.execute('SELECT * FROM assessment_work WHERE id=%s FOR UPDATE',(job['id'],)).fetchone()
        if work is None:
            return
        current_attempt = (work['attempt_token']==job['attempt_token'] and work['state']=='running'
                           and not retirement.retired(row['plan_json'].get('program', {})))
        if current_attempt:
            if active_assignment(assignment):
                runtime.expire(c,row,when)
            else:
                runtime.close_collection(c,row,when,'assignment_revoked')
        situation=dict(c.execute('SELECT * FROM assessment_situations WHERE situation_id=%s',(job['situation_id'],)).fetchone())
        live=(current_attempt and row['status']!='collection_closed' and situation['state'] not in {'closed','cancelled'})
        disposition='discarded'
        if live:
            addressed_review = job['kind']=='review' and substantive_review.enabled(situation['input_json'])
            catalog_review = job['kind']=='review' and as_review.uses_catalog(situation['input_json'])
            if addressed_review and not isinstance(response, dict):
                response = {}
            try:
                with c.transaction():
                    if context_error:
                        raise context_error
                    if error:raise ValueError(error)
                    content = response.get('content') if addressed_review else response['content']
                    if (catalog_review or addressed_review) and not isinstance(content, str):
                        raise json.JSONDecodeError('Expected JSON content', '', 0)
                    if job['kind']=='prepare' and compiled_as.enabled(situation['input_json']):
                        value, normalized = compiled_as.decode_content(content)
                        if normalized:
                            response={**response,'generation_wire_normalization':'single_unmatched_closing_brace'}
                    else:
                        value=decode_json(content)
                    if job['kind']=='dialogue' and not compiled_as.enabled(situation['input_json']):
                        from Api.assessment.reveal_wire import canonicalize
                        value,audit=canonicalize(value,situation['generated_json'],db.history(c,situation['situation_id']))
                        if audit:response={**response,'wire_normalization':audit}
                    previous_review = None
                    if catalog_review and job['payload'].get('review_repair'):
                        prior_output = json.loads(request[-1]['content'].rsplit('\n', 1)[1])['previous_output']
                        try:
                            previous_review = decode_json(prior_output)
                        except ValueError:
                            pass
                    applied_error = apply(c,row,situation,job,value,when,previous_review=previous_review)
                    c.execute("UPDATE assessment_work SET state=%s,finished_at=%s,error_code=%s WHERE id=%s",
                              ('failed' if applied_error else 'completed',when,applied_error,job['id']))
                    if applied_error:
                        error = applied_error
                disposition='applied'
                incidents.work_state(c,job,'failed' if applied_error else 'resolved',code=applied_error,
                                     situation=situation,at=when,
                                     http_status=incidents.provider_http_status(response.get('provider')))
            except Exception as exc:
                retry_priority=3 if error is not None or job['kind'] in {'dialogue','character'} or isinstance(exc,json.JSONDecodeError) else 2
                error=str(exc) if isinstance(exc,ValueError) else type(exc).__name__
                terminal=preflight_error is not None or job['attempt']>=job['payload'].get('max_attempts',MAX_ATTEMPTS)
                next_payload, delayed = job['payload'], False
                feedback = None
                if catalog_review or addressed_review:
                    failure_kind = llm_retry.provider_failure_kind(provider_error) if provider_error else None
                    if failure_kind in {'transport', 'permanent'}:
                        feedback = {'class': failure_kind, 'code': (
                            'AS_REVIEW_PROVIDER_TEMPORARY' if failure_kind == 'transport' else 'AS_REVIEW_PROVIDER_FAILED')}
                    else:
                        failure = json.JSONDecodeError('Incomplete provider response', '', 0) if failure_kind else exc
                        if addressed_review:
                            feedback = substantive_review.feedback(failure, response.get('content'),
                                                                   source=situation['input_json'],
                                                                   candidate=job['payload']['candidate'])
                        else:
                            feedback = as_review.feedback(failure, response.get('content'))
                    if feedback:
                        error = feedback['code']
                        response = {**response, 'review_feedback': feedback}
                    else:
                        error = 'AS_REVIEW_PROCESSING_FAILED'
                    candidate, delayed = llm_retry.next_attempt(job['payload'],feedback,job['attempt_token'],prefix='review')
                    terminal = terminal or candidate is None
                    if not terminal:
                        next_payload = candidate
                elif not terminal:
                    repair = {'technical_error': error}
                    if job['kind']=='prepare' and substantive_review.enabled(situation['input_json']):
                        repair.update(job['payload'].get('repair') or {})
                    if isinstance(exc, addressing.AddressingError):
                        repair['addressing'] = exc.details
                    if isinstance(exc, compiled_dialogue.TransferIssue):
                        repair['transfer'] = exc.details
                        if exc.repair:
                            next_payload = {**next_payload,'transfer_repair':exc.repair}
                    if isinstance(exc, compiled_as.UnfilledMaterial):
                        repair['template'] = exc.details
                    next_payload = {**next_payload, 'repair': repair}
                    if isinstance(exc, (compiled_as.MissingContent, compiled_as.PrematureDisclosure)):
                        repair.update(exc.details)
                        next_payload['content_patch'] = exc.retained
                    elif isinstance(exc, compiled_as.UnfilledMaterial) and not substantive_review.enabled(situation['input_json']):
                        next_payload.pop('content_patch',None)
                if isinstance(exc, compiled_dialogue.TransferIssue):
                    response = {**response,'transfer_feedback':exc.details}
                if isinstance(exc, (compiled_as.MissingContent, compiled_as.PrematureDisclosure)):
                    response = {**response,'generation_feedback':exc.details}
                if isinstance(exc, addressing.AddressingError):
                    error = addressing.CODE
                    response = {**response, 'addressing_feedback': exc.details}
                after = when + timedelta(seconds=2) if delayed and not terminal else None
                c.execute("UPDATE assessment_work SET state=%s,error_code=%s,lease_until=%s,priority=%s,payload=%s::jsonb WHERE id=%s",
                          ('failed' if terminal else 'queued',error,after,retry_priority,db.dump(next_payload),job['id']))
                if terminal:
                    if situation['presented_at'] is None:c.execute("UPDATE assessment_situations SET state='failed' WHERE situation_id=%s",(situation['situation_id'],))
                    if job['action_id']:c.execute("UPDATE assessment_actions SET state='failed' WHERE id=%s",(job['action_id'],))
                if terminal:
                    incidents.work_state(c,job,'failed',code=error,situation=situation,at=when,
                                         http_status=incidents.provider_http_status((response or {}).get('provider')))
                disposition='rejected'
        c.execute('''INSERT INTO assessment_llm_attempts(id,work_id,attempt_token,messages_json,response_json,error_code,disposition)
            VALUES(%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s) ON CONFLICT(work_id,attempt_token) DO NOTHING''',
            (uuid4(),job['id'],job['attempt_token'],db.dump(request or []),db.dump(response),error,disposition))
        problems.reconcile(c)


def _serial_m6_sql():
    return """(w.kind<>'m6_indicator' OR NOT EXISTS (
        SELECT 1 FROM assessment_m6_pairs p JOIN assessment_m6_pairs other
          ON other.situation_id=p.situation_id AND other.id<>p.id
        JOIN assessment_work previous ON previous.id=other.work_id
        WHERE p.work_id=w.id AND (previous.state='running'
          OR (previous.state='queued' AND other.ordinal<p.ordinal))))"""


def claim(c,identity,*,at=None):
    # Захваты фоновых пар одной AS сериализуются также при адресном повторе
    # старой пары, когда следующая уже могла получить место в очереди.
    slot = c.execute("""SELECT s.situation_id FROM assessment_work w
        LEFT JOIN assessment_situations s ON s.situation_id=w.situation_id
        WHERE w.id=%s AND w.kind='m6_indicator'""", (identity,)).fetchone()
    if slot and not c.execute("""SELECT 1 FROM assessment_situations
        WHERE situation_id=%s FOR NO KEY UPDATE SKIP LOCKED""", (slot['situation_id'],)).fetchone():
        return None
    at=at or db.now(c)
    value=c.execute(f"""UPDATE assessment_work w SET state='running',attempt=attempt+1,attempt_token=%s,lease_until=%s
        WHERE id=%s AND state='queued' AND {_eligible_work_sql()}
        AND (NOT ((kind='m6_indicator' AND payload ? 'm6_transport_retried')
                  OR (kind='review' AND payload ? 'review_transport_retried'))
             OR lease_until IS NULL OR lease_until<=%s)
        AND {_serial_m6_sql()}
        RETURNING *""",(uuid4(),at+timedelta(minutes=15),identity,at)).fetchone()
    if value:
        incidents.transition(c,incidents.assessment_scope(c,value['assessment_id']),
                             'queue',value['id'],'resolved',at=at)
    return dict(value) if value else None


class Dispatcher:
    def __init__(self):
        self.stop_event=threading.Event();self.wake=threading.Event();self.thread=None;self.tickets=set();self.lock=threading.Lock()
        self.slots=shared_slots(max(1,settings.deepseek_max_concurrency))
        self.last_watchdog = None
    def sync(self,*,maintenance=True):
        with self.lock:
            with database.get_connection() as c:
                from Api.assessment import m6
                m6.fanout_pending(c)
            with database.get_connection() as c:
                from Api.assessment import total
                total.pending(c)
            with database.get_connection() as c:
                active=c.execute(f"""SELECT assessment_id FROM assessments a WHERE started_at IS NOT NULL
                    AND status<>'collection_closed' AND ({retirement.active_sql('a')})
                    ORDER BY assessment_id""").fetchall() if maintenance else []
                for item in active:
                    identity=item['assessment_id']
                    try:
                        with c.transaction():
                            row=db.assessment(c,identity)
                            runtime.expire(c,row,db.now(c))
                            incidents.transition(c,row,'clock','heartbeat','resolved')
                    except (ValueError, KeyError, OSError) as exc:
                        incidents.transition(c,incidents.assessment_scope(c,identity),
                                             'clock','heartbeat','failed',code=str(exc))
                if maintenance:problems.reconcile(c)
            with database.get_connection() as c:
                clock = monotonic()
                if maintenance and (self.last_watchdog is None or clock-self.last_watchdog>=30):
                    self.refresh_tickets(c)
                    incidents.watchdog(c, m6_available_for=self.slots.analysis_available_for())
                    self.last_watchdog = clock
                c.execute(f"""UPDATE assessment_work w SET state='queued' WHERE state='running'
                    AND lease_until<clock_timestamp() AND kind=ANY(%s) AND {_eligible_work_sql()}""",(list(KINDS),))
                return self.refresh_tickets(c)
    def refresh_tickets(self, c):
        rows=c.execute(f"""SELECT w.id,w.priority FROM assessment_work w
            WHERE w.state='queued' AND w.kind=ANY(%s) AND {_eligible_work_sql()}
            AND (NOT ((w.kind='m6_indicator' AND w.payload ? 'm6_transport_retried')
                      OR (w.kind='review' AND w.payload ? 'review_transport_retried'))
                 OR w.lease_until IS NULL OR w.lease_until<=clock_timestamp())
            AND {_serial_m6_sql()}
            ORDER BY w.priority,w.created_at,w.id""",(list(KINDS),)).fetchall()
        current={str(x['id']) for x in rows}
        for key in self.tickets-current:self.slots.unregister(key)
        for item in rows:self.slots.register(str(item['id']),item['priority'])
        self.tickets=current
        return rows
    def stats(self):
        with database.get_connection() as c:
            rows=c.execute(f"""SELECT state,count(*) AS n FROM assessment_work w
                WHERE {_eligible_work_sql()} GROUP BY state""").fetchall()
        counts={x['state']:x['n'] for x in rows}
        return {key:counts.get(key,0) for key in ('queued','running','failed')}
    def notify(self):
        self.wake.set()
    def provider(self,request,job):
        with database.get_connection() as c:
            if job['kind']=='m6_indicator':
                from Api.assessment.m6 import pair
                source=pair(c,job)['input_json']
            else:
                source=c.execute('SELECT input_json FROM assessment_situations WHERE situation_id=%s',(job['situation_id'],)).fetchone()['input_json']
        contract=source['provider']
        gateway=DeepSeekGateway(base_url=contract['endpoint'].removesuffix('/chat/completions'),model=contract['model'])
        result=gateway.chat_with_trace(request,**source['request_parameters'],transport_attempts_limit=1,
                                        routing_key=str(job['id']))
        sent=result.sent
        if not (sent.get('provider')==contract['provider'] and sent.get('endpoint')==contract['endpoint'] and sent.get('model')==contract['model'] and sent.get('parameters')==source['request_parameters']):
            from Api.llm.contracts import LlmGatewayError
            raise LlmGatewayError('AS_PROVIDER_IDENTITY_MISMATCH',sent=sent,provider=result.provider,response_content=result.content)
        return {'content':result.content,'provider':result.provider,'sent':result.sent}
    def run_job(self,job):
        # M8 делает несколько штатных запросов (генерация/валидация). Каждый
        # самостоятельно входит в общий pool с P3, позволяя P1/P2 между ними.
        report_job=job['kind']=='report'
        if report_job:self.slots.release()
        try:
            if report_job:
                with using_priority(job['priority']):process(database.get_connection,job,self.provider)
            else:
                with reserved_slot(self.slots),using_priority(job['priority']):process(database.get_connection,job,self.provider)
        except Exception:
            logger.exception('Assessment work failed id=%s',job['id'])
        finally:
            try:self.sync()
            except Exception:logger.exception('Assessment queue refresh failed')
            if not report_job:self.slots.release()
            self.wake.set()
    def run(self):
        while not self.stop_event.is_set():
            self.wake.clear()
            try:
                for row in self.sync():
                    key=str(row['id'])
                    # Durable creation order may differ from the shared pool's
                    # FIFO order after another AS unblocks its next M6 pair.
                    # A blocked first row must not hide a later eligible ticket.
                    if not self.slots.take(key):continue
                    try:
                        with database.get_connection() as c:job=claim(c,row['id'])
                    except Exception:
                        self.slots.release()
                        raise
                    if not job:
                        self.slots.release()
                        continue
                    threading.Thread(target=self.run_job,args=(job,),daemon=True,name='assessment-request').start()
                    # Перед следующим слотом перечитать долговечную очередь.
                    if self.slots.has_capacity():
                        self.wake.set()
                    break
            except Exception:logger.exception('Assessment queue dispatch failed')
            self.wake.wait(.5)
    def start(self):
        if self.thread and self.thread.is_alive():return
        self.stop_event.clear();self.thread=threading.Thread(target=self.run,daemon=True,name='assessment-dispatch');self.thread.start()
    def stop(self):
        self.stop_event.set();self.wake.set()
        if self.thread:self.thread.join(5)
        for key in self.tickets:self.slots.unregister(key)
        self.tickets.clear()


dispatcher=Dispatcher()
