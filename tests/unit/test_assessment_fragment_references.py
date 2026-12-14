import pytest

from Api.assessment import compiled_as, m6_fragments, m6_input, m6_result
from Api.m8_descriptive_report import _expand_wire


def episode():
    return {'schema_version':2,'mechanism':m6_input.prompt_package('3.8.0'),
            'target':{'indicator_id':'K4.I03','m2_version':'v1.0'},
            'as':{'recording':{'opening_delivery':{'unconfirmed_material_ids':[]},'history':[
                {'sequence_no':1,'id':'person-1','kind':'turn','author':'participant',
                 'text':'Проверил: условие A.\n1. Смешано с B.\n2. Сверил — вывод.'},
                {'sequence_no':2,'id':'other','kind':'turn','author':'reviewer','text':'Чужая проверка.'},
                {'sequence_no':3,'id':'person-2','kind':'turn','author':'participant','text':'Проверил: условие A.'},
            ]}}}


def response(fragments, *, outcome='level', level='L2', manifestation='performed', object_identified=True):
    return {'outcome':outcome,'level':level,'opportunity':{'status':'present','basis':'Была возможность','history_ids':['person-1']},
            'fragments':fragments,'rationale':'Обоснование',
            'action_proof':{'manifestation':manifestation,'object_identified':object_identified}}


def test_m6_range_and_multiline_references_preserve_unicode_order_and_repeated_text():
    source=episode()
    _,offered=m6_fragments.catalog(source)
    assert [row['turn_id'] for row in offered]==['person-1','person-2']
    refs=[{'fragment_id':'T3.f1'}, {'fragment_id':'T1.w7','last_fragment_id':'T1.w9'},
          {'fragment_id':'T1.f1'}]
    value=m6_result.canonicalize(response(refs),source)
    fragments=value['fragments']
    assert [f['turn_id'] for f in fragments]==['person-1','person-1','person-2']
    assert fragments[0]['quote']==fragments[2]['quote']=='Проверил: условие A.'
    actual=source['as']['recording']['history'][0]['text']
    assert fragments[1]['quote']==actual[fragments[1]['start']:fragments[1]['end']]
    assert 'Смешано' in fragments[1]['quote']


@pytest.mark.parametrize('bad', [
    {'fragment_id':'T2.f1'},
    {'fragment_id':'T1.w7','last_fragment_id':'T3.w1'},
    {'fragment_id':'T1.w7','last_fragment_id':'T1.w1'},
    {'fragment_id':'T1.f1','last_fragment_id':'T1.f2'},
])
def test_m6_denies_foreign_invented_and_cross_turn_ranges(bad):
    with pytest.raises(ValueError,match='M6_FRAGMENT_REFERENCE_INVALID'):
        m6_result.canonicalize(response([bad]),episode())


def test_m6_absence_and_insufficiency_keep_different_evidence_rules():
    s=episode()
    absent=response([],level='L0',manifestation='absent_in_complete_episode',object_identified=False)
    assert m6_result.canonicalize(absent,s)['fragments']==[]
    uncertain=response([{'fragment_id':'T1.f1'}],outcome='insufficient_data',level=None,manifestation='partial')
    assert m6_result.canonicalize(uncertain,s)['outcome']=='insufficient_data'
    uncertain['fragments']=[]
    with pytest.raises(ValueError,match='M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS'):
        m6_result.canonicalize(uncertain,s)


def test_opening_protection_uses_exact_full_copy_and_keeps_unaffected_content():
    hidden='Протокол поздней проверки содержит восемь независимых строк с новыми результатами.'
    source={'spec':{'body':{'opening':{'order':['P00']}}}}
    value={'scene':'Рабочий разговор','assignment':'Подготовить вывод',
           'materials':{'P00':'Уточните состояние '+hidden,'M06':hidden}}
    with pytest.raises(compiled_as.PrematureDisclosure) as error:
        compiled_as.guard_initial_text(source,value)
    assert error.value.details['protected_copy']==[{'container':'materials','field':'P00','protected_material_id':'M06'}]
    assert error.value.retained['materials']=={'M06':hidden}
    corrected={**value,'materials':{**value['materials'],'P00':'О протоколе можно спросить позднее'}}
    compiled_as.guard_initial_text(source,corrected)


def test_m8_resolves_source_quote_instead_of_authoring_advice():
    quote='Рекомендую выделить ограничение.'
    base={'skill_ids':['s'],'basis_refs':['b'],'context_refs':[],'limitation_refs':[]}
    wire={'claims':[{**base,'kind':'quote','source_ref':'q'},
                    {**base,'kind':'observation','text':'Участник выделил ограничение.'}],
          'summary_claim_indexes':[1]}
    allowed={'skills':{'s'},'basis':{'b'},'basis_skills':{'b':'s'},'quotes':{quote:{('b','s')}},
             'limitations':set(),'context':set()}
    output=_expand_wire(wire,{'q':quote},{},allowed)
    assert output['claims'][0]['text']==quote and output['summary']==['Участник выделил ограничение.']
    wire['claims'][1]['text']=quote
    with pytest.raises(ValueError,match='M8_DESCRIPTION_TEXT_FORBIDDEN'):
        _expand_wire(wire,{'q':quote},{},allowed)
    wire['claims'][1]['text']='Участник выделил ограничение.'
    wire['summary_claim_indexes']=[0]
    with pytest.raises(ValueError,match='M8_DESCRIPTION_SUMMARY_INVALID'):
        _expand_wire(wire,{'q':quote},{},allowed)


def test_m6_single_decision_projects_level_and_outcome_separately():
    source=episode()
    source['mechanism']=m6_input.prompt_package('3.8.1')
    data=response([{'fragment_id':'T1.f1'}])
    data.pop('outcome')
    data.pop('level')
    data['decision']='L2'
    value=m6_result.canonicalize(data,source)
    assert (value['outcome'],value['level'])==('level','L2')
    data['decision']='insufficient_data'
    data['action_proof']['manifestation']='partial'
    value=m6_result.canonicalize(data,source)
    assert (value['outcome'],value['level'])==('insufficient_data',None)
    with pytest.raises(ValueError):
        m6_result.canonicalize({**data,'level':'L2'},source)


def test_m6_mixed_range_uses_only_exact_boundaries_of_same_turn():
    s=episode()
    s['mechanism']=m6_input.prompt_package('3.8.2')
    wire=response([{'fragment_id':'T1.f1','last_fragment_id':'T1.w8'}])
    wire.pop('outcome')
    wire.pop('level')
    wire['decision']='L2'
    value=m6_result.canonicalize(wire,s)
    assert value['fragments'][0]['quote']=='Проверил: условие A.\n1. Смешано'
    wire['fragments'][0]['last_fragment_id']='T3.w1'
    with pytest.raises(ValueError,match='M6_FRAGMENT_REFERENCE_INVALID'):
        m6_result.canonicalize(wire,s)


def test_m6_wire_recovery_preserves_only_an_unambiguous_final_property():
    import json
    from Api.assessment import m6

    source = episode()
    source['mechanism'] = m6_input.prompt_package('3.8.3')
    body = response([{'fragment_id': 'T1.f1'}])
    body['decision'] = body.pop('level')
    del body['outcome']
    action = body.pop('action_proof')
    head = json.dumps(body)
    detached = ',' + json.dumps({'action_proof': action})[1:]
    audit = []
    actual, _ = m6.decode_result({'content': head + detached}, source, wire_audit=audit)
    canonical, _ = m6.decode_result({'content': json.dumps({**body, 'action_proof': action})}, source)
    assert actual == canonical
    assert audit[-1]['kind'] == 'reattached_final_property'
    for invalid in (
        head + ',"decision":"L3"}',
        head + ',"decision":"L2"}',
        head + detached + '}',
        head + '\n {"action_proof":{}}',
        head + ',"action_proof":null,"other":true}',
        head + ',"action_proof":{',
        head + detached.replace('"performed"', '"intention"'),
    ):
        with pytest.raises(ValueError):
            m6.decode_result({'content': invalid}, source)
