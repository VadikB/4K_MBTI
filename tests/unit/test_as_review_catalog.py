from copy import deepcopy
from json import loads, dumps
from pathlib import Path

import pytest

from Api.assessment import as_review, passport, validation
from Api.assessment.llm_retry import next_attempt
from tests.unit.test_assessment_case_contract import candidate, plan


ROWS = loads((Path(__file__).parents[1] / 'fixtures' / 'assessment_spec04_reviews_2_2_7.json').read_text())
M06_RULE = '/Сценарий/Материалы/6/Условия подготовки'


def spec04():
    frozen = plan('CASE.SPEC.04', 'v0.11')
    frozen['as_prompt_package'] = passport.prompts(passport.CATALOG_VERSION)['ref']
    source = passport.prepare_input(frozen, 0, 'synthetic-spec04')
    generated = candidate(source)
    quotes = ROWS[0]['assistant_json_redacted']['issues'][0]['evidence'][:3]
    generated['items']['M06'] = '\n'.join(item['quote'] for item in quotes)
    return source, generated


def ref(catalog, origin, pointer):
    return next((key for key, node in catalog['entries'].items()
                 if node['source'] == origin and node['pointer'] == pointer), 'unresolved-fixture-ref')


def mapped_answer(catalog, old):
    """Перенос проверяемых ссылок из трёх форм без изменения их исходных ошибок."""
    result = {key: deepcopy(old[key]) for key in ('working_material', 'checks')}
    result['issues'] = []
    for i, issue in enumerate(old['issues']):
        references = [{'ref_id': ref(catalog, entry['source'], entry['pointer']), 'quote': entry['quote']}
                      for entry in issue['evidence']]
        result['issues'].append({'criterion': 'mechanics' if i == 0 else 'coherence', 'kind': issue['kind'],
                                 'description': 'Замечание из обезличенной формы', 'impact': 'Нужна проверка материала',
                                 'evidence': references})
    return result


@pytest.mark.parametrize('row', ROWS, ids=lambda row: f"SPEC.04-{row['attempt']}")
def test_spec04_historical_attempt_and_catalog_repair(row):
    source, generated = spec04()
    archived = row['assistant_json_redacted']
    with pytest.raises(ValueError, match=row['error']):
        validation.review(source, generated, archived)
    nodes = as_review.catalog(source, generated)
    invalid = mapped_answer(nodes, archived)
    with pytest.raises(as_review.ReviewIssue) as rejected:
        as_review.evaluate(source, generated, invalid)
    feedback = as_review.feedback(rejected.value, dumps(invalid, ensure_ascii=False))
    error = feedback['issues'][0]
    assert error['path'] == ['issues', 0, 'evidence', 3, 'ref_id' if row['attempt']==2 else 'quote']
    assert ref(nodes, 'passport', M06_RULE) in error['allowed_refs']
    state, pause = next_attempt({}, feedback, 'initial', prefix='review')
    assert not pause
    base = passport.messages(source, 'review', candidate=generated)
    repaired_request = passport.messages(source, 'review', candidate=generated,
                                          review_repair=state['review_repair'], previous_output=dumps(invalid))
    assert repaired_request[:2] == base
    assert loads(base[0]['content'])['catalog'] == nodes
    assert next_attempt(state, feedback, 'repeated', prefix='review') == (None, False)
    repaired = deepcopy(invalid)
    repaired['issues'][0]['evidence'][3]['ref_id'] = ref(nodes, 'passport', M06_RULE)
    if row['attempt'] == 2:
        # Вторая находка этой попытки частично скрыта. Исправление общей
        # ссылки M06 не должно молча превращать всю архивную форму в валидную.
        with pytest.raises(as_review.ReviewIssue, match='REFERENCE_UNKNOWN'):
            as_review.evaluate(source, generated, repaired, invalid)
        repaired['issues'][1]['evidence'][0] = {
            'ref_id': ref(nodes, 'candidate', '/body/opening/recipients/0'), 'quote': 'participant',
        }
    decision = as_review.evaluate(source, generated, repaired, invalid)
    assert decision['status'] == 'repair_required' and not decision['admitted']
    assert decision['issues'][0]['evidence'][-1]['pointer'] == M06_RULE
    assert decision['catalog_checksum'] == nodes['checksum']
    projection = as_review.registry_finding(decision['issues'][0], 'synthetic-work', nodes['checksum'])
    assert projection['evidence']['work_id'] == 'synthetic-work'
    assert all('quote' not in proof for proof in projection['evidence']['references'])
    assert repaired['issues'][0]['description'] not in dumps(projection,ensure_ascii=False)


def test_ref_scope_and_schema_are_bound_to_frozen_candidate():
    source, generated = spec04()
    nodes = as_review.catalog(source, generated)
    assert nodes == as_review.catalog(source, dict(reversed(list(generated.items()))))
    assert nodes['entries'][ref(nodes, 'passport', M06_RULE)]['label'] == 'M06'
    assert nodes['entries'][ref(nodes, 'candidate', '/items/M06')]['label'] == 'M06'
    assert source['prompts']['texts']['review.schema.json'] == as_review.Review.model_json_schema()
    altered = deepcopy(generated)
    altered['items']['M06'] += ' Новая редакция.'
    assert not set(nodes['entries']) & set(as_review.catalog(source, altered)['entries'])
    repaired = mapped_answer(nodes, ROWS[0]['assistant_json_redacted'])
    repaired['issues'][0]['evidence'][3]['ref_id'] = ref(nodes, 'passport', M06_RULE)
    with pytest.raises(as_review.ReviewIssue, match='REFERENCE_UNKNOWN'):
        as_review.evaluate(source, altered, repaired)


def test_supported_context_is_admitted_and_repair_cannot_drop_defect():
    source, generated = spec04()
    nodes = as_review.catalog(source, generated)
    report = {'working_material': True, 'checks':dict.fromkeys(
        ('role','coherence','independent_action','mechanics'), True), 'issues':[]}
    invalid = mapped_answer(nodes, ROWS[0]['assistant_json_redacted'])
    with pytest.raises(as_review.ReviewIssue, match='DROPPED_FINDING'):
        as_review.evaluate(source, generated, report, invalid)
    profile_ref = next(k for k, v in nodes['entries'].items() if v['source']=='profile' and v['type']=='string')
    report['checks']['role'] = False
    report['issues'] = [{'criterion':'role','kind':'context_incompatibility','description':'Синтетическое расхождение',
                         'impact':'Рабочий материал допустим',
                         'evidence':[{'ref_id': profile_ref}, {'ref_id': ref(nodes,'candidate','/body/scene')}]}]
    assert as_review.evaluate(source, generated, report)['status'] == 'admitted_with_context_issue'
