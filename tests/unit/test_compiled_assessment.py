from unittest.mock import Mock, patch

import pytest

from Api.assessment import assignment, compiled_as, compiled_dialogue, m6_input, passport, runtime, storage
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
    for version in ('1.0.0','2.0.0','3.0.0','3.1.0','3.2.0','3.3.0','3.4.0','3.5.0','3.6.0','3.6.1'):
        assert m6_input.prompt_package(version)['ref']['version']==version


@pytest.mark.parametrize(('module', 'directory', 'code'), [
    (passport, 'v11', 'ASSESSMENT_PROMPT_PACKAGE_INVALID'),
    (m6_input, 'v16', 'M6_PROMPT_PACKAGE_INVALID'),
])
def test_new_assignment_rejects_malformed_mechanism_manifest(tmp_path, monkeypatch, module, directory, code):
    package = tmp_path / directory
    package.mkdir()
    (package / 'manifest.json').write_bytes(b'[]')
    monkeypatch.setattr(module, 'PACKAGE', tmp_path / module.PACKAGE.name)
    with pytest.raises(ValueError, match=f'^{code}$'):
        assignment._standard_mechanism()


def test_new_specialist_structure_rejects_changed_manifest(tmp_path, monkeypatch):
    (tmp_path / 'manifest.json').write_bytes(b'[]')
    (tmp_path / 'projection.json').write_bytes(b'{}')
    monkeypatch.setattr(compiled_as, '_PACKAGE', tmp_path)
    with pytest.raises(ValueError, match='^AS_COMPILED_PROJECTION_CHECKSUM_MISMATCH$'):
        compiled_as.freeze({'passport': {}}, None)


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


def test_legacy_m6_contract_does_not_duplicate_a_proven_citation():
    from Api.assessment.m6_result import canonicalize
    quote='Предложил конкретный способ сверки заявок.'
    source={'schema_version':2,'mechanism':m6_input.prompt_package("3.7.1"),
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


def test_m6_complete_absence_and_ambiguous_evidence_are_distinct():
    from Api.assessment.m6_result import canonicalize

    quote = 'Закончил. Дополнений нет.'
    history = [{'id':'start','kind':'material','sequence_no':1,'author':'system','text':'Представьте рекомендацию.'},
               {'id':'end','kind':'turn','sequence_no':2,'author':'participant','text':quote}]
    opening = {'unconfirmed_material_ids':[]}
    frozen = {'schema_version':2,'mechanism':m6_input.prompt_package('3.6.0'),
              'target':{'indicator_id':'synthetic','m2_version':'v1'},
              'as':{'recording':{'opening_delivery':opening,'history':history}}}
    wire = {'outcome':'insufficient_data','level':None,
            'opportunity':{'status':'present','basis':'Предъявлено задание','history_ids':['start']},
            'fragments':[],'rationale':'Рекомендация отсутствует.',
            'action_proof':{'manifestation':'absent_in_complete_episode','object_identified':False}}
    assert canonicalize(wire, frozen)['level']=='L0'
    empty_untyped = {**wire,'action_proof':{'manifestation':'none','object_identified':False}}
    with pytest.raises(ValueError,match='M6_EPISODE_DECISION_CONFLICT'):
        canonicalize(empty_untyped,frozen)
    with pytest.raises(ValueError,match='M6_EPISODE_DECISION_CONFLICT'):
        canonicalize({**wire,'fragments':[{'turn_id':'end','quote':quote}]},frozen)
    opening['unconfirmed_material_ids']=['P00']
    with pytest.raises(ValueError,match='M6_OPENING_DELIVERY_UNCONFIRMED'):
        canonicalize(wire,frozen)
    with pytest.raises(ValueError,match='M6_RECORDING_OR_PROCESSING_INCOMPLETE'):
        canonicalize({**wire,'outcome':'technical_failure'},frozen)
    opening['unconfirmed_material_ids']=[]
    no_opportunity = {**empty_untyped,'outcome':'no_opportunity',
                      'opportunity':{**wire['opportunity'],'status':'absent'}}
    assert canonicalize(no_opportunity,frozen)['level'] is None
    ambiguous = {**wire,'fragments':[{'turn_id':'end','quote':quote}],
                 'action_proof':{'manifestation':'description','object_identified':False}}
    assert canonicalize(ambiguous,frozen)['outcome']=='insufficient_data'
    frozen['mechanism'] = m6_input.prompt_package('3.6.1')
    extra = {**wire,'fragments':[{'turn_id':'end','quote':quote}]}
    with pytest.raises(ValueError,match='M6_EPISODE_DECISION_CONFLICT'):
        canonicalize(extra,frozen)
    extra['opportunity']={**wire['opportunity'],'history_ids':['start','end']}
    canonical = canonicalize(extra,frozen)
    assert canonical['level']=='L0' and canonical['fragments']==[]
    extra['fragments'][0]['quote']='Служебное знание'
    with pytest.raises(ValueError,match='M6_FRAGMENT_QUOTE_MISMATCH'):
        canonicalize(extra,frozen)


@pytest.mark.parametrize('kind,phrase,source_quote,complete',[
    ('fragment','справка','справка',False),
    ('paraphrase','Подтверждена проверка.','Закрытая справка',False),
    ('document','Закрытая справка','Закрытая справка',True),
])
def test_structured_transfer_records_only_actual_addressed_content(kind,phrase,source_quote,complete):
    frozen=source()
    frozen['prompts']=passport.prompts('2.5.0')
    rule={'mode':'transfer','actors':['participant','peer'],'materials':['M01'],
          'addressed':True,'allows_paraphrase':True}
    frozen['as_structure']['events']['share']=rule
    frozen['spec']['body']['events'].append({'ID':'share'})
    generated=compiled_as.assemble(frozen,content())
    h=[{'id':'material','kind':'material','sequence_no':1,'author':'system','recipients':['participant'],
        'payload':{'material_id':'M01','text':'Закрытая справка'}},
       {'id':'turn','kind':'turn','sequence_no':2,'author':'participant','recipients':['peer'],'text':phrase}]
    situation={'situation_id':'case','state':'active','input_json':frozen,'generated_json':generated}
    job={'action_id':'a','payload':{'phase':'after_submission','recipients':['peer']}}
    proposal={'intent':'continue','actions':[{'rule_id':'share','basis':[{'history_id':'turn','quote':phrase}],
                'transfers':[{'material_id':'M01','kind':kind,'source_quote':source_quote,'turn_quote':phrase}]}]}
    with patch.object(storage,'history',return_value=h), patch.object(storage,'event') as event,          patch.object(runtime,'deliver_fragment') as fragment, patch.object(runtime,'deliver') as document,          patch.object(runtime,'visible_history',return_value=[]), patch.object(runtime,'close_case') as close,          patch.object(runtime,'advance'):
        compiled_dialogue.apply(Mock(),{},situation,job,proposal,None,Mock())
        assert event.call_args.kwargs['recipients']==['peer']
        close.assert_called_once()
        if complete:
            document.assert_called_once()
            assert not fragment.called
        else:
            assert fragment.call_args.args[3:5]==(phrase,['peer'])
            assert not document.called

    forged=proposal['actions'][0]['transfers'][0]
    forged['turn_quote'] = 'Другой текст'
    with patch.object(storage,'history',return_value=h), pytest.raises(ValueError,match='AS_COMPILED_TRANSFER_UNGROUNDED'):
        compiled_dialogue.apply(Mock(),{},situation,job,proposal,None,Mock())


@pytest.mark.parametrize('delivered,template',[(False,'transfer_unconfirmed'),(True,'transfer_confirmed')])
def test_character_delivery_status_is_rendered_from_an_audience_scoped_receipt(delivered,template):
    frozen=source()
    situation={'situation_id':'case','state':'active','input_json':frozen}
    job={'id':'work','action_id':'a','payload':{'actor':'peer','recipients':['participant','peer'],
         'responded':[],'remaining':[],'trigger_sequence':1,'original_recipients':['peer'],
         'replies':{'peer':{'rule':'clarify','mode':'reply','delivery_status_rule':'share'}}}}
    receipts=[{'kind':'event','author':'participant','recipients':['peer' if delivered else 'other'],
              'payload':{'id':'share','mode':'transfer'}}]
    with patch.object(storage,'history',return_value=receipts), patch.object(runtime,'visible_history',return_value=[]),          patch.object(runtime,'visible_items',return_value={}), patch.object(storage,'event') as event,          patch.object(storage,'enqueue'):
        compiled_dialogue.save_character(Mock(),{},situation,job,{'text':'Уже отправил.', 'refs':[]},None)
        assert event.call_args_list[0].kwargs['text']==frozen['prompts']['texts']['requests.json'][template]


def test_after_responses_ignores_reply_proposal_but_checks_actual_delivery_evidence():
    frozen=source()
    turn={'id':'turn','kind':'turn','sequence_no':1,'author':'participant',
          'recipients':['peer'],'text':'Можно получить справку?'}
    situation={'situation_id':'case','state':'active','input_json':frozen,
               'generated_json':compiled_as.assemble(frozen,content())}
    job={'action_id':'a','payload':{'phase':'after_responses','recipients':['peer'],'responded':['peer']}}
    bad={'history_id':'turn','quote':'Придуманное пояснение'}
    reply={'rule_id':'clarify','basis':[bad]}
    deliver={'rule_id':'give','basis':[bad]}
    finish=Mock()
    with patch.object(storage,'history',return_value=[turn]), patch.object(storage,'enqueue') as queued, \
         patch.object(runtime,'deliver') as delivery:
        compiled_dialogue.apply(Mock(),{},situation,job,{'intent':'continue','actions':[reply]},None,finish)
        assert not queued.called and not delivery.called
        finish.assert_called_once()
        with pytest.raises(ValueError,match='AS_DECISION_QUOTE_NOT_FOUND'):
            compiled_dialogue.apply(Mock(),{},situation,job,{'intent':'continue','actions':[reply,deliver]},None,finish)
        assert not delivery.called


def test_wire_projection_requires_an_exact_unique_schema_echo():
    from pydantic import ValidationError
    from Api.assessment.m6_result import EpisodeWireResult
    from Api.assessment.wire_projection import remove_redundant_fields

    raw = {'outcome':'level','level':'L0','opportunity':{'status':'present','basis':'Открытие','history_ids':['a']},
           'fragments':[],'rationale':'Действие отсутствует',
           'action_proof':{'manifestation':'absent_in_complete_episode','object_identified':False}}
    value = {**raw,'object_identified':False}
    assert remove_redundant_fields(value,EpisodeWireResult)==(
        raw,[{'path':['object_identified'],'reason':'redundant_schema_echo'}])
    assert 'object_identified' in value
    for invalid in ({**value,'object_identified':True},{**value,'object_identified':0},
                    {**raw,'arbitrary':False},{k:v for k,v in raw.items() if k!='fragments'}):
        with pytest.raises(ValidationError):
            remove_redundant_fields(invalid,EpisodeWireResult)


def test_span_transfer_preflight_retains_independent_reply_and_uses_actual_audience():
    frozen=source()
    frozen['as_structure']['events']['share']={'mode':'transfer','actors':['participant','peer'],
        'materials':['M01'],'addressed':True}
    frozen['spec']['body']['events'].append({'ID':'share'})
    generated=compiled_as.assemble(frozen,content())
    h=[{'id':'material','kind':'material','sequence_no':1,'author':'system','recipients':['participant'],
        'payload':{'material_id':'M01','text':'Закрытая справка'}},
       {'id':'hidden','kind':'material','sequence_no':2,'author':'system','recipients':['other'],
        'payload':{'material_id':'M01','text':'Неизвестный материал'}},
       {'id':'turn','kind':'turn','sequence_no':3,'author':'participant','recipients':['peer'],
        'text':'Справка: Закрытая справка. Можно пояснить?'}]
    state={'situation_id':'case','state':'active','input_json':frozen,'generated_json':generated}
    job={'action_id':'a','payload':{'phase':'after_participant','recipients':['peer']}}
    reply={'rule_id':'clarify','basis':[{'history_id':'turn','quote':'Можно пояснить?'}]}
    bad={'rule_id':'share','transfers':[{'kind':'fragment','source_id':'M01:1','start':0,'end':6}]}
    with patch.object(storage,'history',return_value=h), patch.object(storage,'event'), \
         patch.object(runtime,'deliver_fragment') as fragment, patch.object(runtime,'visible_history',return_value=[]), \
         patch.object(storage,'enqueue') as queued:
        with pytest.raises(compiled_dialogue.TransferIssue) as err:
            compiled_dialogue.apply(Mock(),{},state,job,{'intent':'continue','actions':[bad,reply]},None,Mock())
        assert not queued.called and not fragment.called
        retry={**job,'payload':{**job['payload'],'transfer_repair':err.value.repair}}
        offer=compiled_dialogue.context(frozen,state,h,retry['payload'])
        assert list(offer['allowed_actions'])==['share']
        assert list(offer['allowed_actions']['share']['transfer_sources'])==['M01:0']
        with pytest.raises(ValueError,match='AS_COMPILED_TRANSFER_REPAIR_SCOPE_CHANGED'):
            compiled_dialogue.apply(Mock(),{},state,retry,{'intent':'continue','actions':[]},None,Mock())
        fixed={'rule_id':'share','transfers':[{'kind':'fragment','source_id':'M01:0','start':9,'end':16}]}
        compiled_dialogue.apply(Mock(),{},state,retry,{'intent':'continue','actions':[fixed]},None,Mock())
        assert fragment.call_args.args[3:5]==('справка',['peer'])
        assert queued.call_args.kwargs['payload']['replies']['peer']['rule']=='clarify'


@pytest.mark.parametrize('transfer,allowed',[
    ({'kind':'fragment','fragment_id':'M01:0@0:16'},True),
    ({'kind':'document','source_id':'M01:0'},True),
    ({'kind':'fragment','fragment_id':'M01:1@0:16'},False),
    ({'kind':'fragment','source_id':'M01:0','start':True,'end':16},False),
    ({'kind':'fragment','source_id':'M01:0','start':0,'end':100},False),
    ({'kind':'fragment','source_id':'M01:0','turn_quote':'Неточная цитата'},False),
    ({'kind':'fragment','fragment_id':'M01:0@0:16','recipients':['other']},False),
    ({'kind':'paraphrase','source_id':'M01:0','source_quote':'Закрытая справка','turn_quote':'Изложение'},False),
])
def test_span_protocol_rejects_unsupported_forms(transfer,allowed):
    source_text='Закрытая справка'
    turn=f'{source_text}. Изложение'
    catalog=compiled_dialogue._source_catalog({'M01':[{'text':source_text}]},['M01'],turn)
    action={'rule_id':'share','transfers':[transfer]}
    if allowed:
        assert compiled_dialogue._resolve_transfer_refs(action,{},catalog,turn)['transfers'][0]['turn_quote']==source_text
    else:
        with pytest.raises(compiled_dialogue.TransferIssue):
            compiled_dialogue._resolve_transfer_refs(action,{},catalog,turn)


def test_paraphrase_accepts_a_material_reference_only_when_the_visible_source_is_unambiguous():
    rule={'allows_paraphrase':True}
    turn='Передаю уточнённый срок.'
    catalog=compiled_dialogue._source_catalog({'M04':[{'text':'Изменён срок ответа.'}]},['M04'],turn)
    action={'rule_id':'share','transfers':[{'kind':'paraphrase','source_id':'M04',
            'source_quote':'Изменён срок ответа.','turn_quote':turn}]}
    assert compiled_dialogue._resolve_transfer_refs(action,rule,catalog,turn)['transfers'][0]['turn_quote']==turn
    catalog['M04:1']={**catalog['M04:0'],'text':'Другой исходный текст.'}
    with pytest.raises(compiled_dialogue.TransferIssue):
        compiled_dialogue._resolve_transfer_refs(action,rule,catalog,turn)


def test_json_duplicate_keys_require_identical_scalar_value_and_type():
    from Api.assessment.wire_projection import collapse_identical_json_keys
    assert collapse_identical_json_keys('{"a":[{"level":"L1","level":"L1"}]}')==(
        {'a':[{'level':'L1'}]},[{'path':['a',0,'level'],'reason':'identical_json_key'}])
    for body in ('{"level":"L1","level":null}','{"a":1,"a":true}','{"a":{},"a":{}}'):
        with pytest.raises(ValueError,match='AS_DUPLICATE_JSON_FIELD'):
            collapse_identical_json_keys(body)


def test_same_reply_rule_with_two_exact_bases_is_executed_once():
    frozen=source()
    turn={'id':'turn','kind':'turn','sequence_no':1,'author':'participant',
          'recipients':['peer'],'text':'Поясните справку и назовите срок.'}
    state={'situation_id':'case','state':'active','input_json':frozen,'generated_json':compiled_as.assemble(frozen,content())}
    job={'action_id':'a','payload':{'phase':'after_participant','recipients':['peer']}}
    replies=[{'rule_id':'clarify','basis':[{'history_id':'turn','quote':phrase}]}
             for phrase in ('Поясните справку','назовите срок')]
    with patch.object(storage,'history',return_value=[turn]),patch.object(storage,'enqueue') as queued:
        compiled_dialogue.apply(Mock(),{},state,job,{'intent':'continue','actions':replies},None,Mock())
        queued.assert_called_once()
        replies[1]['basis'][0]['quote']='Служебное знание'
        with pytest.raises(ValueError,match='AS_DECISION_QUOTE_NOT_FOUND'):
            compiled_dialogue.apply(Mock(),{},state,job,{'intent':'continue','actions':replies},None,Mock())
        queued.assert_called_once()
