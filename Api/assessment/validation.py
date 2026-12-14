"""Техническая целостность и проверяемые основания решений, без оценочных норм."""
import json
import re

from Api.assessment import addressing


def require(condition,code):
    if not condition:raise ValueError(code)


def nonempty(value):
    return isinstance(value,str) and bool(value.strip())


def identities(source):
    return [x['id'] for x in source['spec']['demand']['items']]


def validate_generated(source,value):
    require(isinstance(value,dict) and set(value)=={'body','items'},'AS_BODY_ITEMS_REQUIRED')
    items=value['items'];body=value['body'];ids=set(identities(source))
    require(isinstance(items,dict) and set(items)==ids and all(nonempty(x) for x in items.values()),'AS_MATERIAL_ID_OR_TEXT_INVALID')
    require(isinstance(body,dict) and set(body)=={'scene','assignment','actors','opening','default_recipients','events','completion','initial_turns'},'AS_BODY_INCOMPLETE')
    require(nonempty(body['scene']) and nonempty(body['assignment']),'AS_SCENE_ASSIGNMENT_REQUIRED')
    require(isinstance(body['actors'],list),'AS_ACTORS_INVALID')
    actors={'participant','system'}
    for actor in body['actors']:
        require(isinstance(actor,dict) and set(actor)=={'id','name','role','active','source_quote','initial_items'},'AS_ACTOR_FIELDS_INVALID')
        identity=actor['id']
        require(nonempty(identity) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,80}',identity)
                and identity not in actors,'AS_ACTOR_ID_INVALID')
        require(all(nonempty(actor[k]) for k in ('name','role','source_quote')) and type(actor['active']) is bool,'AS_ACTOR_ROLE_INVALID')
        require(actor['source_quote'] in json.dumps(source['spec']['body'],ensure_ascii=False),'AS_ACTOR_SOURCE_UNRESOLVED')
        require(isinstance(actor['initial_items'],list) and set(actor['initial_items'])<=ids,'AS_ACTOR_MATERIALS_INVALID')
        actors.add(identity)
    opening=body['opening']
    require(isinstance(opening,dict) and opening.get('items')==source['spec']['body']['opening']['order'],'AS_OPENING_ORDER_CHANGED')
    require(isinstance(opening.get('recipients'),list) and 'participant' in opening['recipients'] and set(opening['recipients'])<=actors-{'system'},'AS_OPENING_AUDIENCE_INVALID')
    require(isinstance(body['default_recipients'],list) and set(body['default_recipients'])<=actors-{'system'},'AS_DEFAULT_AUDIENCE_INVALID')
    raw_events={x['ID']:x for x in source['spec']['body']['events']}
    require(isinstance(body['events'],list) and len(body['events'])==len(raw_events),'AS_EVENTS_INCOMPLETE')
    seen=set()
    for event in body['events']:
        require(isinstance(event,dict) and set(event)=={'id','kind','actor','recipients','items','repeatable','audience'},'AS_EVENT_FIELDS_INVALID')
        require(event['id'] in raw_events and event['id'] not in seen,'AS_EVENT_ID_INVALID')
        seen.add(event['id'])
        require(event['audience'] in {'fixed','actual'} and event['kind'] in {'reveal','transfer'} and (event['actor'] in actors if isinstance(event['actor'],str) else isinstance(event['actor'],list) and bool(event['actor']) and set(event['actor'])<=actors) and type(event['repeatable']) is bool,'AS_EVENT_ACTION_INVALID')
        require(isinstance(event['recipients'],list) and set(event['recipients'])<=actors-{'system'},'AS_EVENT_AUDIENCE_INVALID')
        require(isinstance(event['items'],list) and set(event['items'])<=ids,'AS_EVENT_MATERIAL_INVALID')
        explicit=raw_events[event['id']].get('Передаваемые материалы')
        if explicit is not None:require(event['items']==explicit,'AS_EVENT_TRANSFER_CHANGED')
    finish=body['completion']
    require(isinstance(finish,dict) and set(finish)=={'intent_clarification','alternative'} and nonempty(finish['intent_clarification']),'AS_COMPLETION_INVALID')
    alternative=finish['alternative']
    if 'Иное условие окончания основного сценария' in source['spec']['body']['completion']:
        require(alternative is not None,'AS_ALTERNATIVE_OMITTED')
    if alternative is not None:
        require(isinstance(alternative,dict) and set(alternative)=={'condition','required_respondents'} and nonempty(alternative['condition']),'AS_ALTERNATIVE_INVALID')
        require(isinstance(alternative['required_respondents'],list) and set(alternative['required_respondents'])<=actors-{'system','participant'},'AS_ALTERNATIVE_AUDIENCE_INVALID')
        original=source['spec']['body']['completion']
        require('Иное условие окончания основного сценария' in original,'AS_ALTERNATIVE_NOT_IN_PASSPORT')
    require(isinstance(body['initial_turns'],list),'AS_INITIAL_TURNS_INVALID')
    for turn in body['initial_turns']:
        require(isinstance(turn,dict) and set(turn)=={'author','recipients','text','refs'} and nonempty(turn['text']),'AS_INITIAL_TURN_INVALID')
        require(turn['author'] in actors-{'participant','system'} and set(turn['recipients'])<=actors-{'system'},'AS_INITIAL_TURN_AUDIENCE_INVALID')
        author=next(a for a in body['actors'] if a['id']==turn['author'])
        known=set(author['initial_items']) | (set(opening['items']) if turn['author'] in opening['recipients'] else set())
        require(set(turn['refs'])<=known,'AS_INITIAL_TURN_HIDDEN_SOURCE')
    addressing.validate_candidate(source, body)
    return value


def pointer(root,path):
    if path=='':return root
    require(isinstance(path,str) and path.startswith('/'),'AS_SOURCE_POINTER_INVALID')
    try:
        for part in path.split('/')[1:]:
            part=part.replace('~1','/').replace('~0','~')
            root=root[int(part)] if isinstance(root,list) else root[part]
        return root
    except (ValueError,TypeError,KeyError,IndexError) as exc:
        raise ValueError('AS_SOURCE_POINTER_UNRESOLVED') from exc


def review(source,candidate,value):
    require(isinstance(value,dict) and set(value)=={'working_material','checks','issues'},'AS_REVIEW_FIELDS_INVALID')
    require(type(value['working_material']) is bool and isinstance(value['checks'],dict)
            and set(value['checks'])=={'role','coherence','independent_action','mechanics'}
            and all(type(x) is bool for x in value['checks'].values()),'AS_REVIEW_CHECKS_INVALID')
    require(isinstance(value['issues'],list),'AS_REVIEW_ISSUES_INVALID')
    origins={'passport':source['passport'],'profile':source['allowed_context'],'candidate':candidate}
    causes=set()
    for issue in value['issues']:
        require(isinstance(issue,dict) and set(issue)=={'cause_key','kind','requirement','premise','consequence','sources_checked','evidence'},'AS_REVIEW_ISSUE_FIELDS_INVALID')
        require(all(nonempty(issue[k]) for k in ('cause_key','requirement','premise','consequence')) and issue['cause_key'] not in causes,'AS_REVIEW_CAUSE_INVALID')
        causes.add(issue['cause_key'])
        require(issue['kind'] in {'context_incompatibility','technical_defect'} and isinstance(issue['sources_checked'],list) and issue['sources_checked'],'AS_REVIEW_ISSUE_KIND_INVALID')
        require(isinstance(issue['evidence'],list) and issue['evidence'],'AS_REVIEW_EVIDENCE_REQUIRED')
        for evidence in issue['evidence']:
            require(isinstance(evidence,dict) and set(evidence)=={'source','pointer','quote'} and evidence['source'] in origins and nonempty(evidence['quote']),'AS_REVIEW_SOURCE_INVALID')
            resolved=pointer(origins[evidence['source']],evidence['pointer'])
            require(evidence['quote'] in (resolved if isinstance(resolved,str) else json.dumps(resolved,ensure_ascii=False)),'AS_REVIEW_QUOTE_NOT_FOUND')
    return review_decision(value)


def review_decision(value):
    content_ok=value['working_material'] and all(value['checks'][k] for k in ('coherence','independent_action','mechanics'))
    context_issue=any(x['kind']=='context_incompatibility' for x in value['issues'])
    technical_issue=any(x['kind']=='technical_defect' for x in value['issues'])
    admitted=content_ok and not technical_issue and (value['checks']['role'] or context_issue)
    return {**value,'admitted':admitted,'status':('admitted_with_context_issue' if context_issue else 'admitted') if admitted else 'repair_required'}


def evidence(history,refs):
    require(isinstance(refs,list) and refs,'AS_DECISION_EVIDENCE_REQUIRED')
    by_id={x['id']:x for x in history}
    for ref in refs:
        require(isinstance(ref,dict) and set(ref)=={'history_id','quote'} and ref['history_id'] in by_id and nonempty(ref['quote']),'AS_DECISION_EVIDENCE_INVALID')
        fact=by_id[ref['history_id']]
        material=fact.get('text') or json.dumps(fact.get('payload',{}),ensure_ascii=False)
        require(ref['quote'] in material,'AS_DECISION_QUOTE_NOT_FOUND')
    return [by_id[ref['history_id']] for ref in refs]


def decode_json(text):
    def fields(pairs):
        value={}
        for key,item in pairs:
            require(key not in value,'AS_DUPLICATE_JSON_FIELD')
            value[key]=item
        return value
    return json.loads(text,object_pairs_hook=fields)
