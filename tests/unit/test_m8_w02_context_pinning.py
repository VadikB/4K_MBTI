import json

import pytest

from Api import m8_descriptive_report as description
from Api.assessment import results as assessment_results
from test_m8_descriptive_report import inputs
from tests.assessment_report_fixture import ControlledReportGateway


@pytest.mark.parametrize('previous_wire_recorded', [False, True])
def test_first_historical_report_uses_plan_version_even_for_current_profile_shape(previous_wire_recorded):
    result, resolved = inputs()
    payload = result['results']
    profile = payload['personalized_profile_snapshot']['content']
    caveat = 'Итог утверждает руководитель.'
    profile['user_context'].update({
        'regular_tasks': 'я' * 1000 + caveat,
        'decision_situations': 'Рекомендую решение.',
        'constraints_and_interactions': 'Согласую ограничения.',
        'acquaintance_answers': {'schema_variant': 'corporate'},
    })
    assert description.freeze_w02_wire(profile)['m8_descriptive_wire']['version'] == '1.1.0'
    old_plan = {'schema_version': 1, 'profile': {'content': profile}}
    payload.update(results_version='assessment-results/1.0.0', plan=old_plan,
                   report_dependencies=assessment_results.freeze_report_dependencies(old_plan))
    if not previous_wire_recorded:
        payload['report_dependencies']['paths'].pop('wire')
        payload['report_dependencies'].pop('wire_contract')
    wire = assessment_results.report_wire_package(result, description.PACKAGE)

    class Capture(ControlledReportGateway):
        def __init__(self):
            self.contexts = []

        def chat(self, messages, **kwargs):
            body = json.loads(messages[1]['content'])
            self.contexts.append(body.get('evidence', body)['context'])
            return super().chat(messages, **kwargs)

    gateway = Capture()
    report = description.generate(result, resolved, wire_package=wire, gateway=gateway)

    assert report['status'] == 'ready'
    assert wire[1]['version'] == '1.0.0'
    assert gateway.contexts == [report['input']['context']] * 2
    assert report['input']['context'][0]['text'] == 'я' * 1000
    assert profile['user_context']['regular_tasks'].endswith(caveat)


@pytest.mark.parametrize('replace_with_legacy', [False, True])
def test_report_cannot_downgrade_pinned_full_context(replace_with_legacy):
    _, full_wire_ref = description.load_wire_package(description.WIRE_FULL_W02_PACKAGE)
    plan = {'m8_descriptive_wire': full_wire_ref}
    dependencies = assessment_results.freeze_report_dependencies(plan)
    good = {'results': {'results_version': 'assessment-results/1.0.0', 'plan': plan,
                        'report_dependencies': dependencies}}
    assert assessment_results.report_wire_package(good, description.PACKAGE)[1] == full_wire_ref

    if replace_with_legacy:
        good['results']['report_dependencies'] = assessment_results.freeze_report_dependencies()
    else:
        dependencies.pop('wire_contract')
        dependencies['paths'].pop('wire')
    with pytest.raises(ValueError, match='ASSESSMENT_REPORT_DEPENDENCY_CHANGED'):
        assessment_results.report_wire_package(good, description.PACKAGE)


def test_technical_corrections_resend_the_same_full_context_for_each_stage():
    result, resolved = inputs()
    snapshot = result['results']['personalized_profile_snapshot']['content']['user_context']
    caveat = 'Итог утверждает руководитель.'
    snapshot.update(regular_tasks='я' * 1100 + caveat, decision_situations='Согласую сроки',
                    constraints_and_interactions='Согласую изменения')
    wire = description.load_wire_package(description.WIRE_FULL_W02_PACKAGE)

    class CorrectOnce(ControlledReportGateway):
        def __init__(self):
            self.contexts = []

        def chat(self, messages, **kwargs):
            body = json.loads(messages[1]['content'])
            semantic = 'candidate' in body
            self.contexts.append((semantic, body.get('evidence', body)['context']))
            if not kwargs['routing_key'].endswith(':technical-correction'):
                return '{"claim_decisions":[],"summary_decisions":[]}' if semantic else '{}'
            return super().chat(messages, **kwargs)

    gateway = CorrectOnce()
    report = description.generate(result, resolved, wire_package=wire, gateway=gateway)
    assert report['status'] == 'ready', report.get('failure_code')
    assert [semantic for semantic, _ in gateway.contexts] == [False, False, True, True]
    assert all(context == report['input']['context'] for _, context in gateway.contexts)
    assert report['input']['context'][0]['text'].endswith(caveat)
