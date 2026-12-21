"""Управляемый ответ проверяет протокол и расчёт, без оценки содержания."""
import json

from Api.m8_results import PROGRAM_PARTIAL_CONTRACT
from tests.assessment_report_fixture import ControlledReportGateway, process_registered_report


class OneReplyReportGateway(ControlledReportGateway):
    """Ограничение и цитата по выданным идентификаторам, без внешнего API."""

    def chat(self, messages, **kwargs):
        body = json.loads(messages[1]['content'])
        if 'candidate' in body:
            return super().chat(messages, **kwargs)
        partial = body['partial_result']
        reasons = partial['limitation_reasons']
        claims = []
        if partial['contract_version'] == PROGRAM_PARTIAL_CONTRACT:
            assert not any(reason['code'] == 'written_coverage' for reason in reasons)
            for basis in body['bases']:
                rationale = basis.get('rationale')
                if isinstance(rationale, str) and rationale.strip() and (
                    basis['fragments'] or basis.get('outcome') == 'L0'
                ):
                    claims.append({'kind': 'explanation', 'skill_ids': [basis['skill_id']],
                                   'basis_refs': [basis['ref']], 'text': rationale.strip(),
                                   'limitation_refs': [], 'context_refs': []})
                    break
            if not claims and reasons:
                claims.append(self._limitation_claim(body, reasons[0]['message']))
        else:
            scope, = [item['message'] for item in reasons if item['code'] == 'written_coverage']
            claims.append(self._limitation_claim(body, scope))

        summary = [0] if claims else []
        if any(basis['fragments'] for basis in body['bases']):
            claims.extend(json.loads(super().chat(messages, **kwargs))['claims'])
        return json.dumps({'summary_claim_indexes': summary, 'claims': claims})

    @staticmethod
    def _limitation_claim(body, message):
        source_ref, = [key for key, text in body['limitation_catalog'].items() if text == message]
        return {'kind': 'limitation', 'skill_ids': [body['bases'][0]['skill_id']], 'basis_refs': [],
                'source_ref': source_ref, 'limitation_refs': [], 'context_refs': []}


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
