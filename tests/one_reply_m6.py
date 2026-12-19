"""Управляемый ответ проверяет протокол и расчёт, без оценки содержания."""
import json

from tests.assessment_report_fixture import ControlledReportGateway, process_registered_report


class OneReplyReportGateway(ControlledReportGateway):
    """Ограничение и цитата по выданным идентификаторам, без внешнего API."""

    def chat(self, messages, **kwargs):
        body = json.loads(messages[1]['content'])
        if 'candidate' in body:
            return super().chat(messages, **kwargs)
        scope, = [item['message'] for item in body['partial_result']['limitation_reasons']
                  if item['code'] == 'written_coverage']
        ref, = [key for key, text in body['limitation_catalog'].items() if text == scope]
        limitation = {'kind': 'limitation', 'skill_ids': [body['bases'][0]['skill_id']],
                      'basis_refs': [], 'source_ref': ref, 'limitation_refs': [], 'context_refs': []}
        claims = [limitation]
        if any(basis['fragments'] for basis in body['bases']):
            claims.extend(json.loads(super().chat(messages, **kwargs))['claims'])
        return json.dumps({'summary_claim_indexes': [0], 'claims': claims})


def publish_registered_result(connect, saved, *, at):
    from Api.assessment import results
    from tests.assessment_report_fixture import publish_registered_result as publish_other

    if saved['results']['plan'].get('execution', {}).get('contract') != 'one_reply_v1':
        return publish_other(connect, saved, at=at)
    process_registered_report(connect, saved, at=at, gateway=OneReplyReportGateway())
    with connect() as connection:
        published = results.latest_report(connection, saved['assessment_id'])
        assert published['results_revision_id'] == saved['revision_id']
        assert published['c67']['descriptive']['summary']
        return published


def evaluate(request, job, *, decision='L2'):
    assert job['kind'] == 'm6_indicator'
    source = json.loads(request[1]['content'].split('\n')[-1])
    history = source['as']['recording']['history']
    material = next(h for h in history if h['kind'] == 'material')
    assert source['observation']['boundary_history_id'] in source['allowed_refs']['history_ids']
    assert source['target']['Условие'] and source['target']['Самостоятельное действие']
    absent = decision == 'no_opportunity'
    omission = decision == 'L0'
    fragments = [] if absent or omission else [
        {'fragment_id': source['participant_fragments'][0]['fragments'][0][0]}]
    answer = {
        'decision': decision,
        'opportunity': {'status': 'absent' if absent else 'present',
                        'basis': 'Синтетическое условие по выданному материалу.',
                        'history_ids': [material['id']]},
        'fragments': fragments,
        'rationale': ('Отсутствует действие из условия в полной записи.' if omission
                      else 'Контрольный исход для проверки расчёта.'),
        'action_proof': {
            'manifestation': ('none' if absent else 'absent_in_complete_episode' if omission else 'partial'),
            'object_identified': bool(fragments),
        },
    }
    return {'content': json.dumps(answer, ensure_ascii=False), 'provider': {'controlled': True},
            'sent': {'messages': request}}


def evaluate_mixed(request, job):
    source = json.loads(request[1]['content'].split('\n')[-1])
    indicator = source['target']['indicator_id']
    decision = 'L2'
    if indicator.startswith('K2.'):
        decision = 'no_opportunity'
    if indicator == 'K3.I06':
        decision = {'CASE.SPEC.04': 'L0', 'CASE.SPEC.05': 'L3',
                    'CASE.SPEC.07': 'insufficient_data'}[source['as']['case']['id']]
    return evaluate(request, job, decision=decision)
