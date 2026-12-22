"""Проекция закреплённых паспортов в один вход AS; проведение от формата не зависит."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from Api.assessment import as_review, compiled_as, substantive_review
from Api.m5_case_runtime import checksum
from Api.m5_passport import allowed_profile

ROOT=Path(__file__).resolve().parents[2]
PACKAGE=ROOT/'assessment_definitions/prompts/assessment_case/v2'
LEGACY_VERSION = '1.1.0'
CATALOG_LEGACY_VERSION = '2.0.0'
CATALOG_VERSION = '2.1.0'
COMPILED_INITIAL_VERSION = '2.2.0'
COMPILED_PREVIOUS_VERSION = '2.3.0'
COMPILED_CONTENT_VERSION = '2.4.0'
COMPILED_TRANSFER_VERSION = '2.5.0'
COMPILED_SPAN_VERSION = '2.6.0'
COMPILED_VERSION = substantive_review.VERSION
COMPILED_VERSIONS = {COMPILED_INITIAL_VERSION, COMPILED_PREVIOUS_VERSION, COMPILED_CONTENT_VERSION, COMPILED_TRANSFER_VERSION, COMPILED_SPAN_VERSION, substantive_review.PREVIOUS_VERSION, COMPILED_VERSION}


def prompts(version=LEGACY_VERSION):
    from Api.assessment import one_reply_templates
    if version in one_reply_templates.PACKAGES:
        return one_reply_templates.prompts(version)
    directories = {LEGACY_VERSION: 'v2', CATALOG_LEGACY_VERSION: 'v3', CATALOG_VERSION: 'v4', COMPILED_INITIAL_VERSION: 'v5', COMPILED_PREVIOUS_VERSION: 'v6', COMPILED_CONTENT_VERSION: 'v7', COMPILED_TRANSFER_VERSION: 'v8', COMPILED_SPAN_VERSION: 'v9', substantive_review.PREVIOUS_VERSION: 'v10', COMPILED_VERSION: 'v11'}
    if version not in directories:
        raise ValueError('ASSESSMENT_PROMPT_PACKAGE_INVALID')
    directory = PACKAGE.with_name(directories[version])
    raw=(directory/'manifest.json').read_bytes()
    manifest=json.loads(raw)
    if (manifest['id'],manifest['version']) != ('assessment-case',version):
        raise ValueError('ASSESSMENT_PROMPT_PACKAGE_INVALID')
    texts={}
    for artifact in manifest['artifacts']:
        data=(directory/artifact['name']).read_bytes()
        if hashlib.sha256(data).hexdigest()!=artifact['sha256']:
            raise ValueError('ASSESSMENT_PROMPT_CHECKSUM_MISMATCH')
        texts[artifact['name'].removesuffix('.md')]=data.decode() if artifact['name'].endswith('.md') else json.loads(data)
    expected = {'generation','review','dialogue','character','requests.json'}
    if version != LEGACY_VERSION:
        expected.update({'review.schema.json', 'review-repair'})
    if version in {substantive_review.PREVIOUS_VERSION, COMPILED_VERSION}:
        expected.add('review-questions.json')
    if set(texts)!=expected:
        raise ValueError('ASSESSMENT_PROMPT_PACKAGE_INCOMPLETE')
    return {'ref':{'id':manifest['id'],'version':manifest['version'],
                   'checksum':hashlib.sha256(raw).hexdigest()},'texts':texts}


def prepare_input(plan,position,operation_id):
    entry=plan['route'][position]
    if checksum(entry['source'])!=entry['case']['checksum']:
        raise ValueError('ASSESSMENT_CASE_CHECKSUM_MISMATCH')
    if checksum(plan['profile']['content'])!=plan['profile']['content_checksum']:
        raise ValueError('ASSESSMENT_PROFILE_CHECKSUM_MISMATCH')
    from Api.assessment import one_reply, one_reply_templates
    if one_reply.selected(plan.get("program", {})) or "execution" in plan:
        return one_reply_templates.prepare_input(plan, position, operation_id)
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
    if 'material_addressing' in entry:
        body['material_addressing'] = deepcopy(entry['material_addressing'])
    frozen = plan.get('as_prompt_package')
    package = prompts(frozen['version']) if frozen else prompts()
    if frozen and package['ref'] != frozen:
        raise ValueError('ASSESSMENT_PROMPT_CHECKSUM_MISMATCH')
    return {'schema_version':1,'operation_id':str(operation_id),'position':position,
            'case':deepcopy(entry['case']),'profile_ref':{'id':plan['profile']['id'],'checksum':plan['profile']['checksum']},
            'program':deepcopy(plan['program']),'catalog':deepcopy(plan['catalog']),
            'passport':deepcopy(original),'targets':deepcopy(entry['targets']),
            'allowed_context':allowed_profile(plan['profile']['content'],include_confirmed_work=True),
            'spec':{'body':body,'demand':{'items':[{'id':x['ID'],'name':x['Название']} for x in materials]}},
            'prompts':package, **({'as_structure': deepcopy(entry['as_structure'])}
                                 if package['ref']['version'] in COMPILED_VERSIONS else {})}


def messages(source,kind,*,candidate=None,history=None,action=None,actor=None,visible_items=None,previous_error=None,review_repair=None,previous_output=None,content_patch=None):
    if 'execution' in source:
        from Api.assessment import one_reply_templates
        return one_reply_templates.messages(source, kind, candidate=candidate, previous_error=previous_error,
                                             review_repair=review_repair, content_patch=content_patch)
    payload={'instruction':source['prompts']['texts'][kind]}
    if kind=='generation':
        spec = compiled_as.generation_spec(source) if compiled_as.enabled(source) else source['spec']
        payload.update(allowed_context=source['allowed_context'],spec=spec)
        if compiled_as.addressable_content(source):
            payload['response_schema'] = compiled_as.content_schema(source,content_patch)
            if content_patch:
                payload['retained_content_for_consistency'] = content_patch
        if previous_error:payload['repair']=previous_error
    elif kind=='review':
        if substantive_review.enabled(source):
            payload.update(substantive_review.request(source,candidate,review_repair))
        elif as_review.uses_catalog(source):
            payload.update(catalog=as_review.catalog(source,candidate),
                           response_schema=source['prompts']['texts']['review.schema.json'])
            if source['prompts']['ref']['version'] in {COMPILED_PREVIOUS_VERSION, COMPILED_CONTENT_VERSION, COMPILED_TRANSFER_VERSION, COMPILED_SPAN_VERSION}:
                payload['compiled_opening_order'] = source['spec']['body']['opening']['order']
        else:
            payload.update(passport=source['passport'],profile=source['allowed_context'],candidate=candidate)
    elif kind=='dialogue':
        if compiled_as.enabled(source):
            payload.update(action=action)
            if any(rule.get('action_fields') for rule in (action or {}).get('allowed_actions', {}).values()):
                payload['instruction'] += (' Для правила с action_fields используй дополнительные поля '
                                           'внутри действия по описанию этого правила.')
        else:
            payload.update(passport=source['passport'],situation=candidate,history=history,action=action)
    else:
        payload.update(actor=actor,history=history,items=visible_items,action=action)
        if kind == 'character' and action and action.get('observation_turn_ref'):
            payload['instruction'] += (' Дополнительно укажи observation с полями kind и quote. '
                                       'Для состоявшейся пробы из observation_turn_ref и фактического '
                                       'отклика используй trial_feedback. Если именно отклик на эту '
                                       'пробу выявил конкретное ограничение варианта, укажи limitation. '
                                       'Обещание, прогноз, запрос и нерелевантный отклик помечай other. '
                                       'Поле quote должно дословно встречаться в твоей реплике text.')
    if previous_error:payload['previous_attempt_error']=previous_error
    request_kind = 'generation_patch' if kind=='generation' and content_patch else kind
    if kind=='dialogue' and action and action.get('repair_transfer_rules'):
        request_kind = 'transfer_repair'
    elif kind=='dialogue' and action and action['phase']=='after_submission':
        request_kind = 'submission_transfers'
    elif (kind=='dialogue' and compiled_as.enabled(source) and action
          and any(rule.get('transfer_sources') for rule in action['allowed_actions'].values())):
        request_kind = 'dialogue_with_transfers'
    request = [{'role':'system','content':json.dumps(payload,ensure_ascii=False)},
               {'role':'user','content':source['prompts']['texts']['requests.json'][request_kind]}]
    if review_repair:
        if substantive_review.enabled(source):
            data = {'code': review_repair['code'], 'issues': review_repair.get('issues', [])}
        else:
            data = {'feedback':review_repair,'previous_output':previous_output or ''}
        request.append({'role':'user','content':source['prompts']['texts']['review-repair']+'\n'+json.dumps(data,ensure_ascii=False)})
    return request
