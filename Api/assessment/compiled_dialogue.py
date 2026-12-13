"""Interpret proposals using the frozen structure. Only successful server actions create receipts."""
from Api.assessment import runtime, storage as db
from Api.assessment.validation import evidence, require


def _audience(rule, payload):
    return list(dict.fromkeys(['participant', *payload['recipients']])) if rule.get('addressed') else ['participant']


def _history_ids(history, actor, mode, action):
    return {event['payload']['id'] for event in history if event['kind'] == 'event'
            and event['payload'].get('operation_id') == str(action)
            and event['author'] == actor and event['payload'].get('mode') == mode}


def context(source, situation, history, payload):
    rule_texts = {event['ID']: event for event in source['spec']['body']['events']}
    latest = next((event for event in reversed(history) if event['kind'] == 'turn'
                   and event['author'] == 'participant'), None)
    visible = [event for event in history if
               (event['kind']=='material' and 'participant' in event['recipients'])
               or (event['kind']=='turn' and
                   ('participant' in event['recipients'] or event['author']=='participant'))]
    sent = {event['payload']['material_id'] for event in visible if event['kind']=='material'}
    available = {}
    for key, rule in source['as_structure']['events'].items():
        if rule['mode']=='close' or (rule['mode']=='delivery' and set(rule['materials']) <= sent):
            continue
        if not set(rule['actors']).intersection({*payload['recipients'], 'participant', 'FACILITATOR'}):
            continue
        available[key] = {'rule': rule_texts[key], 'mode': rule['mode'], 'condition': rule.get('condition'),
                          'after_any': rule.get('after_any', [])}
    return {'allowed_actions': available, 'phase': payload['phase'], 'current_turn': latest,
            'history': visible, 'actual_addressees': payload['recipients'],
            'applied_rule_ids': [event['payload']['id'] for event in history if event['kind']=='event'],
            'alternative': situation['generated_json']['body']['completion']['alternative']}


def _transfer(c, situation, facts, actor, recipients, rule, key, at):
    if not recipients:
        return False
    known = runtime.visible_items(c, situation, actor)
    fragments = [(item, ref['quote']) for item in rule['materials'] for fact, ref in facts
                 if fact['kind']=='turn' and fact['author']==actor and set(recipients)<=set(fact['recipients'])
                 and item in known and ref['quote'] in (fact['text'] or '') and ref['quote'] in known[item]]
    sent = set()
    for item, text in fragments:
        entry = (item, text)
        if entry in sent:
            continue
        sent.add(entry)
        if text == situation['generated_json']['items'][item]:
            runtime.deliver(c, situation, [item], recipients, at, actor=actor, event_id=key)
        else:
            runtime.deliver_fragment(c, situation, item, text, recipients, at, actor=actor,
                                     event_id=key, basis=[ref for _, ref in facts])
    return bool(fragments)


def apply(c, row, situation, job, value, at, finish):
    payload = job['payload']
    rules = situation['input_json']['as_structure']['events']
    history = db.history(c, situation['situation_id'])
    require(isinstance(value, dict) and set(value)=={'intent','actions'} and
            value['intent'] in {'continue','clarify','submit','alternative'} and isinstance(value['actions'], list),
            'AS_COMPILED_PROPOSAL_INVALID')
    for action in value['actions']:
        require(isinstance(action, dict) and set(action)=={'rule_id','basis'} and
                isinstance(action['rule_id'], str) and action['rule_id'] in rules,
                'AS_COMPILED_ACTION_UNKNOWN')
    own = next(event for event in reversed(history) if event['kind']=='turn' and event['author']=='participant')
    responded = set(payload.get('responded', []))
    applied = [event['payload']['id'] for event in history if event['kind']=='event']
    replies = {}
    proposal_context = context(situation['input_json'], situation, history, payload)
    available = proposal_context['allowed_actions']
    visible_history = proposal_context['history']
    modern = situation['input_json']['prompts']['ref']['version']=='2.4.0'
    executed = set()
    for action in value['actions']:
        key = action['rule_id']
        if key not in available or key in executed:
            continue
        executed.add(key)
        rule = rules[key]
        mode = rule['mode']
        refs = action['basis']
        evidence_history = visible_history if modern else history
        facts = evidence(evidence_history, refs)
        if not any(fact['id']==own['id'] for fact in facts):
            continue
        recipients = _audience(rule, payload)
        required = rule.get('requires_material')
        if required and required not in runtime.visible_items(c, situation, 'participant'):
            continue
        if rule.get('after_any') and not set(rule['after_any']).intersection(applied):
            continue
        actors = [actor for actor in rule['actors'] if actor in {*payload['recipients'], 'participant', 'FACILITATOR'}]
        if mode=='delivery':
            if value['intent']!='continue' or key in applied or not actors:
                continue
            actor = actors[0]
            if rule.get('source_arrival'):
                runtime.deliver(c, situation, rule['materials'], [actor], at, event_id=key)
            runtime.deliver(c, situation, rule['materials'], recipients, at, actor=actor, event_id=key)
            applied.append(key)
            db.event(c,situation['situation_id'],'event',at,author=actor,recipients=recipients,
                     payload={'id':key,'mode':mode,'operation_id':str(job['action_id']),'basis':refs})
        elif mode=='transfer':
            for actor in actors:
                if key not in _history_ids(history, actor, mode, job['action_id']) and _transfer(
                    c,situation,list(zip(facts,refs)),actor,
                    [recipient for recipient in recipients if recipient!=actor],rule,key,at
                ):
                    applied.append(key)
                    db.event(c,situation['situation_id'],'event',at,author=actor,
                             recipients=[recipient for recipient in recipients if recipient!=actor],
                             payload={'id':key,'mode':mode,'operation_id':str(job['action_id']),'basis':refs})
        elif payload['phase']=='after_participant':
            for actor in actors:
                if actor!='participant' and actor not in responded:
                    replies.setdefault(actor, {'rule': key, 'audience': recipients, 'mode': mode})
    if replies and value['intent']=='continue':
        first, *remaining = replies
        db.enqueue(c,row,kind='character',key=f"character:{job['action_id']}:{first}",
                   situation_id=situation['situation_id'],action_id=job['action_id'],payload={
                       'actor':first,'recipients':replies[first]['audience'],'remaining':remaining,
                       'trigger_sequence':own['sequence_no'],'responded':[],'replies':replies,
                       'original_recipients':payload['recipients']})
    else:
        alternative = situation['generated_json']['body']['completion']['alternative']
        if value['intent']=='submit' and any(own['id']==ref.get('history_id') for action in value['actions'] for ref in action['basis']):
            runtime.close_case(c,row,situation,at,'clear_submission');runtime.advance(c,row,situation,at)
        elif (value['intent']=='alternative' and alternative and responded
              and set(payload['recipients']).difference({'participant'})<=responded
              and all(any(event['kind']=='turn' and event['author']==actor
                          and event['payload'].get('action_id')==str(job['action_id'])
                          for event in history) for actor in responded)):
            runtime.close_case(c,row,situation,at,'passport_alternative');runtime.advance(c,row,situation,at)
        elif value['intent']=='clarify':
            db.event(c,situation['situation_id'],'turn',at,author='system',recipients=['participant'],
                     text=situation['generated_json']['body']['completion']['intent_clarification'],
                     payload={'intent_clarification':True})
        finish(c,row,situation,job,at)
    if situation['state']=='active':
        state={'events':applied}
        c.execute('UPDATE assessment_situations SET runtime_json=%s::jsonb WHERE situation_id=%s',
                  (db.dump(state),situation['situation_id']))
        situation['runtime_json']=state


def character_context(c, situation, payload):
    actor = payload['actor']
    audience = payload['recipients']
    own = runtime.visible_items(c,situation,actor)
    shared = [runtime.visible_items(c,situation,recipient) for recipient in audience]
    items = {key:text for key,text in own.items() if all(view.get(key)==text for view in shared)}
    history = [event for event in runtime.visible_history(c,situation,actor) if event['kind']=='turn'
               and set(audience)<={*event['recipients'],event['author']}]
    return history,items


def complete_confirmed_deliveries(c, situation, job, at):
    if situation['state']!='active':
        return
    rules = situation['input_json']['as_structure']['events']
    automatic = {key:rule for key,rule in rules.items() if rule.get('automatic_after')}
    if not automatic:
        return
    history = db.history(c,situation['situation_id'])
    operation = str(job['action_id'])
    applied = {event['payload']['id'] for event in history if event['kind']=='event'}
    replies = [event for event in history if event['kind']=='event' and event['payload'].get('mode')=='reply'
               and event['payload'].get('operation_id')==operation]
    addressed = set(job['payload'].get('original_recipients', [])) - {'participant'}
    if not addressed or not addressed <= {event['author'] for event in replies}:
        return
    confirmed = {event['payload']['id'] for event in replies}
    trigger = next((event for event in history if event['sequence_no']==job['payload']['trigger_sequence']
                    and event['kind']=='turn' and event['author']=='participant'),None)
    if trigger is None:
        return
    for key,rule in automatic.items():
        if key in applied or not confirmed.intersection(rule['automatic_after']):
            continue
        require(rule['mode']=='delivery' and len(rule['actors'])==1 and not rule.get('addressed')
                and set(rule['automatic_after'])<=set(rule['after_any']),
                'AS_COMPILED_AUTOMATIC_DELIVERY_INVALID')
        actor, = rule['actors']
        if rule.get('source_arrival'):
            runtime.deliver(c,situation,rule['materials'],[actor],at,event_id=key)
        runtime.deliver(c,situation,rule['materials'],['participant'],at,actor=actor,event_id=key)
        db.event(c,situation['situation_id'],'event',at,author=actor,recipients=['participant'],
                 payload={'id':key,'mode':'delivery','operation_id':operation,
                          'confirmed_rule_ids':sorted(confirmed.intersection(rule['automatic_after'])),
                          'trigger_turn_id':trigger['id']})


def save_character(c,row,situation,job,value,at):
    payload = job['payload']
    actor = payload['actor']
    reply = payload['replies'][actor]
    if reply['mode']=='forward':
        value = {'text': situation['input_json']['prompts']['texts']['requests.json']['forward'], 'refs': []}
    require(isinstance(value,dict) and set(value)=={'text','refs'} and isinstance(value['text'],str)
            and bool(value['text'].strip()) and isinstance(value['refs'],list), 'AS_CHARACTER_RESPONSE_INVALID')
    history, items = character_context(c,situation,payload)
    visible_turns = {event['id'] for event in history}
    refs = value['refs']
    require(all(isinstance(ref,str) and (ref in items or ref in visible_turns) for ref in refs),
            'AS_CHARACTER_HIDDEN_SOURCE')
    material_refs = [ref for ref in refs if ref in items]
    turn_refs = [ref for ref in refs if ref in visible_turns]
    db.event(c,situation['situation_id'],'turn',at,author=actor,recipients=payload['recipients'],text=value['text'],
             payload={'refs':material_refs,'turn_refs':turn_refs,'action_id':str(job['action_id'])})
    db.event(c,situation['situation_id'],'event',at,author=actor,recipients=payload['recipients'],
             payload={'id':reply['rule'],'mode':reply['mode'],'operation_id':str(job['action_id'])})
    responded=[*payload['responded'],actor]
    if payload['remaining']:
        next_actor,*remaining = payload['remaining']
        db.enqueue(c,row,kind='character',key=f"character:{job['action_id']}:{next_actor}",
                   situation_id=situation['situation_id'],action_id=job['action_id'],
                   payload={**payload,'actor':next_actor,'recipients':payload['replies'][next_actor]['audience'],
                            'remaining':remaining,'responded':responded})
    else:
        complete_confirmed_deliveries(c,situation,job,at)
        db.enqueue(c,row,kind='dialogue',key=f"after-responses:{job['id']}",
                   situation_id=situation['situation_id'],action_id=job['action_id'],
                   payload={'phase':'after_responses','trigger_sequence':payload['trigger_sequence'],
                            'recipients':payload['original_recipients'],'responded':responded})
