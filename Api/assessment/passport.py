"""Проекция закреплённых паспортов в один вход AS; проведение от формата не зависит."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from Api.m5_case_runtime import checksum
from Api.m5_passport import allowed_profile

ROOT=Path(__file__).resolve().parents[2]
PACKAGE=ROOT/'assessment_definitions/prompts/assessment_case/v2'


def prompts():
    raw=(PACKAGE/'manifest.json').read_bytes()
    manifest=json.loads(raw)
    if (manifest['id'],manifest['version']) != ('assessment-case','1.1.0'):
        raise ValueError('ASSESSMENT_PROMPT_PACKAGE_INVALID')
    texts={}
    for artifact in manifest['artifacts']:
        data=(PACKAGE/artifact['name']).read_bytes()
        if hashlib.sha256(data).hexdigest()!=artifact['sha256']:
            raise ValueError('ASSESSMENT_PROMPT_CHECKSUM_MISMATCH')
        texts[artifact['name'].removesuffix('.md')]=data.decode() if artifact['name'].endswith('.md') else json.loads(data)
    if set(texts)!={'generation','review','dialogue','character','requests.json'}:
        raise ValueError('ASSESSMENT_PROMPT_PACKAGE_INCOMPLETE')
    return {'ref':{'id':manifest['id'],'version':manifest['version'],
                   'checksum':hashlib.sha256(raw).hexdigest()},'texts':texts}


def prepare_input(plan,position,operation_id):
    entry=plan['route'][position]
    if checksum(entry['source'])!=entry['case']['checksum']:
        raise ValueError('ASSESSMENT_CASE_CHECKSUM_MISMATCH')
    if checksum(plan['profile']['content'])!=plan['profile']['content_checksum']:
        raise ValueError('ASSESSMENT_PROFILE_CHECKSUM_MISMATCH')
    original=entry['source']['passport']
    if 'Сценарий' in original:
        from Api.m5_specialist_passport_preparation import build_specialist_passport_input
        assembled=build_specialist_passport_input(plan,position=position,operation_id=str(operation_id))
        materials=original['Сценарий']['Материалы']
        body=deepcopy(assembled['generator_input']['spec']['body'])
        body.update(events=assembled['server']['events'],completion=assembled['server']['completion'],
                    goals=original['Цели'])
    else:
        # Опубликованное представление STUD проецируется без нового планировщика.
        scenario=original['17 Сценарий Dialogue'];start=scenario['17.1 Старт']
        materials=scenario['17.2 Материалы и исходная доступность']
        events=scenario['17.3 Правила реакции и событий'];completion=scenario['17.4 Завершение']
        materials=[{'ID':'P00','Название':'Вводная','Содержание':start['Начальное предъявление']},*materials]
        order=list(start['Последовательность предъявления'])
        if 'P00' not in order:order.insert(0,'P00')
        body={'format':entry['source']['format'],'role':plan['role']['name'],
              'intent':original['8 Исходная ситуация'],'actors':original['11 Участники и позиции'],
              'scene':original['13 Условия и ограничения'],'assignment':original['12 Задача оцениваемого'],
              'opening':{'instructions':start['Начальное предъявление'],'order':order,
                         'recipients':start.get('Порядок'),'first_line':start.get('Первая реплика')},
              'material_requirements':{x['ID']:x for x in materials},'events':events,
              'completion':completion,'goals':original['22 IndicatorIDs']}
    return {'schema_version':1,'operation_id':str(operation_id),'position':position,
            'case':deepcopy(entry['case']),'profile_ref':{'id':plan['profile']['id'],'checksum':plan['profile']['checksum']},
            'program':deepcopy(plan['program']),'catalog':deepcopy(plan['catalog']),
            'passport':deepcopy(original),'targets':deepcopy(entry['targets']),
            'allowed_context':allowed_profile(plan['profile']['content'],include_confirmed_work=True),
            'spec':{'body':body,'demand':{'items':[{'id':x['ID'],'name':x['Название']} for x in materials]}},
            'prompts':prompts()}


def messages(source,kind,*,candidate=None,history=None,action=None,actor=None,visible_items=None,previous_error=None):
    payload={'instruction':source['prompts']['texts'][kind]}
    if kind=='generation':
        payload.update(allowed_context=source['allowed_context'],spec=source['spec'])
        if previous_error:payload['repair']=previous_error
    elif kind=='review':
        payload.update(passport=source['passport'],profile=source['allowed_context'],candidate=candidate)
    elif kind=='dialogue':
        payload.update(passport=source['passport'],situation=candidate,history=history,action=action)
    else:
        payload.update(actor=actor,history=history,items=visible_items,action=action)
    if previous_error:payload['previous_attempt_error']=previous_error
    return [{'role':'system','content':json.dumps(payload,ensure_ascii=False)},
            {'role':'user','content':source['prompts']['texts']['requests.json'][kind]}]
