"""Контракт действий для новых письменных оценок."""

import re

from Api.assessment import addressing
from Api.assessment.validation import require


CONTRACT = 'written-submission/1'
EMPTY = 'empty_submission'
SKIPPED = 'participant_skipped'
TEXT = 'explicit_submission'
CONFIRMATIONS = {'submit': 'answer', 'skip': 'skip', 'finish': 'finish'}

# Unicode 17 Default_Ignorable_Code_Point (DerivedCoreProperties.txt).
# Match assessment-run.js: whitespace, controls, default-ignorables and braille blank.
_INVISIBLE_TEXT = re.compile(
    r'[\s\x00-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f-\u1160'
    r'\u17b4-\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f'
    r'\u2800\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8'
    r'\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]*'
)


def has_answer_text(text):
    return _INVISIBLE_TEXT.fullmatch(text) is None


def freeze():
    return {'submission_contract': CONTRACT}


def enabled(plan):
    return addressing.one_reply(plan) and plan.get('submission_contract') == CONTRACT


def validate_command(row, situation, request, draft):
    kind = request['kind']
    if kind == 'submit':
        text = request.get('text')
        require(isinstance(text, str), 'ASSESSMENT_TEXT_REQUIRED')
        confirmation = 'answer' if has_answer_text(text) else 'empty'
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
