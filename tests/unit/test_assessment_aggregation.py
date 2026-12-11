from copy import deepcopy
import pytest
from Api.assessment.aggregation import calculate,load_package

H=[{'skill_id':'S','components':[{'component_id':'C1','indicator_ids':['I1','I2']},
                              {'component_id':'C2','indicator_ids':['I3']}]}]

def observation(i,level,n,outcome='level'):
    return {'indicator_id':i,'assessment_situation_id':str(n),'revision_id':str(n),
            'level':level,'outcome':outcome,'opportunity':'absent' if outcome=='no_opportunity' else 'present'}

def calc(rows):return calculate(hierarchy=H,observations=rows,planned_indicator_ids=['I1','I2','I3'],composition_version='fixture',package=load_package())

def test_equal_observations_then_equal_components_not_flat_indicators():
    value=calc([observation('I1','L0',1),observation('I1','L3',2),observation('I2','L3',3),observation('I3','L0',4)])
    assert value['indicator_contributions'][0]['score']=={'value':1.5,'numerator':3,'denominator':2}
    assert value['skill_outcomes'][0]['score']=={'value':1.125,'numerator':9,'denominator':8}
    assert value['skill_outcomes'][0]['outcome']=='full_score'
    assert value['coverage']['cycle_plan']['indicator_assessments']['numerator']==3


def test_non_numeric_preserved_and_missing_component_not_zero():
    rows=[observation('I1','L0',1),observation('I1','L3',2),observation('I2','L3',3),
          observation('I1',None,4,'no_opportunity'),observation('I3',None,5,'insufficient_data')]
    value=calc(rows)
    assert value['skill_outcomes'][0]['score']['numerator']==9
    assert value['skill_outcomes'][0]['score']['denominator']==4
    assert value['skill_outcomes'][0]['outcome']=='partial_score'
    assert len(value['non_numeric_observations'])==2
    assert value['coverage']['cycle_plan']['admissible_contributions']['ratio']==2/3


def test_zero_is_result_but_no_level_is_not_a_zero_score():
    zero=calc([observation(i,'L0',n) for n,i in enumerate(['I1','I2','I3'])])
    assert zero['skill_outcomes'][0]['score']['value']==0
    missing=calc([observation('I1',None,1,'no_opportunity')])
    assert 'score' not in missing['skill_outcomes'][0] and missing['skill_outcomes'][0]['outcome']=='no_result'
    assert missing['coverage']['cycle_plan']['admissible_contributions']['denominator']==3


def test_duplicates_unknown_targets_and_technical_results_rejected():
    row=observation('I1','L1',1)
    for rows in ([row,row],[observation('wrong','L1',1)],[observation('I1',None,1,'technical_failure')]):
        with pytest.raises(ValueError):calc(rows)


def test_package_integrity_and_frozen_copy(tmp_path):
    from Api.assessment.aggregation import PACKAGE
    import shutil
    shutil.copytree(PACKAGE,tmp_path/'package');package=load_package(tmp_path/'package');frozen=deepcopy(package)
    (tmp_path/'package'/'rules.json').write_text('{}')
    with pytest.raises(ValueError,match='CHECKSUM'):load_package(tmp_path/'package')
    assert frozen['rules']['owner_decision']['date']=='2026-12-11'
    assert frozen['rules']['level_values']['L0']==0


def test_exact_repeating_fraction_is_preserved():
    hierarchy=[{'skill_id':'S','components':[{'component_id':str(n),'indicator_ids':[f'I{n}']} for n in range(3)]}]
    result=calculate(hierarchy=hierarchy,observations=[observation('I0','L1',1),observation('I0','L3',2),
        observation('I1','L0',3),observation('I2','L1',4),observation('I2','L3',5)],
        planned_indicator_ids=['I0','I1','I2'],composition_version='fixture',package=load_package())
    assert result['skill_outcomes'][0]['score']=={'value':4/3,'numerator':4,'denominator':3}
