"""История SPEC.02 и фактические данные отправки без внешней модели."""
from copy import deepcopy
import json

from Api.assessment import m6_research_audit as audit


def sample():
    criterion = {"id": "K1.I13", "m2_version":"v1.1",
                 "name":"Реконструкция существенного смысла и позиции другого",
                 "definition":"Восстановление существенного смысла", "evidence_pattern":"Смысл позиции",
                 "levels":{"L0":"Нет", "L1":"Частично", "L2":"Основное", "L3":"Всё"}}
    event = {'id':'e3','sequence_no':3,'kind':'material','author':'system','recipients':['participant'],
             'text':None,'payload':{'material_id':'M03','text':'Срок — два рабочих дня','event_id':None,'complete':True}}
    final = {'situation_id':'as-2','assessment_id':'assessment','generated':{'body':{'scene':'Сцена','assignment':'Задание'}},
             'history':[event, {**event, 'id':'private','sequence_no':4,'recipients':['character']}]}
    payload = {'assessment_id':final['assessment_id'],'as':{'id':final['situation_id'],
                'recording':{'scene':'Сцена','assignment':'Задание','history':[deepcopy(event)]}},
                'criterion':deepcopy(criterion),'target':{'indicator_id':'K1.I13','m2_version':'v1.1'}}
    return criterion, final, payload


def test_audit_serialized_consistent_material_and_criterion():
    criterion, final, payload = sample()
    raw = json.dumps({'messages':[{'role':'system','content':'Система'},
        {'role':'user','content':'Вход\n'+json.dumps(payload)}]}).encode()
    truth = audit.inspect_serialized(raw, final, criterion)
    assert truth['status']=='verified' and truth['events'][0]['material_id']=='M03'
    assert truth['stage']=='serialized_request_before_dispatch'


def test_audit_checks_missing_m03_and_m2_substitution_independently():
    criterion, final, payload = sample()
    payload['as']['recording']['history']=[]
    material, = audit.compare(final, criterion, payload)['issues']
    assert material['code']=='M6_VISIBLE_EVENT_MISSING' and material['material_id']=='M03'
    criterion, final, payload = sample()
    payload['criterion']['name']='Другой критерий'
    problem, = audit.compare(final, criterion, payload)['issues']
    assert problem['code']=='M6_FROZEN_CRITERION_MISMATCH' and problem['fields']==['name']


def test_saved_audit_detects_material_the_participant_could_not_see():
    criterion, final, payload = sample()
    payload['as']['recording']['history'].append(deepcopy(final['history'][1]))
    issues = audit.compare(final, criterion, payload)['issues']
    assert any(issue['code'] == 'M6_EXTRA_OR_DUPLICATED_EVENT' for issue in issues)
