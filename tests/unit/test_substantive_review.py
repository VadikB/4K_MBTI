import json

import pytest

from Api.assessment import compiled_as, passport, substantive_review


def fixture():
    source = {'operation_id': 'synthetic', 'prompts': passport.prompts('2.7.0'),
              'passport': {'goal': 'Сопоставить предложения самостоятельно'},
              'allowed_context': {'user_context': {'authority': 'Выдать рекомендацию'},
                                  'organization_context': {'activity': 'Сверка заявок'}},
              'targets': [], 'spec': {'body': {
                  'assignment': 'Дать рекомендацию по двум предложениям',
                  'opening': {'order': ['P00']},
                  'material_requirements': {'M06': 'Довод коллеги должен проверяться по данным A и B.'},
                  'events': [{'ID': 'clarify', 'Условие': 'По запросу прояснить исходные данные'}],
              }, 'demand': {'items': [{'id': 'M06'}, {'id': 'P00'}]}}}
    candidate = {'body': {'scene': 'Два предложения', 'assignment': 'Дать рекомендацию', 'actors': ['private']},
                 'items': {'M06': '12 минут меньше 10', 'P00': 'Выберите вариант самостоятельно'}}
    return source, candidate


def clear_answers(source,candidate):
    return [{'id': q['id'], 'result': 'clear'} for q in substantive_review.request(source,candidate)['questions']]


def test_legacy_and_addressed_review_pin_different_packages():
    source, candidate = fixture()
    prior = {**source, 'prompts': passport.prompts('2.6.0')}
    prior_request = json.loads(passport.messages(prior, 'review', candidate=candidate)[0]['content'])
    new_request = json.loads(passport.messages(source, 'review', candidate=candidate)[0]['content'])
    assert 'catalog' in prior_request
    assert 'catalog' not in new_request
    assert not any(node['pointer'].startswith('/body/actors') for node in new_request['sources'].values())
    assert len(new_request['questions']) == 6


def test_recheck_only_disputed_question_and_accept_revised_conclusion():
    source, candidate = fixture()
    first = clear_answers(source,candidate)
    issue = first[0]['id']
    first[0] = {'id': issue, 'result': 'conflict', 'refs': ['unknown'],
                'reason': 'Ссылка должна быть проверена заново'}
    with pytest.raises(substantive_review.IncompleteReview) as error:
        substantive_review.evaluate(source,candidate,{'answers': first})
    repair = error.value.details
    scoped = substantive_review.request(source,candidate,repair)
    assert [q['id'] for q in scoped['questions']] == [issue]
    assert len(repair['accepted']) == 5
    with pytest.raises(ValueError,match='SNAPSHOT_MISMATCH'):
        substantive_review.request(source,{**candidate,'items':{'M06':'Другая редакция'}},repair)
    result = substantive_review.evaluate(source,candidate,{'answers':[{'id':issue,'result':'clear'}]},repair)
    assert result['admitted'] and len(result['answers']) == 6


@pytest.mark.parametrize('refs,classification',[
    (['A-M06', 'P-M06'], 'technical_defect'),
    (['A-assignment', 'P-situation', 'C-participant'], 'context_incompatibility'),
])
def test_grounded_defect_requires_recheck_and_localizes_repair(refs, classification):
    source, candidate = fixture()
    first = clear_answers(source,candidate)
    issue = 'materials' if classification=='technical_defect' else 'authority'
    finding = {'id':issue,'result':'conflict','refs':refs,'reason':'Нарушено указанное требование'}
    first = [finding if answer['id']==issue else answer for answer in first]
    with pytest.raises(substantive_review.IncompleteReview) as error:
        substantive_review.evaluate(source,candidate,{'answers':first})
    result = substantive_review.evaluate(source,candidate,{'answers':[finding]},error.value.details)
    assert result['status']=='repair_required' and not result['admitted']
    assert result['issues'][0]['classification'] == classification
    patch = substantive_review.repair_content(candidate,result)
    if classification=='technical_defect':
        assert patch['materials']=={'P00':candidate['items']['P00']}
        response = {'materials':{'M06':'Сравнены исходные сопоставимые сведения'}}
    else:
        assert 'assignment' not in patch and patch['materials']==candidate['items']
        response = {'materials':{},'assignment':'Передать рекомендацию на утверждение'}
    assembled = compiled_as.complete_content(source,response,patch)
    assert assembled['materials']['P00']==candidate['items']['P00']


def test_missing_question_and_insufficient_answer_never_default_to_admission():
    source,candidate = fixture()
    first = clear_answers(source,candidate)
    missing = first.pop()
    with pytest.raises(substantive_review.IncompleteReview) as err:
        substantive_review.evaluate(source,candidate,{'answers':first})
    repair=err.value.details
    with pytest.raises(substantive_review.IncompleteReview,match='SUBSTANTIVE_INSUFFICIENT'):
        substantive_review.evaluate(source,candidate,{'answers':[
            {'id':missing['id'],'result':'insufficient','reason':'Нет необходимых сведений'}]},repair)


def test_optional_diagnostics_neither_block_clear_answer_nor_create_findings():
    source,candidate = fixture()
    results = clear_answers(source,candidate)
    results[0].update(refs=['unknown'],reason=7)
    results.append({'id':'unknown','result':'unknown'})
    final = substantive_review.evaluate(source,candidate,{'answers':results})
    assert final['admitted'] and final['issues']==[]


def test_wrong_category_moves_known_material_evidence_to_the_related_question():
    source,candidate = fixture()
    first = clear_answers(source,candidate)
    first[0] = {'id':'professional_context','result':'conflict','refs':['A-M06','P-M06'],
                'reason':'Исходный довод 12 меньше 10 ошибочен'}
    with pytest.raises(substantive_review.IncompleteReview) as error:
        substantive_review.evaluate(source,candidate,{'answers':first})
    repair = error.value.details
    assert repair['question_ids'] == ['professional_context','materials']
    assert len(repair['accepted']) == 4
    first[0]['id']='materials'
    response = [{'id':'professional_context','result':'clear'},first[0]]
    review = substantive_review.evaluate(source,candidate,{'answers':response},repair)
    assert review['issues'][0]['classification'] == 'technical_defect'
    assert review['status']=='repair_required'


def test_confirmed_defect_routes_to_repair_even_with_other_unresolved_question():
    source,candidate = fixture()
    answers = clear_answers(source,candidate)
    bad = {'id':'materials','result':'conflict','refs':['A-M06','P-M06'],'reason':'Сравнение инвертировано'}
    unclear = {'id':'development','result':'insufficient','reason':'Остаётся дополнительный вопрос'}
    by_id = {answer['id']:answer for answer in answers}
    by_id.update(materials=bad,development=unclear)
    with pytest.raises(substantive_review.IncompleteReview) as first:
        substantive_review.evaluate(source,candidate,{'answers':list(by_id.values())})
    result = substantive_review.evaluate(source,candidate,{'answers':[bad,unclear]},first.value.details)
    assert result['status']=='repair_required'
    assert [issue['id'] for issue in result['unresolved']]==['development']
    assert [finding['criterion'] for finding in result['issues']]==['materials']
