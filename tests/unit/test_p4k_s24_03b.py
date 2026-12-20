"""Plan-relative M8 across the Specialist route and established C-67 readers."""
from copy import deepcopy

import pytest

from Api import m5_one_reply_catalog as bank, m8_results
from Api.assessment import aggregation, one_reply, results, submission, total
from Api.m5_case_runtime import checksum
from Api.m8_report_access import public_projection
from Api.m8_report_package import load_package, one_reply_scope
from tests.unit.test_m8_results import results as report_fixture
from tests.unit.test_one_reply_m6 import CRITERIA, MANIFEST, METHODOLOGY, ROUTE


HIERARCHY = [{'skill_id': skill['id'], 'components': [
    {'component_id': component['id'], 'indicator_ids': [i['id'] for i in component['indicators']]}
    for component in skill['components']]}
    for competency in METHODOLOGY['competencies'] for skill in competency['skills']]
SKILL_CATALOG = {skill['id']: {'competency_id': competency['id']}
                 for competency in METHODOLOGY['competencies'] for skill in competency['skills']}
PLANNED = sorted({target['indicator_id'] for entry in ROUTE for target in entry['targets']})
RUN_AT = '2026-12-20T12:00:00Z'


def observation(position, indicator, *, level='L2', outcome='level'):
    return {'indicator_id': indicator, 'assessment_situation_id': str(position),
            'revision_id': f'{position}:{indicator}', 'level': level, 'outcome': outcome,
            'opportunity': 'present'}


def calculate(rows, *, legacy=False, planned=PLANNED, unassessed=None):
    version = aggregation.LEGACY_VERSION if legacy else aggregation.PROGRAM_VERSION
    return aggregation.calculate(hierarchy=HIERARCHY, observations=rows, planned_indicator_ids=planned,
                                 composition_version='fixture', package=aggregation.load_package(
                                     aggregation.PACKAGES[version]), unassessed=unassessed)


def outcome_row(partial, result):
    return {'outcome_state': 'ready', 'partial_result': partial, 'report_status': 'ready', 'report_id': 'report',
            'outcomes': [skill['outcome'] for skill in result['skill_outcomes']],
            'result_revision_id': 'revision', 'latest_results_revision_id': 'revision',
            'result_revision_no': 1, 'latest_results_revision_no': 1,
            'report_revision': 1, 'report_created_at': RUN_AT, 'failure_stage': None, 'processing_error': None}


@pytest.mark.parametrize(('gaps', 'expected_pairs', 'missing', 'complete_components', 'complete_skills', 'kind'), [
    ({}, 40, set(), 22, 14, 'full'),
    ({7: 'not_presented'}, 35, set(), 22, 14, 'full'),
    ({2: submission.EMPTY}, 36, {'K2.I01', 'K2.I07', 'K2.I13'}, 19, 11, 'partial'),
    ({4: submission.EMPTY, 7: 'participant_finished'}, 29, {'K3.I01', 'K3.I07', 'K4.I08'}, 19, 11, 'partial'),
    (dict.fromkeys(range(8), submission.EMPTY), 0, set(PLANNED), 0, 0, 'insufficient'),
], ids=['M8.1', 'M8.2', 'M8.3', 'M8.4', 'M8.5'])
def test_written_program_coverage(gaps, expected_pairs, missing, complete_components, complete_skills, kind):
    plan = {'execution': MANIFEST['execution'], 'route': ROUTE, 'report_scope': one_reply_scope(),
            'submission_contract': submission.CONTRACT}
    positions, rows, unassessed = [], [], {}
    for position, entry in enumerate(ROUTE):
        reason = gaps.get(position, submission.TEXT)
        targets = [target['indicator_id'] for target in entry['targets']]
        date = None if reason == 'not_presented' else RUN_AT
        positions.append({'presented_at': date, 'closed_at': date, 'reason': reason, 'target_ids': targets})
        if reason == submission.TEXT:
            rows.extend(observation(position, indicator) for indicator in targets)
        else:
            for indicator in targets:
                code = {submission.EMPTY: 'no_answer_text', 'participant_finished': 'interrupted'}.get(reason, reason)
                unassessed.setdefault(indicator, set()).add(code)
    value = calculate(rows, unassessed=unassessed)
    old = calculate(rows, legacy=True, unassessed=unassessed)
    assert len(rows) == expected_pairs
    assert value['indicator_contributions'] == old['indicator_contributions']
    assert value['coverage']['full_m2'] == old['coverage']['full_m2']
    assert {s['skill_id']: s['score'] for s in value['skill_outcomes'] if 'score' in s} == {
        s['skill_id']: s['score'] for s in old['skill_outcomes'] if 'score' in s}
    cycle = value['coverage']['cycle_plan']
    assert set(cycle['indicator_assessments']['missing_ids']) == missing
    assert cycle['indicator_assessments']['denominator'] == 29
    assert (cycle['complete_components']['numerator'], cycle['complete_components']['denominator']) == (complete_components, 22)
    assert (cycle['complete_skills']['numerator'], cycle['complete_skills']['denominator']) == (complete_skills, 14)
    assert len(value['skill_outcomes']) == 14
    assert all(skill['score']['value'] == 2 for skill in value['skill_outcomes'] if 'score' in skill)

    row = {'plan_json': plan, 'plan_checksum': checksum(plan), 'close_reason': 'participant_finished' if gaps else 'completed'}
    template = load_package()['template']
    partial = total._partial(row, positions, value, template)
    context = total._coverage_context(CRITERIA, PLANNED, value)
    total._written_scope(plan, value, partial, context, SKILL_CATALOG,
                         {'expected_pairs': expected_pairs, 'accepted_pairs': expected_pairs})
    assert context['assessment_plan']['skills_complete'] == {'numerator': complete_skills, 'denominator': 14}
    assert context['assessment_plan']['complete_components'] == {'numerator': complete_components, 'denominator': 22}
    assert context['assessment_plan']['planned_pairs'] == 40
    assert context['assessment_plan']['expected_pairs'] == expected_pairs
    assert context['assessment_plan']['interpretation_notes']
    assert not {'written_scope', 'written_coverage', 'plan_scope'}.intersection(
        reason['code'] for reason in partial['limitation_reasons'])
    assert partial['progress']['completed'] == 8 - sum(reason != submission.EMPTY for reason in gaps.values())
    assert partial['observation_limited'] == bool(missing)
    outcome = results.cabinet_outcome(outcome_row(partial, value))
    assert outcome['state'] == 'report_ready' and outcome['result_summary']['kind'] == kind
    assert outcome['result_summary']['limited'] == bool(missing)
    assert outcome['result_summary'].get('program_coverage') == (kind if expected_pairs else None)
    if gaps.get(7) == 'not_presented':
        assert partial['progress']['not_presented'] == 1 and not partial['plan_completed']
        assert {'collection_incomplete'} == {reason['code'] for reason in partial['limitation_reasons']}
    if not expected_pairs:
        assert not value['indicator_contributions']
        assert all('score' not in skill for skill in value['skill_outcomes'])
        assert outcome['result_summary']['label'] == 'Ситуации сданы без текста ответа'


def test_mixed_repeat_and_scoped_components_keep_exact_scores():
    indicator = 'K3.I06'
    positions = [pos for pos, entry in enumerate(ROUTE)
                 if any(t['indicator_id'] == indicator for t in entry['targets'])]
    assert len(positions) == 3
    rows = [observation(positions[0], indicator, level='L0'),
            observation(positions[1], indicator, level='L3'),
            observation(positions[2], indicator, level=None, outcome='insufficient_data')]
    calculated = calculate(rows, planned=[indicator])
    result, = calculated['indicator_contributions']
    assert result['score'] == {'numerator': 3, 'denominator': 2, 'value': 1.5}
    assert calculated['non_numeric_observations'] == [rows[-1]]
    assert result['included_revision_ids'] == sorted(row['revision_id'] for row in rows[:2])
    only, = calculated['skill_outcomes']
    assert only['outcome'] == 'full_score'
    component, = only['components']
    assert component['required_indicator_ids'] == [indicator]
    lonely_zero = calculate(rows[:1], planned=[indicator])
    assert lonely_zero['skill_outcomes'][0]['score']['value'] == 0
    assert lonely_zero['skill_outcomes'][0]['outcome'] == 'full_score'

    sibling = next(i for i, criterion in CRITERIA.items()
                   if criterion['component_id'] == component['component_id'] and i != indicator)
    subset = calculate(rows, planned=[indicator, sibling])
    assert subset['skill_outcomes'][0]['outcome'] == 'partial_score'
    assert subset['skill_outcomes'][0]['components'][0]['missing_indicator_ids'] == [sibling]
    empty = calculate([], planned=[])
    assert empty['skill_outcomes'] == []
    assert empty['coverage']['cycle_plan']['complete_skills']['ratio'] is None
    with pytest.raises(ValueError, match='TOTAL_TARGET_SET_MISMATCH'):
        calculate(rows, planned=[])
    with pytest.raises(ValueError, match='TOTAL_DUPLICATE_OBSERVATION'):
        calculate(rows + rows[:1], planned=[indicator])


def test_rule_binding_and_historical_compatibility(monkeypatch):
    draft = bank.COMPLETENESS_PACKAGE_VERSION
    previous = bank.OPPORTUNITY_PACKAGE_VERSION
    def catalog(version):
        return bank.load_catalog(bank.ROOT / bank.package_path(version), package_version=version)

    accepted = catalog(draft)
    assert accepted['cases'] == catalog(previous)['cases']
    manifest = accepted['manifest']
    program = {**manifest['program'], 'assignment_ref': 'specialist-pilot', 'mode': 'dialogue'}
    monkeypatch.setattr(one_reply, 'admission', lambda: 'synthetic_only')
    definition = one_reply.execution(accepted, accepted['ref']['checksum'])
    one_reply.validate(program, definition)
    assert definition['mechanism']['m6_mechanism'] == one_reply.mechanism(previous)['m6_mechanism']
    ref = definition['mechanism']['calculation_rule']
    assert aggregation.load_pinned(definition['mechanism'])['ref'] == ref
    assert ref['version'] == aggregation.PROGRAM_VERSION
    assert aggregation.load_pinned({})['ref']['version'] == aggregation.LEGACY_VERSION
    assert 'calculation_rule' not in one_reply.mechanism(previous)
    with pytest.raises(ValueError, match='TOTAL_RULE_CHECKSUM_MISMATCH'):
        aggregation.load_pinned({'calculation_rule': {**ref, 'checksum': '0' * 64}})
    with pytest.raises(ValueError, match='TOTAL_RULE_VERSION_INVALID'):
        aggregation.load_pinned({'calculation_rule': {'version': []}})
    with pytest.raises(ValueError, match='TOTAL_RULE_VERSION_INVALID'):
        aggregation.load_pinned({'calculation_rule': None})
    altered = deepcopy(definition)
    altered['mechanism']['calculation_rule'] = aggregation.load_pinned({})['ref']
    with pytest.raises(ValueError, match='ONE_REPLY_PROGRAM_BINDING_INVALID'):
        one_reply.validate(program, altered)
    monkeypatch.setattr(one_reply, 'admission', lambda: 'shared_test')
    with pytest.raises(ValueError, match='ONE_REPLY_PROGRAM_BINDING_INVALID'):
        one_reply.validate(program, {**definition, 'admission': 'shared_test'})


def test_pdf_and_public_report_use_the_same_plan_coverage_and_no_fake_limitation(monkeypatch):
    rows = [observation(pos, target['indicator_id'])
            for pos, entry in enumerate(ROUTE) for target in entry['targets']]
    value = calculate(rows)
    registered = report_fixture(score={'value': 2, 'numerator': 2, 'denominator': 1})
    registered['results']['coverage'] = value['coverage']
    registered['results']['partial_result'] = {
        'contract_version': m8_results.PROGRAM_PARTIAL_CONTRACT, 'plan_completed': True,
        'is_incomplete': False, 'observation_limited': False, 'limitation_reasons': [],
        'progress': {'completed': 8, 'planned': 8}, 'messages': {'title': 'Оценка завершена'},
    }
    registered['results']['limitations'] = ['Наблюдения относятся к письменному формату.']
    registered['results']['coverage_context'] = {'assessment_plan': {
        'expected_pairs': 40, 'accepted_pairs': 40,
        'complete_components': {'numerator': 22, 'denominator': 22},
        'skills_complete': {'numerator': 14, 'denominator': 14},
        'interpretation_notes': registered['results']['limitations'],
    }}
    original = checksum(registered)
    saved = m8_results._report_content(registered, 'assessee', None)
    saved.update(report_id='report', template_version='m8-basic-report/1.5.0')
    report = {'id': 'report', 'revision_no': 1, 'status': 'ready', 'c67': saved}
    public = public_projection(report)
    assert 'full_m2' in registered['results']['coverage']
    assert set(public['c67']['coverage']) == {'cycle_plan'}
    assert public['c67']['coverage']['cycle_plan']['complete_components']['numerator'] == 22
    assert public['c67']['coverage_context']['assessment_plan']['skills_complete']['numerator'] == 14
    assert public['c67']['partial_result']['limitation_reasons'] == []
    captured = []
    monkeypatch.setattr(m8_results, 'render_typst_report', lambda payload, template: captured.append(payload) or b'%PDF')
    assert m8_results.render_pdf(report) == b'%PDF'
    pdf, = captured
    section, = pdf['coverage']
    assert section['title'] == 'Полнота по программе оценки'
    plan_rows = [item['value'] for item in section['rows']]
    assert '22/22' in plan_rows and '14/14' in plan_rows
    assert pdf['radars'][0]['axes'][0]['current'] == 2
    assert pdf['partial_result']['limitation_reasons'] == []
    assert not m8_results.is_limited_report('ready', saved['partial_result'])
    assert checksum(registered) == original


@pytest.mark.parametrize(('count', 'gap', 'expected'), [
    (7, 'none', 'full'), (8, 'one', 'partial'), (8, 'all', None),
])
def test_program_coverage_from_scored_plan(count, gap, expected):
    rows, route = [], []
    for pos, entry in enumerate(ROUTE):
        shown = pos < count
        route.append({'presented_at': shown, 'closed_at': shown,
                      'reason': submission.TEXT if shown else 'not_presented'})
        if shown:
            for target in entry['targets']:
                indicator = target['indicator_id']
                absent = gap == 'all' or (gap == 'one' and indicator == PLANNED[0])
                rows.append(observation(pos, indicator, level=None if absent else 'L0',
                                        outcome='insufficient_data' if absent else 'level'))
    value = calculate(rows)
    assert all(skill['score']['value'] == 0 for skill in value['skill_outcomes'] if 'score' in skill)
    plan = {'execution': MANIFEST['execution'], 'submission_contract': submission.CONTRACT}
    source = {'plan_json': plan, 'plan_checksum': checksum(plan),
              'close_reason': 'participant_finished' if count == 7 else 'completed'}
    template = {'partial_result': {'incomplete_title': 'Incomplete',
                                   'reasons': {'collection_incomplete': 'Early', 'observation_missing': 'Gap'},
                                   'confirmed': '', 'not_inferred': ''}}
    partial = total._partial(source, route, value, template)
    assert partial['progress']['answers_submitted'] == count
    row = outcome_row(partial, value)
    row.update(latest_results_revision_id='unpublished', latest_results_revision_no=2)
    outcome = results.cabinet_outcome(row)
    assert outcome['results_revision_id'] == 'revision'
    assert outcome['result_summary'].get('program_coverage') == expected
    if gap == 'all':
        assert outcome['result_summary']['kind'] == 'insufficient'


@pytest.mark.parametrize(('partial_change', 'row_change'), [
    ({'contract_version': 'm8-partial-result/1.1.0'}, {}),
    ({'observation_limited': None}, {}), ({'observation_limited': 0}, {}),
    ({'observation_limited': True}, {}), ({'technical_failure': True}, {}),
    ({}, {'report_status': 'no_result'}), ({}, {'result_revision_id': None}),
    ({}, {'outcomes': []}), ({}, {'outcomes': ['result_without_score']}),
    ({}, {'outcomes': ['full_score', 'unknown']}), ({}, {'outcomes': ['partial_score']}),
    ({}, {'outcome_state': 'preparing'}), ({}, {'outcome_state': 'failed'}),
])
def test_program_coverage_unknown_or_unavailable(partial_change, row_change):
    partial = {'contract_version': m8_results.PROGRAM_PARTIAL_CONTRACT, 'technical_failure': False,
               'observation_limited': False, **partial_change}
    row = outcome_row(partial, {'skill_outcomes': [{'outcome': 'full_score'}]})
    row.update(row_change)
    assert 'program_coverage' not in (results.cabinet_outcome(row)['result_summary'] or {})


def test_program_coverage_does_not_follow_other_limitations():
    partial = {'contract_version': m8_results.PROGRAM_PARTIAL_CONTRACT, 'technical_failure': False,
               'observation_limited': False, 'context_limited': True}
    row = outcome_row(partial, {'skill_outcomes': [{'outcome': 'full_score'}]})
    row['report_status'] = 'limited'
    summary = results.cabinet_outcome(row)['result_summary']
    assert summary['limited'] is True and summary['program_coverage'] == 'full'


def test_program_cut_reasons_partial_skill_after_all_eight_texts():
    rows = [observation(pos, target['indicator_id']) for pos, entry in enumerate(ROUTE) for target in entry['targets']]
    next(row for row in rows if row['indicator_id'] == 'K3.I01').update(level=None, outcome='insufficient_data')
    assert len(rows) == 40
    value = calculate(rows)
    cut = value['coverage']['cycle_plan']
    skill = next(s for s in value['skill_outcomes'] if s['skill_id'] == 'K3.1')
    assert skill['outcome'] == 'partial_score' and skill['score']['value'] == 2
    assert cut['complete_components']['missing_reasons'] == {'K3.C01': 'insufficient_data'}
    assert cut['complete_skills']['missing_reasons'] == {'K3.1': 'insufficient_data'}
    assert not cut['components_with_score']['missing_ids'] and not cut['skills_with_score']['missing_ids']
    legacy = calculate(rows, legacy=True)
    assert value['coverage']['full_m2'] == legacy['coverage']['full_m2']
    assert 'complete_skills' not in legacy['coverage']['cycle_plan']


@pytest.mark.parametrize('absence,expected', [('no_answer_text', 'no_answer_text'), (None, 'NOT_PRESENTED')])
def test_program_cut_reasons_unscored_plan(absence, expected):
    value = calculate([], planned=['K3.I01'], unassessed={'K3.I01': {absence}} if absence else {})
    cut = value['coverage']['cycle_plan']
    assert value['skill_outcomes'][0]['outcome'] == 'no_result'
    for name in ('components_with_score', 'complete_components'):
        assert cut[name]['missing_reasons'] == {'K3.C01': expected}
    for name in ('skills_with_score', 'complete_skills'):
        assert cut[name]['missing_reasons'] == {'K3.1': expected}


def test_program_cut_reasons_merge_only_unscored_planned_indicators():
    rows = [observation(0, 'K3.I01', level=None, outcome='insufficient_data'),
            observation(1, 'K3.I03', level='L0')]
    value = calculate(rows, planned=['K3.I01', 'K3.I02', 'K3.I03'],
                      unassessed={'K3.I01': {'skipped'}, 'K3.I02': {'skipped'}, 'K3.I03': {'interrupted'}})
    cut = value['coverage']['cycle_plan']
    assert value['skill_outcomes'][0]['score']['value'] == 0
    assert cut['complete_components']['missing_reasons'] == {'K3.C01': 'insufficient_data,skipped'}
    assert cut['complete_skills']['missing_reasons'] == {'K3.1': 'insufficient_data,skipped'}


def test_program_pdf_counts_indicators_not_replies():
    cut = {'numerator': 28, 'denominator': 29}
    coverage = {'cycle_plan': {'admissible_contributions': cut}}
    plan = {'complete_components': {'numerator': 21, 'denominator': 22}, 'accepted_pairs': 40}
    section, = m8_results._pdf_coverage(coverage, {'assessment_plan': plan})
    assert section['rows'] == [{'label': 'Индикаторы, учтённые в расчёте баллов', 'value': '28/29'}]
    historical, = m8_results._pdf_coverage(coverage, {})
    assert historical['rows'] == [{'label': 'Ответы, которые можно учесть в результате', 'value': '28/29'}]
