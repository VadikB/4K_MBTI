from copy import deepcopy
import json
from pathlib import Path

import pytest
from Api.assessment.passport import messages, prepare_input
from Api.assessment.validation import review, validate_generated
from Api.m5_case_runtime import checksum
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_passport
from tests.unit.test_m5_specialist_passport_preparation import CASES, PROFILE

ROOT=Path(__file__).resolve().parents[2]


def plan(case_id='CASE.SPEC.02',version='v0.11'):
    source=load_passport(ROOT/CATALOG_PATH,case_id,version)
    return {'program':{'code':'specialist_pilot','version':'2.3'},'catalog':{'checksum':'synthetic'},
            'role':{'code':'specialist_expert','name':source['passport']['Шапка']['Допустимые базовые роли'][0]},
            'profile':{'id':7,'content':PROFILE,'content_checksum':checksum(PROFILE),'checksum':'a'*64,'sources':{}},
            'route':[{'source':source,'targets':source['passport']['Цели']['Наблюдаемость'],'case':{'id':case_id,'version':version,'checksum':checksum(source)}}]}


def candidate(source):
    body=source['spec']['body']
    alternative=body.get('completion',{}).get('Иное условие окончания основного сценария')
    actors=[{'id':key,'name':key,'role':'Синтетическая роль','active':True,'source_quote':body['actors'] if isinstance(body['actors'],str) else json.dumps(body['actors'],ensure_ascii=False),'initial_items':list(body['opening']['order'])} for key in ['C1','C2']] if alternative else []
    return {'body':{'scene':'Синтетическая сцена','assignment':'Синтетическое поручение','actors':actors,
        'opening':{'items':list(body['opening']['order']),'recipients':['participant']},'default_recipients':['participant'],
        'events':[{'id':e['ID'],'kind':'reveal','actor':'system','recipients':['participant'],
                   'items':e.get('Передаваемые материалы',[]),'repeatable':False,'audience':'fixed'} for e in body['events']],
        'completion':{'intent_clarification':'Вы сдаёте итог или продолжаете?','alternative':{'condition':alternative,'required_respondents':['C1','C2']} if alternative else None},'initial_turns':[]},
        'items':{item['id']:'Синтетический материал '+item['id'] for item in source['spec']['demand']['items']}}


@pytest.mark.parametrize('case_id,version,_order,_targets',CASES)
def test_full_pinned_passport_goals_and_materials_are_sent_together(case_id,version,_order,_targets):
    source=prepare_input(plan(case_id,version),0,'operation')
    request=messages(source,'generation')
    system=json.loads(request[0]['content'])
    assert system['spec']==source['spec']
    assert all('Самостоятельное действие' in x for x in system['spec']['body']['goals']['Наблюдаемость'])
    assert set(candidate(source)['items'])=={x['id'] for x in system['spec']['demand']['items']}
    assert 'synthetic@example' not in request[0]['content']
    assert validate_generated(source,candidate(source))


@pytest.mark.parametrize('mutate,code',[
    (lambda x:x['items'].pop('M01'),'AS_MATERIAL_ID_OR_TEXT_INVALID'),
    (lambda x:x['items'].update(F01='injected'),'AS_MATERIAL_ID_OR_TEXT_INVALID'),
    (lambda x:x['body']['opening']['items'].reverse(),'AS_OPENING_ORDER_CHANGED'),
    (lambda x:x['body']['events'][0].update(recipients=['invented']),'AS_EVENT_AUDIENCE_INVALID'),
])
def test_technical_defects_require_repair_of_the_same_as(mutate,code):
    source=prepare_input(plan(),0,'operation');value=candidate(source);mutate(value)
    with pytest.raises(ValueError,match=code):validate_generated(source,value)


def test_context_incompatibility_admits_working_same_case_with_a_problem():
    source=prepare_input(plan(),0,'operation');value=candidate(source)
    finding={'cause_key':'role-context','kind':'context_incompatibility',
             'requirement':'Применимость к роли','premise':'Синтетическое расхождение','consequence':'Нейтральный вариант',
             'sources_checked':['/allowed_context'],'evidence':[{'source':'candidate','pointer':'/body/scene','quote':'Синтетическая сцена'}]}
    result=review(source,value,{'working_material':True,'checks':{'role':False,'coherence':True,'independent_action':True,'mechanics':True},'issues':[finding]})
    assert result['admitted'] and result['status']=='admitted_with_context_issue'
    assert source['case']['id']=='CASE.SPEC.02'
    finding['evidence'][0]['quote']='не существующая цитата'
    with pytest.raises(ValueError,match='AS_REVIEW_QUOTE_NOT_FOUND'):
        review(source,value,{'working_material':True,'checks':{'role':False,'coherence':True,'independent_action':True,'mechanics':True},'issues':[finding]})


def test_character_request_contains_only_the_supplied_visible_history_and_items():
    source=prepare_input(plan(),0,'operation')
    request=messages(source,'character',history=[{'text':'доступная реплика'}],
                     actor={'id':'colleague','role':'коллега'},visible_items={'M01':'известно'},action={})
    sent=json.loads(request[0]['content'])
    assert 'passport' not in sent and 'spec' not in sent
    assert sent['items']=={'M01':'известно'}
    assert 'M04' not in json.dumps(sent,ensure_ascii=False)


def test_duplicate_assistant_fields_are_a_technical_failure():
    from Api.assessment.validation import decode_json
    with pytest.raises(ValueError,match='AS_DUPLICATE_JSON_FIELD'):
        decode_json('{"body":{},"items":{"M01":"one","M01":"two"}}')


def test_assessment_request_uses_saved_prompt_after_current_files_change(monkeypatch):
    import Api.assessment.passport as contract
    source=prepare_input(plan(),0,'saved-operation')
    expected=messages(source,'generation')
    monkeypatch.setattr(contract,'prompts',lambda: (_ for _ in ()).throw(AssertionError('current package read')))
    assert messages(source,'generation')==expected
