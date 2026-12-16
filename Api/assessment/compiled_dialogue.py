"""Interpret proposals using the frozen structure. Only successful server actions create receipts."""
from difflib import SequenceMatcher
import re
from Api.assessment.text_span import extract

from Api.assessment import addressing, m6_observation, runtime, storage as db
from Api.assessment.validation import evidence, require


_LIMITED_DELIVERY = re.compile(
    r'\b(?:только|лишь|исключительно)\s+(?:(?:одн\w*|сам\w*)\s+)?'
    r'(?:числ\w*|цифр\w*|показател\w*|значени\w*|процент\w*|основани\w*|'
    r'(?:закрыт\w*\s+)?ссылк\w*)\b', re.IGNORECASE,
)
_TEXT_CHANNEL_REFUSED = re.compile(
    r'\bне\s+(?:(?:нужно|надо)\s+)?(?:присыла\w*|прислать|отправ\w*|передава\w*|'
    r'передать|пиши\w*|писать)\b', re.IGNORECASE,
)
_TEXT_CHANNEL = re.compile(r'\b(?:сюда|текст\w*|(?:в|через)\s+чат\w*)\b', re.IGNORECASE)
_DOCUMENT_OBJECT = re.compile(r'\b(?:сводк\w*|документ\w*|файл\w*|текст\w*|'
                              r'вс[еёю]\s+(?:содержим\w*|материал\w*|данн\w*))\b', re.IGNORECASE)
_DOCUMENT_REQUEST = re.compile(r'\b(?:пришл\w*|присл\w*|отправ\w*|переда\w*|перешл\w*|'
                               r'пересыл\w*|вылож\w*|встав\w*|перенес\w*|внес\w*|покаж\w*|показать|'
                               r'скин\w*|копиру\w*|скопир\w*|подел\w*|да[йв]\w*|нуж\w*)\b', re.IGNORECASE)
_FULL_SCOPE = re.compile(r'\b(?:целиком|полностью)\b', re.IGNORECASE)
_QUANTITY = re.compile(r'\d+(?:[.,]\d+)?\s*%?')
_QUANTITY_INTRODUCTIONS = {'вот', 'делюсь', 'лишь', 'передаю', 'получилось', 'сейчас',
                           'сообщаю', 'составляет', 'теперь', 'только'}


class TransferIssue(ValueError):
    def __init__(self, rule, index, paraphrase, *, referenced=False):
        super().__init__('AS_COMPILED_TRANSFER_UNGROUNDED')
        self.repair = None
        self.details = {'rule_id':rule,'index':index,
                        'expected':('Select an offered fragment ID or exact source offsets for text present in the current turn.'
                                    if referenced else 'Copy an exact excerpt common to the source and current turn.')}
        if paraphrase:
            self.details['expected'] += (' For a paraphrase use kind=paraphrase, with separate exact'
                                         ' source_quote and turn_quote for the same meaning.')


def structured_transfers(source):
    return source.get('prompts', {}).get('ref', {}).get('version') in {'2.5.0','2.6.0','2.7.0','2.7.1'}


def referenced_transfers(source):
    return source.get('prompts', {}).get('ref', {}).get('version') in {'2.6.0','2.7.0','2.7.1'}


def submission_needs_dialogue(c, situation, recipients):
    source = situation['input_json']
    if not structured_transfers(source) or not set(recipients) - {'participant'}:
        return False
    known = runtime.visible_items(c, situation, 'participant')
    return any(rule['mode'] == 'transfer' and 'participant' in rule['actors']
               and set(rule['materials']).intersection(known)
               for rule in source['as_structure']['events'].values())


def _audience(rule, payload):
    return list(dict.fromkeys(['participant', *payload['recipients']])) if rule.get('addressed') else ['participant']


def valid_character_route(source, payload, recipients):
    remaining = payload.get('remaining')
    responded = payload.get('responded')
    replies = payload.get('replies')
    if not isinstance(remaining, list) or not isinstance(responded, list) or not isinstance(replies, dict):
        return False
    actors = [payload.get('actor'), *remaining]
    if (not all(isinstance(actor, str) for actor in [*actors, *responded])
            or len(actors) != len(set(actors)) or set(actors).intersection(responded)
            or payload.get('original_recipients') != recipients):
        return False
    rules = source['as_structure']['events']
    for actor in actors:
        reply = replies.get(actor)
        if not isinstance(reply, dict) or not isinstance(reply.get('rule'), str):
            return False
        rule = rules.get(reply['rule'])
        if (not rule or rule['mode'] not in {'reply', 'forward', 'transfer_reply'}
                or actor == 'participant' or actor not in addressing.event_actors(source, rule, recipients)
                or reply.get('mode') != rule['mode']
                or reply.get('audience') != _audience(rule, {'recipients': recipients})):
            return False
        receipt_rule = rule.get('delivery_status_rule') if structured_transfers(source) else None
        if reply.get('delivery_status_rule') != receipt_rule:
            return False
    return payload.get('recipients') == replies[actors[0]]['audience']


def _history_ids(history, actor, mode, action):
    return {event['payload']['id'] for event in history if event['kind'] == 'event'
            and event['payload'].get('operation_id') == str(action)
            and event['author'] == actor and event['payload'].get('mode') == mode}


def _material_sources(history, actor, before):
    sources = {}
    for entry in history:
        if entry['kind']=='material' and actor in entry['recipients'] and entry['sequence_no'] < before:
            payload = entry['payload']
            sources.setdefault(payload['material_id'], []).append(payload)
    return sources


def _source_catalog(known, materials, turn, *, suggest_fragments=True):
    catalog = {}
    for material in materials:
        entries = known.get(material, [])
        texts = dict.fromkeys(entry['text'] for entry in entries)
        for index, text in enumerate(texts):
            source_id = f'{material}:{index}'
            fragments = []
            matches = SequenceMatcher(None,text,turn,autojunk=False).get_matching_blocks() if suggest_fragments else []
            for match in matches:
                a,b,n = match
                trim_left = ((a and text[a-1].isalnum()) or (b and turn[b-1].isalnum()))
                trim_right = ((a+n<len(text) and text[a+n].isalnum()) or (b+n<len(turn) and turn[b+n].isalnum()))
                left,right = 0,n
                if trim_left:
                    while left<right and text[a+left].isalnum():
                        left += 1
                if trim_right:
                    while left<right and text[a+right-1].isalnum():
                        right -= 1
                excerpt = text[a+left:a+right]
                quote = excerpt.strip()
                # Suggestions are for readability. Arbitrary offsets remain available.
                if len(quote) < 12:
                    continue
                start = a + left + len(excerpt) - len(excerpt.lstrip())
                fragments.append({'id':f'{source_id}@{start}:{start+len(quote)}',
                                  'start':start,'end':start+len(quote),'text':quote})
            catalog[source_id] = {'material_id':material,'text':text,'fragments':fragments,
                                  'complete':any(e['text']==text and e.get('complete',True) for e in entries)}
    return catalog


def _resolve_transfer_refs(action, rule, catalog, turn):
    resolved = []
    transfers = action.get('transfers')
    def failure(index):
        return TransferIssue(action['rule_id'],index,rule.get('allows_paraphrase',False),referenced=True)

    if not isinstance(transfers,list) or not transfers:
        raise failure(0)
    for index, entry in enumerate(transfers):
        if not isinstance(entry, dict):
            raise failure(index)
        kind = entry.get('kind')
        fields = set(entry)
        source_id = entry.get('source_id')
        fragment = None
        if kind=='fragment' and fields=={'kind','fragment_id'} and isinstance(entry['fragment_id'],str):
            source_id = entry['fragment_id'].partition('@')[0]
            options = catalog.get(source_id,{}).get('fragments',[])
            fragment = next((f for f in options if f['id']==entry['fragment_id']),None)
        source = catalog.get(source_id) if isinstance(source_id,str) else None
        if source is None and kind=='paraphrase' and isinstance(source_id,str):
            matching = [entry for entry in catalog.values() if entry['material_id']==source_id]
            if len(matching)==1:
                source = matching[0]
        if source is None:
            raise failure(index)
        source_text = source['text']
        if kind=='fragment' and fields=={'kind','source_id','start','end'}:
            start,end = entry['start'],entry['end']
            if type(start) is int and type(end) is int and 0<=start<end<=len(source_text):
                fragment = {'text':extract(source_text,start,end)}
        if kind=='fragment' and fragment is not None:
            quote = anchor = fragment['text']
        elif kind=='document' and fields=={'kind','source_id'} and source['complete']:
            quote = anchor = source_text
        elif kind=='paraphrase' and rule.get('allows_paraphrase') and fields=={'kind','source_id','source_quote','turn_quote'}:
            quote,anchor = entry['turn_quote'],entry['source_quote']
        else:
            raise failure(index)
        if not (isinstance(quote,str) and quote.strip() and quote in turn
                and isinstance(anchor,str) and anchor.strip() and anchor in source_text):
            raise failure(index)
        resolved.append({'material_id':source['material_id'],'kind':kind,'turn_quote':quote,'source_quote':anchor})
    return {**action,'transfers':resolved}


def _scoped_delivery(rule):
    return rule['mode'] == 'delivery' and rule.get('addressed') and rule.get('condition')


def _dialogue_fields(rule):
    if rule['mode'] == 'transfer_reply':
        return {'receipt': ('kind: received или arranged. Для received укажи source '
                            'с history_id и дословной quote исходного материала или реплики. '
                            'Источник должен предшествовать текущему ходу и быть известен участнику. '
                            'В basis приведи фактически сообщённый текст, в anchor — общий дословный '
                            'фрагмент факта из source.quote и текущего сообщения, в том же значении. Для arranged '
                            'укажи такое же основание конкретной адресной передачи. '
                            'Простая просьба или обещание без фактов не подтверждают получение.')}
    if _scoped_delivery(rule):
        return {'delivery_scope': ('document только при паспортном условии полной выдачи. '
                                   'Для числа, объяснения или закрытого канала выбери правило ответа.')}
    return {}


def _literal_anchor(anchor, original_quote, reported_quote, original_text, turn):
    literal = rf'(?<!\w){re.escape(anchor)}(?!\w)'
    if not all(re.search(literal, quote, re.IGNORECASE) for quote in (original_quote, reported_quote)):
        return False
    words = re.compile(r'[^\W\d_]{3,}')
    source_words = set(words.findall(original_text.casefold()))
    if _QUANTITY.fullmatch(anchor):
        qualifiers = re.findall(r'\b([^\W\d_]{3,})\s*[:=–—-]?\s*' + literal, turn.casefold())
        if set(qualifiers) - source_words - _QUANTITY_INTRODUCTIONS:
            return False
    meaning = re.search(literal + r'\s*(?:[—–:-]\s*)?это\s+([^.!?;\n]+)', turn, re.IGNORECASE)
    return meaning is None or bool(set(words.findall(meaning[1].casefold())) & source_words)


def _document_requested(action, turn, materials):
    if action.get('delivery_scope') != 'document' or _LIMITED_DELIVERY.search(turn):
        return False
    if any(_TEXT_CHANNEL.search(clause) and _TEXT_CHANNEL_REFUSED.search(clause)
           for clause in re.split(r'[.!?;,\n]', turn)):
        return False
    requested_object = _DOCUMENT_OBJECT.search(turn) or set(materials) & set(re.findall(r'\b\w+\b', turn))
    return bool(_FULL_SCOPE.search(turn) or (requested_object and _DOCUMENT_REQUEST.search(turn)))


def _record_receipt(c, situation, job, action, history, own, actors, at):
    receipt = action.get('receipt')
    if not isinstance(receipt, dict):
        return []
    source = receipt.get('source')
    anchor = receipt.get('anchor')
    if (set(receipt) != {'kind', 'source', 'anchor'} or receipt['kind'] not in ('received', 'arranged')
            or not isinstance(anchor, str) or (len(anchor.strip()) < 2 and not anchor.strip().isdigit())
            or not isinstance(source, dict) or set(source) != {'history_id', 'quote'}
            or not all(isinstance(value, str) and value.strip() for value in source.values())):
        return []
    original = next((entry for entry in history if entry['id'] == source['history_id']), None)
    if (original is None or original['sequence_no'] >= own['sequence_no']
            or original['kind'] not in {'material', 'turn'}
            or ('participant' not in original['recipients'] and original['author'] != 'participant')):
        return []
    source_text = original['payload']['text'] if original['kind'] == 'material' else original['text']
    if source['quote'] not in source_text:
        return []
    anchor = anchor.strip()
    trigger = next((ref for ref in action['basis'] if ref['history_id'] == own['id']
                    and _literal_anchor(anchor, source['quote'], ref['quote'], source_text, own['text'])), None)
    if trigger is None:
        return []
    if receipt['kind'] == 'arranged':
        confirmed = set()
        for entry in history:
            if entry['sequence_no'] >= own['sequence_no']:
                break
            data = entry['payload']
            if ((entry['kind'] == 'material' and original['kind'] == 'material'
                 and data['material_id'] == original['payload']['material_id'] and source['quote'] in data['text'])
                    or (entry['kind'] == 'information_transfer' and data['source'] == source)):
                confirmed.update(entry['recipients'])
        return [actor for actor in actors if actor in confirmed]
    prior = {holder for entry in history if entry['kind'] == 'information_transfer'
             and entry['payload']['source']['history_id'] == original['id']
             and entry['text'].casefold().strip() == trigger['quote'].casefold().strip()
             for holder in entry['recipients']}
    recipients = [actor for actor in actors if actor in own['recipients'] and actor not in prior]
    if recipients:
        db.event(c, situation['situation_id'], 'information_transfer', at, author='participant',
                 recipients=recipients, text=trigger['quote'], payload={'source': source, 'anchor': anchor,
                 'trigger_turn_id': own['id'], 'rule_id': action['rule_id'],
                 'operation_id': str(job['action_id'])})
    return recipients


def received_information(c, situation, job):
    return next((entry for entry in db.history(c, situation['situation_id'])
                 if entry['kind'] == 'information_transfer'
                 and entry['payload']['operation_id'] == str(job['action_id'])
                 and entry['payload']['rule_id'] == job['payload']['replies'][job['payload']['actor']]['rule']
                 and job['payload']['actor'] in entry['recipients']), None)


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
    modern = structured_transfers(source)
    submission = payload['phase'] == 'after_submission'
    sources = _material_sources(history, 'participant', latest['sequence_no']) if modern and latest else {}
    full_deliveries = {(entry['payload']['material_id'], recipient)
                       for entry in history if entry['kind'] == 'material' and entry['payload'].get('complete', True)
                       for recipient in entry['recipients']}
    for key, rule in source['as_structure']['events'].items():
        if submission and rule['mode'] != 'transfer':
            continue
        scoped_delivery = modern and _scoped_delivery(rule)
        already_delivered = (all((material, actor) in full_deliveries for material in rule['materials']
                                 for actor in _audience(rule, payload)) if scoped_delivery
                             else set(rule['materials']) <= sent)
        if rule['mode']=='close' or (rule['mode']=='delivery' and already_delivered):
            continue
        if not addressing.event_actors(source, rule, payload['recipients']):
            continue
        available[key] = {'rule': rule_texts[key], 'mode': rule['mode'], 'condition': rule.get('condition'),
                          'after_any': rule.get('after_any', [])}
        fields = _dialogue_fields(rule) if modern else {}
        if m6_observation.observes_reply(source, key):
            fields['trial'] = ('{turn_id, quote} только для фактически выполненной проверки из текущей '
                               'принятой реплики, с дословной цитатой действия. Для плана, обещания, '
                               'прогноза или обычного обсуждения это поле опусти.')
        if fields:
            available[key]['action_fields'] = fields
        if modern and rule['mode']=='transfer':
            if referenced_transfers(source):
                allowed = (_source_catalog(sources,rule['materials'],latest['text'],
                                           suggest_fragments=not rule.get('allows_paraphrase')) if latest else {})
            else:
                allowed = {item: list(dict.fromkeys(entry['text'] for entry in sources[item]))
                           for item in rule['materials'] if item in sources}
            if not allowed:
                available.pop(key)
                continue
            available[key]['transfer_sources'] = allowed
            available[key]['allows_paraphrase'] = rule.get('allows_paraphrase', False)
    repair = payload.get('transfer_repair') if referenced_transfers(source) else None
    if repair:
        return {'allowed_actions': {key:available[key] for key in repair['rule_ids'] if key in available},
                'phase':payload['phase'],'current_turn':latest,'actual_addressees':payload['recipients'],
                'repair_transfer_rules':repair['rule_ids'],'retained_intent':repair['intent']}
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


def _record_participant_transfer(c, situation, history, own, action, recipients, rule, job, at):
    transfers = action.get('transfers', [])
    require(isinstance(transfers, list), 'AS_COMPILED_TRANSFER_INVALID')
    if not recipients or not transfers:
        return False
    known = _material_sources(history, 'participant', own['sequence_no'])
    received = set()
    for index, entry in enumerate(transfers):
        require(isinstance(entry, dict) and {'material_id','kind','turn_quote'}<=set(entry)
                and set(entry)<={'material_id','kind','source_quote','turn_quote'}
                and all(isinstance(value,str) and value.strip() for value in entry.values()),
                'AS_COMPILED_TRANSFER_INVALID')
        material, kind = entry['material_id'], entry['kind']
        turn_quote = entry['turn_quote']
        source_quote = entry.get('source_quote','') if kind=='paraphrase' else turn_quote
        if not (source_quote and material in rule['materials']
                and any(source_quote in entry['text'] for entry in known.get(material,[]))
                and turn_quote in own['text']):
            raise TransferIssue(action['rule_id'],index,rule.get('allows_paraphrase',False))
        full = situation['generated_json']['items'][material]
        knows_full = any(entry.get('complete',True) and entry['text']==full for entry in known[material])
        require((kind=='document' and knows_full and turn_quote==source_quote==full)
                or (kind=='fragment' and source_quote==turn_quote)
                or (kind=='paraphrase' and rule.get('allows_paraphrase')),
                'AS_COMPILED_TRANSFER_INVALID')
        targets = [actor for actor in recipients if not any(
                   turn_quote in fact['payload']['text'] or (fact['payload'].get('complete', True) and kind=='document')
                   for fact in runtime.visible_history(c,situation,actor)
                   if fact['kind']=='material' and actor in fact['recipients']
                   and fact['payload']['material_id']==material)]
        if not targets:
            continue
        if kind=='document':
            runtime.deliver(c,situation,[material],targets,at,actor='participant',event_id=action['rule_id'])
        else:
            runtime.deliver_fragment(c,situation,material,turn_quote,targets,at,actor='participant',
                                     event_id=action['rule_id'],
                                     basis=[{'history_id':own['id'],'quote':turn_quote}])
        received.update(targets)
    if not received:
        return False
    db.event(c,situation['situation_id'],'event',at,author='participant',recipients=sorted(received),
             payload={'id':action['rule_id'],'mode':'transfer','operation_id':str(job['action_id']),
                      'trigger_turn_id':own['id']})
    return True


def apply(c, row, situation, job, value, at, finish):
    payload = job['payload']
    rules = situation['input_json']['as_structure']['events']
    history = db.history(c, situation['situation_id'])
    require(isinstance(value, dict) and set(value)=={'intent','actions'} and
            value['intent'] in {'continue','clarify','submit','alternative'} and isinstance(value['actions'], list),
            'AS_COMPILED_PROPOSAL_INVALID')
    transfers_enabled = structured_transfers(situation['input_json'])
    use_refs = referenced_transfers(situation['input_json'])
    repair = payload.get('transfer_repair') if use_refs else None
    if repair:
        repair_ids = [a.get('rule_id') for a in value['actions'] if isinstance(a,dict)]
        require(len(repair_ids)==len(value['actions']) and all(isinstance(k,str) for k in repair_ids)
                and sorted(repair_ids)==sorted(repair['rule_ids']) and value['intent']==repair['intent'],
                'AS_COMPILED_TRANSFER_REPAIR_SCOPE_CHANGED')
        retained = iter(repair['retained'])
        replacements = {a['rule_id']:a for a in value['actions']}
        value = {**value,'actions':[replacements[k] if k in replacements else next(retained)
                                   for k in repair['order']]}
    submission = payload['phase']=='after_submission'
    for action in value['actions']:
        require(isinstance(action,dict) and isinstance(action.get('rule_id'),str)
                and action['rule_id'] in rules, 'AS_COMPILED_ACTION_UNKNOWN')
        transfer = transfers_enabled and rules[action['rule_id']]['mode']=='transfer'
        base_fields = {'rule_id', 'basis'}
        extensions = set(_dialogue_fields(rules[action['rule_id']])) if transfers_enabled else set()
        if m6_observation.observes_reply(situation['input_json'], action['rule_id']):
            extensions.add('trial')
        require(set(action) in ({'rule_id','transfers'}, {'rule_id','basis','transfers'}) if transfer
                else base_fields <= action.keys() <= base_fields | extensions,
                'AS_COMPILED_ACTION_UNKNOWN')
    own = next(event for event in reversed(history) if event['kind']=='turn' and event['author']=='participant')
    responded = set(payload.get('responded', []))
    applied = [event['payload']['id'] for event in history if event['kind']=='event']
    replies = {}
    original_payload = {key:v for key,v in payload.items() if key!='transfer_repair'}
    proposal_context = context(situation['input_json'], situation, history, original_payload)
    available = proposal_context['allowed_actions']
    visible_history = proposal_context['history']
    modern = situation['input_json']['prompts']['ref']['version'] in {'2.4.0','2.5.0','2.6.0','2.7.0','2.7.1'}
    if use_refs:
        pending, prepared, issues = [], {}, []
        merged = {}
        for action in value['actions']:
            key = action['rule_id']
            if key not in merged:
                merged[key] = action
                continue
            field = 'transfers' if rules[key]['mode']=='transfer' else 'basis'
            existing, incoming = merged[key][field], action[field]
            require(isinstance(existing,list) and isinstance(incoming,list),'AS_COMPILED_PROPOSAL_INVALID')
            merged[key] = {**merged[key],field:[*existing,*(item for item in incoming if item not in existing)]}
        order = list(merged)
        value = {**value,'actions':list(merged.values())}
        for action in value['actions']:
            key = action['rule_id']
            if key not in available or rules[key]['mode']!='transfer':
                continue
            try:
                prepared[key] = _resolve_transfer_refs(action,rules[key],available[key]['transfer_sources'],own['text'])
            except TransferIssue as error:
                pending.append(key)
                issues.append(error)
        if issues:
            issue = issues[0]
            issue.repair = {'intent':value['intent'],'rule_ids':pending,'order':order,
                            'retained':[a for a in value['actions'] if a['rule_id'] not in pending]}
            raise issue
        value = {**value,'actions':[prepared.get(action['rule_id'],action) for action in value['actions']]}
    executed = set()
    for action in value['actions']:
        key = action['rule_id']
        if key not in available or key in executed:
            continue
        executed.add(key)
        rule = rules[key]
        mode = rule['mode']
        if (transfers_enabled and payload['phase']=='after_responses' and value['intent']=='continue'
                and mode not in {'delivery','transfer'}):
            continue
        refs = action.get('basis', [])
        facts = []
        if not (transfers_enabled and mode=='transfer'):
            facts = evidence(visible_history if modern else history, refs)
            if not any(fact['id']==own['id'] for fact in facts):
                continue
        recipients = _audience(rule, payload)
        required = rule.get('requires_material')
        if required and required not in runtime.visible_items(c, situation, 'participant'):
            continue
        if rule.get('after_any') and not set(rule['after_any']).intersection(applied):
            continue
        actors = addressing.event_actors(situation['input_json'], rule, payload['recipients'])
        if mode=='delivery':
            scoped_delivery = transfers_enabled and _scoped_delivery(rule)
            if value['intent']!='continue' or (key in applied and not scoped_delivery) or not actors:
                continue
            if scoped_delivery and not _document_requested(action, own['text'], rule['materials']):
                continue
            actor = actors[0]
            if rule.get('source_arrival'):
                runtime.deliver(c, situation, rule['materials'], [actor], at, event_id=key)
            runtime.deliver(c, situation, rule['materials'], recipients, at, actor=actor, event_id=key)
            if key not in applied:
                applied.append(key)
            db.event(c,situation['situation_id'],'event',at,author=actor,recipients=recipients,
                     payload={'id':key,'mode':mode,'operation_id':str(job['action_id']),'basis':refs})
        elif mode=='transfer' and transfers_enabled:
            addressed = [actor for actor in dict.fromkeys(own['recipients']) if actor!='participant']
            if 'participant' in actors and _record_participant_transfer(
                c,situation,history,own,action,addressed,rule,job,at
            ):
                applied.append(key)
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
            eligible = [actor for actor in actors if actor != 'participant' and actor not in responded
                        and actor not in replies]
            if mode == 'transfer_reply' and transfers_enabled:
                eligible = _record_receipt(c, situation, job, action, history, own, eligible, at)
            for actor in eligible:
                reply = {'rule': key, 'audience': recipients, 'mode': mode}
                if transfers_enabled and rule.get('delivery_status_rule'):
                    reply['delivery_status_rule'] = rule['delivery_status_rule']
                if m6_observation.observes_reply(situation['input_json'], key):
                    trial = m6_observation.trial_fact(action.get('trial'), own)
                    if trial:
                        reply['trial'] = trial
                replies[actor] = reply
    if submission:
        situation['runtime_json'] = {'events': applied}
        runtime.close_case(c,row,situation,at,'explicit_submission')
        runtime.advance(c,row,situation,at)
        finish(c,row,situation,job,at)
        return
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
    requests = situation['input_json']['prompts']['texts']['requests.json']
    receipt_rule = reply.get('delivery_status_rule')
    if receipt_rule:
        # A receipt scoped to this audience cannot claim delivery to other people.
        audience = {*payload['recipients'], actor}
        confirmed = any(e['kind']=='event' and e['payload'].get('id')==receipt_rule
                        and e['payload'].get('mode')=='transfer'
                        and audience<={*e['recipients'],e['author']}
                        for e in db.history(c, situation['situation_id']))
        value = {'text':requests['transfer_confirmed' if confirmed else 'transfer_unconfirmed'], 'refs':[]}
    elif reply['mode']=='forward':
        value = {'text': requests['forward'], 'refs': []}
    observation = None
    if isinstance(value, dict) and m6_observation.observes_reply(situation['input_json'], reply['rule']):
        observation = value.get('observation')
        value = {key: item for key, item in value.items() if key != 'observation'}
    require(isinstance(value,dict) and set(value)=={'text','refs'} and isinstance(value['text'],str)
            and bool(value['text'].strip()) and isinstance(value['refs'],list), 'AS_CHARACTER_RESPONSE_INVALID')
    history, items = character_context(c,situation,payload)
    visible_turns = {event['id'] for event in history}
    refs = value['refs']
    require(all(isinstance(ref,str) and (ref in items or ref in visible_turns) for ref in refs),
            'AS_CHARACTER_HIDDEN_SOURCE')
    material_refs = [ref for ref in refs if ref in items]
    turn_refs = [ref for ref in refs if ref in visible_turns]
    transfer = received_information(c, situation, job) if reply['mode'] == 'transfer_reply' else None
    if transfer:
        require(transfer['payload']['trigger_turn_id'] in turn_refs, 'AS_TRANSFER_REPLY_SOURCE_REQUIRED')
    response_payload = {'refs': material_refs, 'turn_refs': turn_refs, 'action_id': str(job['action_id'])}
    if transfer:
        response_payload['information_transfer_id'] = transfer['id']
    db.event(c,situation['situation_id'],'turn',at,author=actor,recipients=payload['recipients'],text=value['text'],
             payload=response_payload)
    receipt = {'id': reply['rule'], 'mode': reply['mode'], 'operation_id': str(job['action_id'])}
    if reply.get('trial'):
        trigger = next((entry for entry in history if entry['author'] == 'participant'
                        and entry.get('sequence_no') == payload.get('trigger_sequence')), None)
        trial = m6_observation.trial_fact(reply['trial'], trigger)
        fact = m6_observation.reply_fact(observation, value['text'])
        if trial and fact:
            receipt.update(trigger_turn_id=trigger['id'], trial=trial, observation=fact)
    db.event(c,situation['situation_id'],'event',at,author=actor,recipients=payload['recipients'],
             payload=receipt)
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
