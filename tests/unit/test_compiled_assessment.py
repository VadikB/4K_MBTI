from unittest.mock import Mock, patch

import pytest

from Api.assessment import compiled_as, compiled_dialogue, m6_input, passport, runtime, storage
from Api.m5_case_runtime import checksum


def source():
    original = {'roles': 'Ведущий и коллега'}
    roles = {'peer': {'name':'Коллега','quote':original['roles'],'known':['P00']}}
    events = {
        'clarify': {'mode':'reply','actors':['peer'],'materials':[]},
        'forward': {'mode':'forward','actors':['peer'],'materials':[]},
        'give': {'mode':'delivery','actors':['peer'],'materials':['M01']},
    }
    prompts = passport.prompts(passport.COMPILED_VERSION)
    return {
        'passport':original,'prompts':prompts,
        'spec':{'body':{'actors':original['roles'],'opening':{'order':['P00']},
                       'events':[{'ID':key} for key in events],'completion':{}},
                'demand':{'items':[{'id':'P00'},{'id':'M01'}]}},
        'as_structure':{'passport_checksum':checksum(original),'roles':roles,'events':events,
                        'default':['peer'],'openings':[]},
    }


def content():
    return {'scene':'Обсуждение задачи', 'assignment':'Проверить документ.',
            'materials':{'P00':'Исходное поручение','M01':'Закрытая справка'}}


def test_compiled_generation_has_only_content_and_restores_frozen_claims():
    frozen=source()
    prepared=compiled_as.assemble(frozen,content())
    assert prepared['body']['opening']=={'items':['P00'],'recipients':['participant']}
    assert prepared['body']['actors'][0]['initial_items']==['P00']
    assert [event['items'] for event in prepared['body']['events']]==[[],[],['M01']]
    with pytest.raises(ValueError,match='AS_COMPILED_CONTENT_FIELDS_INVALID'):
        compiled_as.assemble(frozen,{**content(),'opening':{'items':['M01']}})


@pytest.mark.parametrize('action,creates_delivery',[('clarify',False),('forward',False),('give',True)])
def test_dialogue_distinguishes_reply_request_and_delivery(action,creates_delivery):
    frozen=source()
    generated=compiled_as.assemble(frozen,content())
    history=[{'id':'turn-1','kind':'turn','sequence_no':1,'author':'participant',
              'recipients':['peer'],'text':'Можно пояснить?', 'payload':{}}]
    situation={'situation_id':'case','state':'active','input_json':frozen,
               'generated_json':generated,'runtime_json':{}}
    job={'id':'work','action_id':'a','payload':{'phase':'after_participant','recipients':['peer']}}
    proposal={'intent':'continue','actions':[{'rule_id':action,
                         'basis':[{'history_id':'turn-1','quote':'Можно пояснить?'}]}]}
    def remember(c,sid,kind,at,**kwargs):
        history.append({'id':str(len(history)+1),'sequence_no':len(history)+1,'kind':kind,**kwargs})
    with patch.object(storage,'history',return_value=history),patch.object(storage,'event',side_effect=remember),         patch.object(storage,'enqueue') as queued, patch.object(runtime,'deliver') as delivery,         patch.object(runtime,'visible_items',return_value={}):
        compiled_dialogue.apply(Mock(),{},situation,job,proposal,None,Mock())
        if creates_delivery:
            assert delivery.call_count==1 and delivery.call_args.args[2:4]==(['M01'],['participant'])
            compiled_dialogue.apply(Mock(),{},situation,job,proposal,None,Mock())
            assert delivery.call_count==1
        else:
            assert not delivery.called
            payload=queued.call_args.kwargs['payload']
            compiled_dialogue.save_character(Mock(),{},situation,{**job,'payload':payload},
                                              {'text':'Могу пояснить поручение.','refs':[]},None)
            assert history[1]['kind']=='turn'
            assert history[1]['author']=='peer'
            if action=='forward':
                assert history[1]['text']==frozen['prompts']['texts']['requests.json']['forward']
            assert not delivery.called


def test_compiled_character_context_uses_only_material_available_to_the_audience():
    def read(c,situation,recipient):
        return {'P00':'Поручение','M01':'Закрытая справка'} if recipient=='peer' else {'P00':'Поручение'}
    private={'id':'hidden','kind':'turn','author':'peer','recipients':['peer'],'text':'Служебное'}
    with patch.object(runtime,'visible_items',side_effect=read),         patch.object(runtime,'visible_history',return_value=[private]):
        history,items=compiled_dialogue.character_context(None,{}, {'actor':'peer','recipients':['participant']})
    assert history==[]
    assert items=={'P00':'Поручение'}


def test_frozen_m6_packages_remain_resolvable():
    for version in ('1.0.0','2.0.0','3.0.0','3.1.0','3.2.0','3.3.0','3.4.0','3.5.0'):
        assert m6_input.prompt_package(version)['ref']['version']==version


def test_m6_action_proof_distinguishes_pending_action_and_a_performed_plan():
    from Api.assessment.m6_result import canonicalize
    quote = 'Предлагаю передать проект координатору во вторник.'
    sequence = [{'id':'turn-1','kind':'turn','sequence_no':1,'author':'participant','text':quote}]
    frozen = {'schema_version':2,'mechanism':m6_input.prompt_package('3.4.0'),
              'target':{'indicator_id':'synthetic','m2_version':'v1.1'},
              'as':{'recording':{'opening_delivery':{'unconfirmed_material_ids':[]},'history':sequence}}}
    response = {'outcome':'level','level':'L1','opportunity':{
                  'status':'present','basis':'Доступная задача','history_ids':['turn-1']},
                'fragments':[{'turn_id':'turn-1','quote':quote}],'rationale':'Конкретное предложение',
                'action_proof':{'manifestation':'intention','object_quote':'проект координатору'}}
    with pytest.raises(ValueError,match='M6_ACTION_UNSUPPORTED'):
        canonicalize(response,frozen)
    response['action_proof']['manifestation']='performed'
    assert canonicalize(response,frozen)['level']=='L1'
    response['action_proof']['object_quote']='скрытая справка'
    with pytest.raises(ValueError,match='M6_ACTION_OBJECT_UNSUPPORTED'):
        canonicalize(response,frozen)


def test_generation_recovers_only_a_single_unmatched_closing_brace():
    assert compiled_as.decode_content('{"scene":"Обсуждение"}') == ({'scene':'Обсуждение'}, False)
    assert compiled_as.decode_content('{"scene":"Обсуждение"}}') == ({'scene':'Обсуждение'}, True)
    for malformed in ('{"scene":"a"}{}','{"scene":"a"}}}','{"scene":"a","scene":"b"}}'):
        with pytest.raises(ValueError):
            compiled_as.decode_content(malformed)


def test_reply_accepts_only_shared_turn_refs_and_records_them_separately():
    from Api.assessment.compiled_dialogue import save_character
    frozen=source()
    turn={'id':'visible-turn','kind':'turn','author':'participant','recipients':['peer'],'text':'Вопрос'}
    job={'id':'work','action_id':'a','payload':{'actor':'peer','recipients':['participant'],
         'responded':[],'remaining':[],'trigger_sequence':1,'original_recipients':['peer'],
         'replies':{'peer':{'rule':'clarify','mode':'reply'}}}}
    situation={'situation_id':'case','input_json':frozen,'state':'active'}
    with patch.object(runtime,'visible_history',return_value=[turn]),         patch.object(runtime,'visible_items',return_value={'P00':'Поручение'}),         patch.object(storage,'event') as event, patch.object(storage,'enqueue'):
        save_character(Mock(),{},situation,job,{'text':'По вашему вопросу…','refs':['visible-turn','P00']},None)
        payload=event.call_args_list[0].kwargs['payload']
        assert payload['refs']==['P00'] and payload['turn_refs']==['visible-turn']
        with pytest.raises(ValueError,match='AS_CHARACTER_HIDDEN_SOURCE'):
            save_character(Mock(),{},situation,job,{'text':'Ответ','refs':['private-turn']},None)
        assert event.call_count==2

def test_generation_repairs_only_missing_required_slot_without_replacing_accepted_content():
    frozen=source()
    response=content()
    opening=response['materials'].pop('P00')
    with pytest.raises(compiled_as.MissingContent) as caught:
        compiled_as.complete_content(frozen,response,None)
    retained=caught.value.retained
    assert caught.value.details=={'missing_material_ids':['P00']}
    schema=compiled_as.content_schema(frozen,retained)
    assert schema['required']==['materials']
    assert schema['properties']['materials']['required']==['P00']
    with pytest.raises(ValueError,match='AS_MATERIAL_ID_OR_TEXT_INVALID'):
        compiled_as.complete_content(frozen,{'materials':{'P00':opening,'M01':'Замена'}},retained)
    full=compiled_as.complete_content(frozen,{'materials':{'P00':opening}},retained)
    assert full['materials']==content()['materials']
    assert compiled_as.assemble(frozen,full)['body']['opening']['items']==['P00']


def test_confirmed_automatic_delivery_is_scoped_to_the_current_operation_and_idempotent():
    frozen=source()
    frozen['as_structure']['events']['give'].update(automatic_after=['clarify'],after_any=['clarify'])
    generated=compiled_as.assemble(frozen,content())
    h=[{'id':'t1','kind':'turn','sequence_no':1,'author':'participant','recipients':['peer'],'text':'Вопрос','payload':{}},
       {'id':'old','kind':'event','sequence_no':2,'author':'peer','recipients':['participant'],
        'payload':{'operation_id':'old','id':'clarify','mode':'reply'}}]
    s={'state':'active','situation_id':'s','input_json':frozen,'generated_json':generated}
    job={'action_id':'a','payload':{'trigger_sequence':1,'original_recipients':['peer','observer']}}
    def remember(c,sid,kind,at,**kwargs):
        h.append({'id':str(len(h)+1),'sequence_no':len(h)+1,'kind':kind,**kwargs})
    with patch.object(storage,'history',return_value=h), patch.object(storage,'event',side_effect=remember),         patch.object(runtime,'deliver') as delivery:
        compiled_dialogue.complete_confirmed_deliveries(Mock(),s,job,None)
        assert not delivery.called
        h.append({**h[-1],'id':'now','payload':{**h[-1]['payload'],'operation_id':'a'}})
        compiled_dialogue.complete_confirmed_deliveries(Mock(),s,job,None)
        assert not delivery.called
        job['payload']['original_recipients']=['peer']
        compiled_dialogue.complete_confirmed_deliveries(Mock(),s,job,None)
        compiled_dialogue.complete_confirmed_deliveries(Mock(),s,job,None)
        assert delivery.call_count==1 and delivery.call_args.args[2:4]==(['M01'],['participant'])
        assert h[-1]['payload']['confirmed_rule_ids']==['clarify']


def test_current_m6_contract_does_not_duplicate_a_proven_citation():
    from Api.assessment.m6_result import canonicalize
    quote='Предложил конкретный способ сверки заявок.'
    source={'schema_version':2,'mechanism':m6_input.prompt_package(m6_input.FACTUAL_VERSION),
            'target':{'indicator_id':'synthetic','m2_version':'v1.1'},'as':{'recording':{
              'opening_delivery':{'unconfirmed_material_ids':[]},
              'history':[{'id':'turn','sequence_no':1,'kind':'turn','author':'participant','text':quote}]}}}
    response={'outcome':'level','level':'L1','opportunity':{'status':'present','basis':'Задание','history_ids':['turn']},
              'fragments':[{'turn_id':'turn','quote':quote}],'rationale':'Сформулирован способ сверки заявок.',
              'action_proof':{'manifestation':'performed','object_identified':True}}
    assert canonicalize(response,source)['level']=='L1'
    response['action_proof']['object_identified']=False
    with pytest.raises(ValueError,match='M6_ACTION_OBJECT_UNIDENTIFIED'):
        canonicalize(response,source)
    response['action_proof']['object_identified']=True
    response['fragments'][0]['quote']='Служебное знание'
    with pytest.raises(ValueError,match='M6_FRAGMENT_QUOTE_MISMATCH'):
        canonicalize(response,source)
    response['fragments'][0]['turn_id']='character'
    with pytest.raises(ValueError,match='M6_FRAGMENT_NOT_PARTICIPANT_TURN'):
        canonicalize(response,source)
