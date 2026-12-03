from copy import deepcopy
import json
from pathlib import Path
import pytest
from Api import m6_admission as admission
from Api.m6_admission_package import load_mechanism
from Api.m6_cycle_aggregation import calculate
from tests.m6_admission_fixture import RecordedAdmissionGateway


class Result:
    def __init__(self, row): self.row = row
    def fetchone(self): return self.row


class Connection:
    def __init__(self, required=1): self.required = required
    def execute(self, query, params):
        return Result({'observation_requirements_json':[
            {'indicator_id':'K1.I13','distinct_as_required':self.required}]} if self.required else None)


def observation(n, level='L1'):
    return {'indicator_id':'K1.I13','assessment_situation_id':f'as{n}','revision_id':f'r{n}',
            'outcome':level,'opportunity':'PRESENT'}


@pytest.fixture
def material_resolver(monkeypatch):
    fixture = json.loads(Path('tests/fixtures/m6_gc/v1/candidates/independent.json').read_text())
    def resolve(connection, *, cycle_id, observations):
        obs = observations[0]
        material = deepcopy(fixture['material']);material['as_id'] = obs['assessment_situation_id']
        return [{'revision_id':obs['revision_id'],'material':material,'evidence_analysis':fixture['draft_analysis'],
                 'bundle':next(x for x in fixture['draft_analysis']['bundles'] if x['indicator_id']==obs['indicator_id']),
                 'criterion':material['criteria'][0],'target':{'indicator_id':obs['indicator_id']}}]
    monkeypatch.setattr(admission, 'resolve', resolve)
    return resolve


def run(observations, gateway, required=1):
    version, decisions, limitations = admission.decide(Connection(required), cycle_id='cycle', observations=observations, gateway=gateway)
    assert version == admission.VERSION
    result = calculate(hierarchy=[{'skill_id':'K1.3','components':[{'component_id':'K1.C07','indicator_ids':['K1.I13']}]}],
        observations=observations,decisions=decisions,planned_indicator_ids=['K1.I13'],composition_version='v')
    return decisions[0], result


def test_variation_l1_l3_single_zero_and_plan_sufficiency(material_resolver):
    d, result = run([observation(1),observation(2,'L3')],RecordedAdmissionGateway(),2)
    assert d['numeric_admissible']
    assert result['indicator_contributions'][0]['score']['value']==2
    assert result['indicator_contributions'][0]['spread']==2
    d, result = run([observation(1,'L0')],RecordedAdmissionGateway())
    assert result['skill_outcomes'][0]['score']['value']==0
    for required in (2,None):
        d, result=run([observation(1)],RecordedAdmissionGateway(),required)
        assert d['interpretation_admissible'] and not d['numeric_admissible']
        assert result['skill_outcomes'][0]['outcome']=='result_without_score'


@pytest.mark.parametrize('joint',['NOT_COMPARABLE','INSUFFICIENT_MATERIAL'])
def test_no_mean_keeps_exact_individual_basis(material_resolver,joint):
    d,result=run([observation(1),observation(2,'L3')],RecordedAdmissionGateway(joint=joint))
    assert d['interpretable_revision_ids']==['r1','r2'] and not d['included_revision_ids']
    assert result['skill_outcomes'][0]['outcome']=='result_without_score'


def test_exclusion_changes_denominator_not_required_coverage(material_resolver):
    d,result=run([observation(1),observation(2,'L3')],RecordedAdmissionGateway(individual={'r2':'NOT_ADMITTED'}))
    assert d['included_revision_ids']==['r1'] and d['excluded_revision_ids']==['r2']
    assert result['indicator_contributions'][0]['score']['value']==1
    assert result['indicator_contributions'][0]['as_count']==1
    assert result['coverage']['cycle_plan']['admissible_contributions']['denominator']==1
    d,result=run([observation(1)],RecordedAdmissionGateway(individual='NOT_ADMITTED'))
    assert result['skill_outcomes'][0]['outcome']=='no_result'


def test_conditional_rejection_is_limited_to_its_saved_situation(material_resolver, monkeypatch):
    def resolve(*args, **kwargs):
        context, = material_resolver(*args, **kwargs)
        if context['revision_id'] == 'r1':
            context['m5_conditional_opportunity'] = {'indicator_id': 'K1.I13', 'status': 'NOT_ARISEN'}
        return [context]

    monkeypatch.setattr(admission, 'resolve', resolve)
    gateway = RecordedAdmissionGateway()
    decision, result = run([observation(1, 'L0'), observation(2, 'L3')], gateway)

    assert decision['individual'][0]['reason_code'] == 'M6_ADMISSION_OPPORTUNITY_NOT_ARISEN'
    assert decision['included_revision_ids'] == ['r2']
    assert decision['excluded_revision_ids'] == ['r1']
    assert decision['sufficiency']['distinct_as_count'] == 1
    assert [[item['revision_id'] for item in call['contexts']] for call in gateway.calls] == [['r2'], ['r2']]
    assert result['coverage']['cycle_plan']['opportunities']['included_ids'] == ['K1.I13']
    assert result['indicator_contributions'][0]['score']['value'] == 3


@pytest.mark.parametrize('stage',['individual','joint'])
def test_failure_not_ie_and_no_fallback(material_resolver,stage):
    d,result=run([observation(1)],RecordedAdmissionGateway(fail=stage))
    assert not d['numeric_admissible']
    assert (d['individual'][0] if stage=='individual' else d['joint'])['status']=='PROCESSING_FAILED'
    assert result['skill_outcomes'][0]['outcome']==('no_result' if stage=='individual' else 'result_without_score')


@pytest.mark.parametrize('stage',['individual','joint'])
@pytest.mark.parametrize('fault',['timeout','invalid_json','schema','foreign_ref'])
def test_processing_fault_matrix_is_technical_not_substantive(material_resolver,stage,fault):
    class Fault(RecordedAdmissionGateway):
        def chat(self,messages,**kwargs):
            value=json.loads(messages[1]['content'])
            if value['stage'] != stage:
                return super().chat(messages,**kwargs)
            if fault == 'timeout': raise TimeoutError('synthetic timeout')
            if fault == 'invalid_json': return '{'
            valid=json.loads(super().chat(messages,**kwargs))
            if fault == 'schema': valid.pop('status')
            else:
                if stage == 'individual': valid['revision_id']='foreign'
                else: valid['considered_revision_ids']=['foreign']
            return json.dumps(valid)
    decision,result=run([observation(1)],Fault())
    failed=decision['individual'][0] if stage=='individual' else decision['joint']
    assert failed['status']=='PROCESSING_FAILED'
    assert failed['reason_code'] not in {'NOT_ADMITTED','INSUFFICIENT_EVIDENCE'}
    assert result['skill_outcomes'][0]['outcome']==('no_result' if stage=='individual' else 'result_without_score')


def test_duplicate_same_as_is_not_new_observation(material_resolver):
    with pytest.raises(ValueError,match='AMBIGUOUS_REVISION'):
        run([observation(1),{**observation(1),'revision_id':'r2'}],RecordedAdmissionGateway())


def test_foreign_reference_and_missing_context_deny_admission(material_resolver,monkeypatch):
    class Bad(RecordedAdmissionGateway):
        def chat(self,*a,**kw):
            value=json.loads(super().chat(*a,**kw));value['normative_basis']['refs'][0]['id']='foreign'
            return json.dumps(value)
    d,_=run([observation(1)],Bad())
    assert d['individual'][0]['status']=='PROCESSING_FAILED'
    monkeypatch.setattr(admission,'resolve',lambda *a,**k:(_ for _ in ()).throw(ValueError('M6_ADMISSION_MATERIAL_SCOPE')))
    gateway=RecordedAdmissionGateway();d,_=run([observation(1)],gateway)
    assert d['individual'][0]['status']=='MATERIAL_INVALID' and not gateway.calls


def test_package_checksum_and_immutable_v1(tmp_path):
    from Api.m6_admission_package import PACKAGE
    for name in ('manifest.json','prompt.md'):
        (tmp_path/name).write_bytes((PACKAGE/name).read_bytes())
    (tmp_path/'prompt.md').write_text('tampered')
    with pytest.raises(ValueError,match='CHECKSUM'):
        load_mechanism(admission.VERSION,tmp_path)
    assert load_mechanism(admission.VERSION)['manifest']['status']=='draft'


def test_unresolved_ia_does_not_silently_shrink_joint_population(material_resolver):
    d,result=run([observation(1),observation(2,'L3')],
        RecordedAdmissionGateway(individual={'r2':'INSUFFICIENT_MATERIAL'}))
    assert d['interpretable_revision_ids']==['r1']
    assert d['joint']['status']=='INPUT_NOT_READY'
    assert not d['included_revision_ids']
    assert result['skill_outcomes'][0]['outcome']=='result_without_score'


def test_large_joint_keeps_all_contexts_and_exact_duplicate_text(material_resolver):
    prepared = admission.prepare(Connection(2), cycle_id='cycle', observations=[observation(1), observation(2)])
    contexts = prepared['indicators'][0]['contexts']
    common = 'Один и тот же предъявленный материал. ' * 1350
    distinct = common + ' Только в этой ситуации было согласовано изменение.'
    for context in contexts:
        context['criterion']['function'] = 'Внимание к условиям'
        context['material']['initial_presentation'] = {'introduction': common, 'extra': common}
    contexts[1]['material']['initial_presentation']['extra'] = distinct

    gateway = RecordedAdmissionGateway()
    # The joint body is over budget before transport deduplication.
    value = {'stage':'joint', 'contexts':contexts}
    assert len(json.dumps(value, ensure_ascii=False).encode('utf-8')) > prepared['mechanism']['max_input_bytes']
    decision = admission.evaluate('joint', contexts, prepared['mechanism'], gateway=gateway)

    payload, = gateway.calls
    shared = payload.pop('shared_text')
    assert common in shared and distinct not in shared

    def restore(node):
        if isinstance(node, dict):
            if set(node) == {'$text'}:
                return shared[node['$text']]
            return {key: restore(child) for key, child in node.items()}
        if isinstance(node, list):
            return [restore(child) for child in node]
        return node

    assert restore(payload) == value
    assert decision['considered_revision_ids'] == ['r1', 'r2']
    assert decision['conditions']['refs'] == [
        {'revision_id':'r1', 'kind':'as_snapshot', 'id':'as1'},
        {'revision_id':'r2', 'kind':'as_snapshot', 'id':'as2'},
    ]


def test_joint_shares_shorter_passages_only_when_needed_and_checks_the_utf8_limit(material_resolver):
    prepared = admission.prepare(Connection(2), cycle_id='cycle', observations=[observation(1), observation(2)])
    contexts = prepared['indicators'][0]['contexts']
    mechanism = prepared['mechanism']
    repeated = 'ё' * 115
    for context in contexts:
        context['criterion']['function'] = 'Совместное решение'
        context['material']['criteria'] = [context['criterion']]
        context['material']['initial_presentation'] = {'repeated': repeated}
    presentation = contexts[1]['material']['initial_presentation']
    presentation['distinct'] = 'Совместное решение здесь осталось открытым.'
    presentation['padding'] = ''
    value = {'stage':'joint', 'contexts':contexts}

    def packed_size(*, minimum_bytes):
        packed = admission._share_duplicate_text(value, minimum_bytes=minimum_bytes)
        return len(json.dumps(packed, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

    limit = mechanism['max_input_bytes']
    presentation['padding'] = 'x' * (limit - packed_size(minimum_bytes=224))
    assert packed_size(minimum_bytes=256) > limit
    assert packed_size(minimum_bytes=224) == limit
    gateway = RecordedAdmissionGateway(joint='NOT_COMPARABLE')
    decision = admission.evaluate('joint', contexts, mechanism, gateway=gateway)

    payload, = gateway.calls
    ref = payload['contexts'][0]['material']['initial_presentation']['repeated']
    assert payload['shared_text'][ref['$text']] == repeated
    assert payload['contexts'][1]['material']['initial_presentation']['repeated'] == ref
    assert payload['contexts'][1]['material']['initial_presentation']['distinct'] == presentation['distinct']
    assert decision['status'] == 'NOT_COMPARABLE'
    assert decision['considered_revision_ids'] == ['r1', 'r2']
    assert [entry['id'] for entry in decision['conditions']['refs']] == ['as1', 'as2']

    gateway.calls.clear()
    presentation['padding'] += 'x'
    assert packed_size(minimum_bytes=224) == limit + 1
    with pytest.raises(ValueError, match='M6_ADMISSION_CONTEXT_LIMIT'):
        admission.evaluate('joint', contexts, mechanism, gateway=gateway)
    assert not gateway.calls


def test_recovery_reuses_only_exact_accepted_stages(material_resolver):
    prepared = admission.prepare(Connection(2), cycle_id='cycle', observations=[observation(1), observation(2)])
    _, first, _ = admission.decide_prepared(prepared, gateway=RecordedAdmissionGateway(fail='joint'))
    gateway = RecordedAdmissionGateway()
    previous = {'id':'calc-original', 'c56':{'admissions':first}}

    _, repaired, _ = admission.decide_prepared(prepared, gateway=gateway, previous_calculation=previous)

    assert [call['stage'] for call in gateway.calls] == ['joint']
    assert repaired[0]['individual'] == [
        {**previous, 'reused_from_calculation_id':'calc-original'} for previous in first[0]['individual']]
    assert repaired[0]['joint']['status'] == 'COMPARABLE'
    assert repaired[0]['included_revision_ids'] == ['r1', 'r2']
    prepared['indicators'][0]['contexts'][1]['material']['initial_presentation'] = {'introduction':'changed'}
    gateway.calls.clear()

    admission.decide_prepared(prepared, gateway=gateway, previous_calculation=previous)

    assert [(call['stage'], [context['revision_id'] for context in call['contexts']]) for call in gateway.calls] == [
        ('individual', ['r2']), ('joint', ['r1', 'r2'])]


def test_schema_retry_uses_the_same_input_and_keeps_reference_validation(material_resolver):
    prepared = admission.prepare(Connection(), cycle_id='cycle', observations=[observation(1)])
    context, = prepared['indicators'][0]['contexts']

    class BadShapeOnce(RecordedAdmissionGateway):
        def __init__(self, *, foreign=False):
            super().__init__()
            self.foreign = foreign

        def chat(self, messages, **kwargs):
            output = json.loads(super().chat(messages, **kwargs))
            if len(self.calls) == 1:
                output['type'] = 'json_object'
            elif self.foreign:
                output['conditions']['refs'][0]['id'] = 'foreign'
            return json.dumps(output)

    gateway = BadShapeOnce()
    accepted = admission.evaluate('joint', [context], prepared['mechanism'], gateway=gateway)
    assert len(gateway.calls) == 2 and gateway.calls[0] == gateway.calls[1]
    assert accepted['ai_trace']['first_schema_failure']['errors'] == [{'path':['type'], 'code':'extra_forbidden'}]

    with pytest.raises(ValueError, match='M6_ADMISSION_REFERENCE_INVALID'):
        admission.evaluate('joint', [context], prepared['mechanism'], gateway=BadShapeOnce(foreign=True))


@pytest.fixture
def oversized_joint_contexts(material_resolver):
    mechanism = load_mechanism(admission.VERSION)
    contexts = [material_resolver(None, cycle_id='cycle', observations=[observation(n)])[0] for n in range(1, 4)]
    for context, letter in zip(contexts, 'абв', strict=True):
        other = next(item for item in context['material']['criteria'] if item['id'] != context['criterion']['id'])
        other['function'] += letter * 50000
    return mechanism, contexts


def test_oversized_joint_omits_only_other_criteria_from_transport(oversized_joint_contexts):
    mechanism, contexts = oversized_joint_contexts
    original = deepcopy(contexts)
    full = {'stage': 'joint', 'contexts': original}
    compact = json.dumps(full, ensure_ascii=False, separators=(',', ':')).encode()
    assert len(compact) > mechanism['max_input_bytes']
    gateway = RecordedAdmissionGateway()

    outcome = admission.evaluate('joint', contexts, mechanism, gateway=gateway)

    sent, = gateway.calls
    assert contexts == original
    assert outcome['considered_revision_ids'] == [context['revision_id'] for context in original]
    assert len(outcome['conditions']['refs']) == len(original)
    for before, after in zip(original, sent['contexts'], strict=True):
        assert after == {**before, 'material': {**before['material'], 'criteria': [before['criterion']]}}
    actual_message = outcome['ai_trace']['sent']['messages'][1]['content']
    assert len(actual_message.encode()) <= mechanism['max_input_bytes']
    assert outcome['input_checksum'] == admission.definition_checksum(sent)


@pytest.mark.parametrize(('fault', 'code'), [
    ('mismatched-selected-criterion', 'M6_ADMISSION_M2_UNVERIFIED'),
    ('still-oversized-dialogue', 'M6_ADMISSION_CONTEXT_LIMIT'),
])
def test_oversized_joint_fails_closed_if_projection_cannot_preserve_its_basis(oversized_joint_contexts, fault, code):
    mechanism, contexts = oversized_joint_contexts
    if fault == 'mismatched-selected-criterion':
        contexts[0]['criterion'] = {**contexts[0]['criterion'], 'function': 'Unverified altered criterion'}
    else:
        contexts[0]['material']['turns'][0]['content'] += 'а' * 150000
    gateway = RecordedAdmissionGateway()

    with pytest.raises(ValueError, match=f'^{code}$'):
        admission.evaluate('joint', contexts, mechanism, gateway=gateway)

    assert gateway.calls == []


def test_oversized_joint_keeps_reference_validation(oversized_joint_contexts):
    mechanism, contexts = oversized_joint_contexts

    class ForeignReferenceGateway(RecordedAdmissionGateway):
        def chat(self, *args, **kwargs):
            reply = json.loads(super().chat(*args, **kwargs))
            reply['conditions']['refs'][0]['id'] = contexts[1]['material']['as_id']
            return json.dumps(reply)

    with pytest.raises(ValueError, match='^M6_ADMISSION_REFERENCE_INVALID$'):
        admission.evaluate('joint', contexts, mechanism, gateway=ForeignReferenceGateway())
