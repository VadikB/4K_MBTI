import copy
import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from tests.legacy_execution.legacy_m6_evidence import validate_analysis
from Api.assessment_configuration import definition_checksum

pytestmark=pytest.mark.unit


def material():
    return {'turns':[{'turn_id':'t1','speaker_type':'assessee','sequence_no':1,'content':'Да 🙂 нет'}],
            'events':[], 'materials':[], 'indicator_targets':[{'indicator_id':'K1.I01','m2_version':'v1.1'}],
            'criteria':[{'id':'K1.I01','m2_version':'v1.1','function':'f','product':'p',
                         'evidence_pattern':'e','boundary':'b'}]}


def output(empty=False):
    return {'schema_version':1,
        'fragments':[] if empty else [{'id':'f1','turn_id':'t1','start':3,'end':4,'quote':'🙂'}],
        'signals':[] if empty else [{'id':'s1','fragment_id':'f1','observation':'synthetic','form_description':'synthetic','context_refs':[]}],
        'evidence':[] if empty else [{'id':'e1','indicator_id':'K1.I01','m2_version':'v1.1','type':'Simple','interpretation':'synthetic',
            'bs_ids':['s1'],'fragment_ids':['f1'],'attribution':{'function':'f','product':'p','evidence_pattern':'e','boundaries':'b'},
            'context_refs':[],'limitations':[],'ordered_turn_ids':['t1']}],
        'bundles':[{'indicator_id':'K1.I01','evidence_ids':[] if empty else ['e1'],
            'opportunity_basis':'synthetic fixture, not approved GC','context_refs':[],'limitations':[],'contradictions':[]}],
        'attribution_notes':[]}


@pytest.mark.parametrize('empty',[False,True])
def test_chain_and_empty_bundle(empty):
    assert validate_analysis(output(empty),material())['bundles'][0]['evidence_ids']==([] if empty else ['e1'])




@pytest.mark.parametrize('mutation',[
    lambda x:x['fragments'][0].update(quote='bad'),
    lambda x:x['fragments'][0].update(end=99),
    lambda x:x['signals'][0].update(fragment_id='unknown'),
    lambda x:x['evidence'][0].update(indicator_id='K2.I01'),
    lambda x:x['evidence'][0].update(m2_version='v9'),
    lambda x:x['evidence'][0].update(type='Composite'),
    lambda x:x['bundles'][0].update(evidence_ids=[]),
    lambda x:x.update(level='L0'),
    lambda x:x['signals'][0].update(context_refs=[{'kind':'event','id':'missing','meaning':'bad'}]),
])
def test_invalid_chain_rejected(mutation):
    value=output(); mutation(value)
    with pytest.raises((ValueError,ValidationError)): validate_analysis(value,material())


def test_system_turn_cannot_be_fragment():
    value=material();value['turns'][0]['speaker_type']='system'
    with pytest.raises(ValueError,match='AUTHOR'): validate_analysis(output(),value)


def test_attribution_must_equal_frozen_m2_criterion():
    result = output()
    result['evidence'][0]['attribution']['function'] = 'invented'
    with pytest.raises(ValueError, match='M6_ATTRIBUTION_MISMATCH'):
        validate_analysis(result, material())


@pytest.mark.parametrize('kind,record', [
    ('turn', {'turn_id':'t2','speaker_type':'assessee','sequence_no':2,'content':'later'}),
    ('event', {'event_id':'e2','sequence_no':2}),
    ('material', {'material_id':'m2','available_sequence':2}),
])
def test_signal_cannot_reference_future_context(kind, record):
    value = material()
    collection = {'turn':'turns', 'event':'events', 'material':'materials'}[kind]
    value[collection].append(record)
    result = output()
    ref_id = next(v for k, v in record.items() if k.endswith('_id'))
    result['signals'][0]['context_refs'] = [{'kind':kind, 'id':ref_id, 'meaning':'future'}]
    with pytest.raises(ValueError, match='M6_CONTEXT_FUTURE'):
        validate_analysis(result, value)


































def quote_candidate(quote, *, turn_id='t1'):
    return {
        **output(), 'schema_version': 2,
        'fragments': [{'id': 'f1', 'turn_id': turn_id, 'quote': quote}],
    }


class RecordedQuotes:
    enabled = True

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def chat(self, messages, **kwargs):
        self.calls.append(messages)
        return json.dumps(next(self.responses), ensure_ascii=False)




@pytest.fixture(params=[False, True], ids=['unlinked-signal', 'mixed-composite'])
def authorship_retry(request):
    source = material()
    source['turns'][0]['sequence_no'] = 2
    source['turns'].insert(0, {'turn_id': 'dasha', 'speaker_type': 'character', 'sequence_no': 1,
                              'content': 'Помогу оформить слайд.'})
    corrected = {**quote_candidate('🙂'), 'schema_version': 3, 'repair_notes': []}
    evidence, = corrected['evidence']
    del evidence['attribution']
    evidence['context_refs'] = [{'kind': 'turn', 'id': 'dasha', 'meaning': 'Предшествующая реплика Даши'}]
    invalid = copy.deepcopy(corrected)
    invalid['fragments'].append({'id': 'f-dasha', 'turn_id': 'dasha', 'quote': 'Помогу оформить слайд.'})
    invalid['signals'].append({'id': 's-dasha', 'fragment_id': 'f-dasha', 'observation': 'Предлагает помощь',
                               'form_description': 'Реплика', 'context_refs': []})
    if request.param:
        invalid['evidence'][0].update(type='Composite', bs_ids=['s1', 's-dasha'],
                                      fragment_ids=['f1', 'f-dasha'], ordered_turn_ids=['dasha', 't1'],
                                      composite_basis='Две последовательные реплики о работе над слайдом.')
    return source, invalid, corrected
