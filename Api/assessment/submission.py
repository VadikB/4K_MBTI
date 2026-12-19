"""Контракт действий для новых письменных оценок."""

from Api.assessment import addressing
from Api.assessment.validation import require


CONTRACT = 'written-submission/1'
EMPTY = 'empty_submission'
SKIPPED = 'participant_skipped'
TEXT = 'explicit_submission'
CONFIRMATIONS = {'submit': 'answer', 'skip': 'skip', 'finish': 'finish'}


def freeze():
    return {'submission_contract': CONTRACT}


def enabled(plan):
    return addressing.one_reply(plan) and plan.get('submission_contract') == CONTRACT


def validate_command(row, situation, request, draft):
    kind = request['kind']
    if kind == 'submit':
        text = request.get('text')
        require(isinstance(text, str), 'ASSESSMENT_TEXT_REQUIRED')
        confirmation = 'answer' if text.strip() else 'empty'
    else:
        confirmation = CONFIRMATIONS[kind]
    require(request.get('confirmation') == confirmation, 'ASSESSMENT_CONFIRMATION_REQUIRED')
    require(request.get('expected_state') == row['status'], 'ASSESSMENT_REVISION_CONFLICT')
    if situation is None:
        require(request.get('situation_id') is None, 'ASSESSMENT_SITUATION_SCOPE_CONFLICT')
        return
    require(request.get('situation_id') == str(situation['situation_id']),
            'ASSESSMENT_SITUATION_SCOPE_CONFLICT')
    require(request.get('expected_revision') == situation['revision'], 'ASSESSMENT_REVISION_CONFLICT')
    if situation['state'] != 'active':
        return
    expected = request.get('draft_version')
    actual = draft.get('version', 0)
    # The browser may submit a newer edit while its own previous PUT is settling.
    predecessor = request.get('draft_predecessor_id')
    matches_own_put = (type(expected) is int and actual == expected + 1 and
                       predecessor is not None and predecessor == draft.get('edit_id'))
    require(expected == actual or matches_own_put, 'DRAFT_VERSION_CONFLICT')


def absence_reason(reason):
    if reason == EMPTY:
        return 'no_answer_text'
    if reason == SKIPPED:
        return 'skipped'
    return 'interrupted'


ABSENCE_LABELS = {
    'no_answer_text': 'Нет текста ответа',
    'skipped': 'Ситуация пропущена',
    'interrupted': 'Ситуация прервана',
    'not_presented': 'Ситуация не предъявлялась',
}


def unassessed(indicator_id, reason):
    return {'indicator_id': indicator_id, 'reason': reason, 'level': None,
            'label': ABSENCE_LABELS[reason]}
