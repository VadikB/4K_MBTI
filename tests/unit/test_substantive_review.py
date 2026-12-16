from copy import deepcopy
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


def strict_fixture():
    source, candidate = fixture()
    source['prompts'] = passport.prompts('2.7.1')
    source['spec']['body']['material_requirements']['P00'] = 'Участник должен сформулировать вывод сам.'
    return source, candidate


def reject(source, candidate, answers, repair=None):
    with pytest.raises(substantive_review.IncompleteReview) as error:
        substantive_review.evaluate(source, candidate, {'answers': answers}, repair)
    return error.value.details


@pytest.mark.parametrize(('replacement', 'field'), [
    ({'result': 'conflict', 'refs': ['A-P00', '/Сценарий/Материалы/0/Условия подготовки'],
      'reason': 'Неверный путь'}, 'refs'),
    ({'result': 'conflict', 'refs': ['A-P00', 'P-missing'], 'reason': 'Неизвестный источник'}, 'refs'),
    ({'result': 'conflict', 'refs': ['A-P00', 'C-participant'], 'reason': 'Источник другого вопроса'}, 'refs'),
    ({'result': 'conflict', 'refs': ['A-P00', 'P-P00', 'A-P00'], 'reason': 'Повтор источника'}, 'refs'),
    ({'result': 'conflict', 'refs': ['A-P00', 'P-P00'], 'reason': 'Нарушение', 'quote': 'Чужая цитата'}, 'quote'),
    ({'result': 'clear', 'refs': [7]}, 'refs'),
    ({'result': 'clear', 'refs': ['P-missing']}, 'refs'),
    ({'result': 'clear', 'reason': 7}, 'reason'),
])
def test_current_review_rejects_malformed_question_response(replacement, field):
    source, candidate = strict_fixture()
    answers = clear_answers(source, candidate)
    response = [{'id': 'materials', **replacement} if item['id'] == 'materials' else item for item in answers]
    request = substantive_review.request(source, candidate)
    question = next(item for item in request['questions'] if item['id'] == 'materials')

    feedback = reject(source, candidate, response)
    issue, = feedback['issues']
    assert issue['id'] == 'materials' and field in str(issue['field'])
    assert issue['allowed_refs'] == question['allowed_refs']
    assert {'A-P00', 'P-P00'} <= set(issue['allowed_refs'])
    assert feedback['question_ids'] == ['materials']
    assert set(feedback['accepted']) == {item['id'] for item in answers} - {'materials'}
    retry = substantive_review.request(source, candidate, feedback)
    assert retry['questions'] == [question]


@pytest.mark.parametrize('extra', [
    {'id': 'unknown-question', 'result': 'clear'},
    'не объект',
])
def test_current_review_retains_all_answers_but_retries_invalid_extra_response(extra):
    source, candidate = strict_fixture()
    answers = clear_answers(source, candidate)
    feedback = reject(source, candidate, [*answers, extra])
    issue, = feedback['issues']
    assert 'answers' in str(issue['field'])
    assert set(issue['allowed_question_ids']) == {answer['id'] for answer in answers}
    assert feedback['question_ids'] == []
    assert set(feedback['accepted']) == {answer['id'] for answer in answers}
    packet = substantive_review.request(source, candidate, feedback)
    assert packet['questions'] == []
    assert packet['response_schema']['properties']['answers']['maxItems'] == 0

    repeated = reject(source, candidate, [extra], feedback)
    assert repeated['accepted'] == feedback['accepted']
    assert repeated['issues'][0]['allowed_question_ids'] == []
    result = substantive_review.evaluate(source, candidate, {'answers': []}, feedback)
    assert result['admitted'] and result['answers'] == feedback['accepted']


@pytest.mark.parametrize('duplicate', [False, True])
def test_current_review_requests_only_the_missing_or_repeated_question(duplicate):
    source, candidate = strict_fixture()
    answers = clear_answers(source, candidate)
    first = answers[0]
    malformed = [*answers, first] if duplicate else answers[1:]
    feedback = reject(source, candidate, malformed)
    assert feedback['question_ids'] == [first['id']]
    question, = substantive_review.request(source, candidate, feedback)['questions']
    issue, = feedback['issues']
    assert issue['id'] == first['id'] and 'answers' in str(issue['field'])
    assert issue['allowed_refs'] == question['allowed_refs']

    retained = answers[1]
    retry_extra = reject(source, candidate, [first, retained], feedback)
    assert retry_extra['question_ids'] == []
    repeat_issue, = retry_extra['issues']
    assert repeat_issue['allowed_question_ids'] == [first['id']]
    assert retry_extra['accepted'][retained['id']] == feedback['accepted'][retained['id']]
    result = substantive_review.evaluate(source, candidate, {'answers': [first]}, feedback)
    assert result['admitted'] and len(result['answers']) == len(answers)


def test_current_review_snapshot_rejects_changed_candidate_and_context():
    source, candidate = strict_fixture()
    answers = clear_answers(source, candidate)
    feedback = reject(source, candidate, answers[1:])
    changed_candidate = deepcopy(candidate)
    changed_candidate['items']['P00'] = 'Другая редакция.'
    changed_context = deepcopy(source)
    changed_context['allowed_context']['organization_context']['activity'] = 'Другая деятельность.'

    for next_source, next_candidate in ((source, changed_candidate), (changed_context, candidate)):
        with pytest.raises(ValueError, match='^AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH$'):
            substantive_review.request(next_source, next_candidate, feedback)
        with pytest.raises(ValueError, match='^AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH$'):
            substantive_review.evaluate(next_source, next_candidate, {'answers': answers[:1]}, feedback)


@pytest.mark.parametrize('format_error', ['envelope', 'known_answer'])
def test_current_review_cannot_apply_a_confirmed_conflict_from_a_malformed_response(format_error):
    source, candidate = strict_fixture()
    conflict = {'id': 'materials', 'result': 'conflict', 'refs': ['A-P00', 'P-P00'],
                'reason': 'Нарушено требование к самостоятельному выводу'}
    answers = [conflict if item['id'] == 'materials' else item for item in clear_answers(source, candidate)]
    if format_error == 'known_answer':
        answers = [item for item in answers if item['id'] != 'authority']
    first = reject(source, candidate, answers)
    assert any(issue['id'] == 'materials' and issue['code'] == 'verify_conflict' for issue in first['issues'])

    malformed = {'answers': [conflict]}
    if format_error == 'envelope':
        malformed['note'] = 'Лишнее поле ответа'
    else:
        malformed['answers'].append({'id': 'authority', 'result': 'clear', 'reason': 7})
    with pytest.raises(substantive_review.IncompleteReview) as error:
        substantive_review.evaluate(source, candidate, malformed, first)
    issue, = error.value.details['issues']
    assert issue['field'] == ('response' if format_error == 'envelope' else 'reason')


def test_current_review_first_conflict_after_missing_answer_is_still_unconfirmed():
    source, candidate = strict_fixture()
    answers = [item for item in clear_answers(source, candidate) if item['id'] != 'materials']
    first = reject(source, candidate, answers)
    assert first['question_ids'] == ['materials']
    conflict = {'id': 'materials', 'result': 'conflict', 'refs': ['A-P00', 'P-P00'],
                'reason': 'Нарушено требование к самостоятельному выводу'}

    retry = reject(source, candidate, [conflict], first)
    issue, = retry['issues']
    assert issue['id'] == 'materials' and issue['code'] == 'verify_conflict'
    assert {'A-P00', 'P-P00'} <= set(issue['allowed_refs'])
    assert retry['accepted'] == first['accepted'] and retry['question_ids'] == ['materials']


def test_current_review_invalid_json_retry_is_bound_to_the_same_snapshot():
    source, candidate = strict_fixture()
    broken = '{"answers": ['
    with pytest.raises(json.JSONDecodeError) as error:
        json.loads(broken)
    retry = substantive_review.feedback(error.value, broken, source=source, candidate=candidate)
    identity, questions, _ = substantive_review.packet(source, candidate)
    assert retry['code'] == 'AS_REVIEW_JSON_INVALID' and retry['snapshot'] == identity
    assert retry['accepted'] == {} and retry['question_ids'] == list(questions)
    assert substantive_review.request(source, candidate, retry) == substantive_review.request(source, candidate)
    result = substantive_review.evaluate(source, candidate, {'answers': clear_answers(source, candidate)}, retry)
    assert result['admitted']

    changed = deepcopy(candidate)
    changed['items']['P00'] = 'Новая редакция вводной.'
    with pytest.raises(substantive_review.SnapshotMismatch):
        substantive_review.request(source, changed, retry)


def _published_review_sources():
    from Api.assessment import addressing
    from Api.cycle_execution_manifest import STUDENT_BATTERY_SCENARIO_PACKAGE
    from Api.m5_battery_contract import load_scenario
    from Api.m5_case_runtime import checksum
    from scripts.student_pilot_test_bundle import load_test_release
    from tests.unit.test_assessment_case_contract import CASES, ROOT, plan as specialist_plan

    package_ref = passport.prompts('2.7.1')['ref']
    for case_id, version, _, _ in CASES:
        plan = specialist_plan(case_id, version)
        plan['as_prompt_package'] = package_ref
        route = plan['route'][0]
        route['as_structure'] = compiled_as.freeze(route['source'], None)
        yield passport.prepare_input(plan, 0, f'synthetic-{case_id}')

    student_bundle = load_test_release()
    context = {'role_profile': {'code': 'student'}, 'user_context': {'regular_tasks': 'Сверяет учебные данные'},
               'organization_context': {'industry': 'Образование'}}
    for case in student_bundle.package['cases']:
        case_id = case['case_id']
        scenario = load_scenario(case, ROOT / STUDENT_BATTERY_SCENARIO_PACKAGE, pilot=True)
        plan = {
            'program': {'code': 'student_pilot', 'version': '1.0'},
            'catalog': {'checksum': 'synthetic'},
            'role': {'code': 'student', 'name': 'Студент'},
            'profile': {'id': 7, 'checksum': 'a' * 64, 'content': context,
                        'content_checksum': checksum(context), 'sources': {}},
            'as_prompt_package': package_ref,
            'route': [
                {'case': {'id': case_id, 'version': case['version'], 'checksum': checksum(case)},
                 'source': case, 'targets': case['indicator_targets'],
                 'as_structure': compiled_as.freeze(case, scenario),
                 'material_addressing': addressing.compile_policy(scenario)},
            ],
        }
        yield passport.prepare_input(plan, 0, f'synthetic-{case_id}')


def test_current_review_packets_cover_the_published_specialist_and_student_routes():
    observed_cases = set()
    for source in _published_review_sources():
        case_id = source['case']['id']
        observed_cases.add(case_id)
        candidate = compiled_as.assemble(source, {
            'scene': 'Синтетическая сцена',
            'assignment': 'Синтетическое поручение',
            'materials': {item['id']: f"Синтетический материал {item['id']}" for item in source['spec']['demand']['items']},
        })
        packet = json.loads(passport.messages(source, 'review', candidate=candidate)[0]['content'])
        questions = {item['id']: item for item in packet['questions']}
        assert len(questions) == len(packet['questions']) == 6, case_id
        schema = packet['response_schema']
        array = schema['properties']['answers']
        assert schema['additionalProperties'] is array['items']['additionalProperties'] is False, case_id
        assert array['minItems'] == array['maxItems'] == 6, case_id
        assert set(array['items']['properties']['id']['enum']) == questions.keys(), case_id
        assert 'minItems' not in source['prompts']['texts']['review.schema.json']['properties']['answers'], case_id
        assert {'A-P00', 'P-P00'} <= set(questions['materials']['allowed_refs']), case_id
        assert packet['sources']['A-P00']['value'] == candidate['items']['P00'], case_id
        assert packet['sources']['P-P00']['source'] == 'passport', case_id
        for question in questions.values():
            allowed = question['allowed_refs']
            assert len(allowed) == len(set(allowed)) and set(allowed) <= packet['sources'].keys(), case_id
        answers = [{'id': key, 'result': 'clear'} for key in questions]
        assert substantive_review.evaluate(source, candidate, {'answers': answers})['admitted'], case_id

    expected_cases = {f'CASE.{role}.{position:02d}'
                      for role, count in (('SPEC', 9), ('STUD', 5))
                      for position in range(1, count + 1)}
    assert observed_cases == expected_cases
