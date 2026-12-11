"""М6.3: один ответ пары, фактическое авторство и дословные цитаты."""
from copy import deepcopy
import json
from uuid import uuid4
import pytest
from Api.assessment import m6_input,m6_result
from Api.assessment.validation import decode_json


def source():
    opened,turn,actor = [str(uuid4()) for _ in range(3)]
    return {'target':{'indicator_id':'K1.I01','m2_version':'v1.1'},'as':{'recording':{'history':[
        {'id':opened,'kind':'material','author':'system','sequence_no':1,'text':None},
        {'id':turn,'kind':'turn','author':'participant','sequence_no':2,'text':'Это гипотеза. Нужна проверка.'},
        {'id':actor,'kind':'turn','author':'C1','sequence_no':3,'text':'Это гипотеза. Нужна проверка.'}]}}}


def answer(value,*,outcome='level',level='L2',opportunity='present',quoted=True):
    history=value['as']['recording']['history'];turn=history[1]
    return {'indicator_id':'K1.I01','m2_version':'v1.1','outcome':outcome,'level':level,
        'opportunity':{'status':opportunity,'basis':'Синтетическое основание','history_ids':[history[0]['id']]},
        'fragments':[{'turn_id':turn['id'],'start':0,'end':13,'quote':'Это гипотеза.'}] if quoted else [],
        'rationale':'Синтетическое обоснование по критерию.'}

@pytest.mark.parametrize('outcome,level,opportunity,quoted',[
    ('level','L0','present',False),('level','L0','present',True),('level','L1','present',True),
    ('level','L2','present',True),('level','L3','present',True),
    ('no_opportunity',None,'absent',False),('insufficient_data',None,'unknown',True)])
def test_m6_semantic_outcomes(outcome,level,opportunity,quoted):
    value=source();result=answer(value,outcome=outcome,level=level,opportunity=opportunity,quoted=quoted)
    assert m6_result.validate(result,value)==result

@pytest.mark.parametrize('mutation,code',[
    (lambda x,s:x['fragments'][0].update(quote='пересказ'),'QUOTE_MISMATCH'),
    (lambda x,s:x['fragments'][0].update(turn_id=s['as']['recording']['history'][2]['id']),'NOT_PARTICIPANT'),
    (lambda x,s:x['fragments'][0].update(turn_id=str(uuid4())),'NOT_PARTICIPANT'),
    (lambda x,s:x.update(m2_version='wrong'),'IDENTITY'),
    (lambda x,s:x.update(indicator_id='K4.I01'),'IDENTITY'),
    (lambda x,s:x.update(fragments=[]),'REQUIRES_FRAGMENTS'),
    (lambda x,s:x['opportunity'].update(status='absent'),'REQUIRES_OPPORTUNITY'),
    (lambda x,s:x['opportunity'].update(history_ids=['foreign']),'REFERENCE_INVALID'),
])
def test_invalid_facts_are_technical_errors(mutation,code):
    value=source();result=answer(value);mutation(result,value)
    with pytest.raises(ValueError,match=code):m6_result.validate(result,value)


def test_empty_l0_requires_actual_episode_and_technical_loss_is_never_an_outcome():
    value=source();result=answer(value,level='L0',quoted=False);result['opportunity']['history_ids']=[]
    with pytest.raises(ValueError,match='EMPTY_L0_REQUIRES_EPISODE'):m6_result.validate(result,value)
    result=answer(value,outcome='technical_failure',level=None,quoted=False)
    with pytest.raises(ValueError,match='INCOMPLETE'):m6_result.validate(result,value)


def test_prompt_integrity_and_frozen_execution(monkeypatch,tmp_path):
    package=m6_input.prompt_package()
    frozen={'schema_version':1,'assessment_id':'synthetic','as':{},'context':{},'target':{},'criterion':{},'mechanism':package}
    expected=m6_input.messages(frozen)
    monkeypatch.setattr(m6_input,'PACKAGE',tmp_path)
    assert m6_input.messages(frozen)==expected
    assert 'Evidence Pattern' in expected[0]['content']
    assert 'source-m6-v1.9.txt' in package['files']


def test_duplicate_json_keys_are_rejected():
    with pytest.raises(ValueError):decode_json('{"level":"L0","level":"L3"}')


def test_criteria_resolver_uses_programs_own_published_construct_and_checks_actual_versions():
    from Api.assessment_configuration import definition_checksum
    definition={'competencies':[{'id':'K1','skills':[{'id':'K1.1','components':[{'id':'K1.C01','indicators':[
        {'id':'K1.I01','name':'Подтверждённый собственный критерий STUD','evidence_pattern':'Собственный Evidence Pattern',
         'levels':{key:'Собственное описание '+key for key in ('L0','L1','L2','L3')}}]}]}]}]}
    published={'definition_checksum':'program-hash','source_refs_json':{'methodology_version_id':8},
        'methodology_version_id':8,'configuration_status':'published','definition_json':definition,
        'checksum':definition_checksum(definition),'status':'published','publication_id':9,
        'source_artifact_checksum':'a'*64,'source_manifest_json':{'artifact':{'sha256':'a'*64},
            'sources':[{'id':'M2.K1.matrix','version':'9.0','sha256':'b'*64}]},'decision_basis':'Synthetic confirmed own construct'}
    class Connection:
        def execute(self,*args):return self
        def fetchall(self):return [published]
    row={'program_definition_id':4,'program_checksum':'program-hash','plan_json':{'catalog':{'m2_checksum':'a'*64}}}
    resolved=m6_input.resolve_criteria(Connection(),row)['K1.I01']
    assert resolved['name']=='Подтверждённый собственный критерий STUD'
    assert resolved['m2_version']=='v9.0' and resolved['levels']['L2']=='Собственное описание L2'
    target={'indicator_id':'K1.I01','m2_version':'v9.0','skill_id':'K1.1','component_id':'K1.C01',
            'target_json':{'scenario_locations':['M01'],'observation_condition':'Синтетическое условие','observable_action':'Синтетическое действие'}}
    assert m6_input.target_contract(target,resolved)['m2_version']=='v9.0'
    with pytest.raises(ValueError,match='CRITERION_MISMATCH'):
        m6_input.target_contract({**target,'m2_version':'v1.1'},resolved)
    published['checksum']='wrong'
    with pytest.raises(ValueError,match='CHECKSUM_MISMATCH'):m6_input.resolve_criteria(Connection(),row)


def test_lost_recording_sequence_is_technical_not_zero_fragments():
    sid=str(uuid4())
    final={'situation_id':sid,'generated':{'body':{},'items':{}},'history':[
        {'id':str(uuid4()),'sequence_no':1,'kind':'opened','situation_id':sid},
        {'id':str(uuid4()),'sequence_no':3,'kind':'closed','situation_id':sid}]}
    with pytest.raises(ValueError,match='M6_RECORDING_INCOMPLETE'):m6_input.recording(final,[])


def test_unique_exact_quote_offsets_are_mechanical_and_audited():
    value=source();result=answer(value);result['fragments'][0].update(start=2,end=900)
    original=deepcopy(result)
    aligned,audit=m6_result.align_fragments(result,value)
    assert result==original
    assert m6_result.validate(aligned,value)==answer(value)
    assert audit==[{'fragment_index':0,'turn_id':result['fragments'][0]['turn_id'],
        'strategy':'unique_exact_quote','provider_start':2,'provider_end':900,'start':0,'end':13}]
    assert m6_result.align_fragments(aligned,value)==(aligned,[])


def test_ambiguous_or_foreign_quote_cannot_be_aligned():
    value=source();result=answer(value);result['fragments'][0].update(start=2,end=900)
    value['as']['recording']['history'][1]['text']+=' Это гипотеза.'
    with pytest.raises(ValueError,match='QUOTE_MISMATCH'):m6_result.align_fragments(result,value)
    result['fragments'][0]['quote']='Чужой текст'
    with pytest.raises(ValueError,match='QUOTE_MISMATCH'):m6_result.align_fragments(result,value)
    result['fragments'][0].update(turn_id=value['as']['recording']['history'][2]['id'],quote='Это гипотеза.')
    aligned,audit=m6_result.align_fragments(result,value)
    assert audit==[]
    with pytest.raises(ValueError,match='NOT_PARTICIPANT'):m6_result.validate(aligned,value)
