"""Адресная диагностика М6. В очередь попадают коды и ссылки на попытки."""
from hashlib import sha256
from json import JSONDecodeError, loads

from pydantic import ValidationError
from Api.assessment.m6_result import (
    DECISION_VERSIONS, RECOVERY_VERSIONS, ResponseIssue, VerifiedRepairDecision, canonicalize, decision_fields,
)
from Api.assessment.validation import require
from Api.assessment.llm_retry import next_attempt, provider_failure_kind

_MAX_DIAGNOSTICS = 32
_FIELDS = {'outcome', 'level', 'decision', 'opportunity', 'status', 'basis', 'history_ids',
           'fragments', 'turn_id', 'quote', 'fragment_id', 'last_fragment_id', 'rationale', 'action_proof', 'manifestation', 'object_quote', 'object_identified'}
_EXPECTED = {
    'extra_forbidden': 'return only fields declared in the schema',
    'missing': 'include the required field from the schema',
    'string_too_short': 'supply a non-empty string',
    'too_short': 'include evidence required for this outcome',
    'string_type': 'return a JSON string',
    'list_type': 'return a JSON array',
    'model_type': 'return a JSON object',
    'literal_error': 'use an allowed value from the schema',
}


def uses_wire_recovery(source):
    return source and source['mechanism']['ref']['version'] in RECOVERY_VERSIONS


def decode_wire(content):
    """Проверить узкий случай отделившегося последнего свойства объекта."""
    from Api.assessment.wire_projection import collapse_identical_json_keys

    try:
        return collapse_identical_json_keys(content)
    except JSONDecodeError as error:
        if error.msg != 'Extra data' or content[error.pos] != ',':
            raise
        # Предшествующее значение полностью разобрано JSON-декодером.
        head, audit = collapse_identical_json_keys(content[:error.pos])
        try:
            tail, tail_audit = collapse_identical_json_keys('{' + content[error.pos + 1:])
        except ValueError:
            raise error from None
        if not isinstance(head, dict) or len(tail) != 1 or tail_audit or head.keys() & tail.keys():
            raise
        return {**head, **tail}, [*audit, {
            'kind': 'reattached_final_property',
            'offset': error.pos,
            'raw_sha256': sha256(content.encode()).hexdigest(),
        }]


def previous_wire(source, repair, value):
    if not repair:
        return value
    feedback = repair['m6_repair']
    if feedback['class'] == 'reassessment':
        return None
    if 'previous_decision' in feedback:
        previous = feedback['previous_decision']
        if 'opportunity' not in previous:
            # Старые квитанции уже подтверждали уровень и фрагменты, но не содержали опор.
            verified = _verified_decision(value, source)
            require(verified is not None and all(verified.get(key) == item for key, item in previous.items()),
                    'M6_REPAIR_SOURCE_CHANGED')
            previous = verified
        return VerifiedRepairDecision(previous)
    if uses_wire_recovery(source):
        return None
    return value


def response_feedback(exc, content, source=None):
    if isinstance(exc, ValidationError):
        code = 'M6_OUTPUT_SCHEMA_INVALID'
        issues = [{
            'path': [part for part in error['loc'] if isinstance(part, int) or part in _FIELDS],
            'code': error['type'],
            'expected': _EXPECTED.get(error['type'], 'follow the response schema'),
        } for error in exc.errors(include_input=False, include_context=False, include_url=False)[:_MAX_DIAGNOSTICS]]
    elif isinstance(exc, ResponseIssue):
        code, issues = str(exc), [exc.issue]
    elif isinstance(exc, JSONDecodeError) or str(exc) == 'AS_DUPLICATE_JSON_FIELD':
        code = 'M6_OUTPUT_JSON_INVALID'
        issues = [{'path': [], 'code': code, 'expected': 'return exactly one JSON object with unique keys'}]
    elif uses_wire_recovery(source) and str(exc) in {
        'M6_OPPORTUNITY_REFERENCE_INVALID', 'M6_RATIONALE_REQUIRED',
        'M6_LEVEL_REQUIRES_OPPORTUNITY', 'M6_LEVEL_REQUIRES_FRAGMENTS',
        'M6_EMPTY_L0_REQUIRES_EPISODE', 'M6_NO_OPPORTUNITY_INCONSISTENT',
        'M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS', 'M6_RECORDING_OR_PROCESSING_INCOMPLETE',
    }:
        code = str(exc)
        issues = [{'path': [], 'code': code, 'expected': 'reassess the decision against the recorded episode'}]
    else:
        return None
    if uses_wire_recovery(source) and isinstance(exc, JSONDecodeError):
        issues[0]['parser'] = {'message': exc.msg, 'line': exc.lineno,
                               'column': exc.colno, 'offset': exc.pos}
    return {'class': 'response', 'code': code, 'issues': issues,
            'previous_response_sha256': sha256((content if isinstance(content, str) else '').encode()).hexdigest()}


def _verified_decision(value, source):
    if not isinstance(value, dict):
        return None
    linked = source['mechanism']['ref']['version'] in DECISION_VERSIONS
    decision = decision_fields(value.get('decision')) if linked and isinstance(value.get('decision'), str) else value
    if decision.get('outcome') != 'level' or decision.get('level') not in ('L0', 'L1', 'L2', 'L3'):
        return None
    allowed = {'opportunity', 'fragments', 'rationale', 'action_proof'}
    allowed.update({'decision'} if linked else {'outcome', 'level'})
    projected = {key: item for key, item in value.items() if key in allowed}
    try:
        accepted = canonicalize(projected, source)
    except ValueError:
        return None

    previous = {
        'outcome': accepted['outcome'],
        'level': accepted['level'],
        'fragments': projected['fragments'],
        'opportunity': {'history_ids': accepted['opportunity']['history_ids']},
    }
    if accepted['level'] == 'L0' and 'action_proof' in projected:
        previous['action_proof'] = {'manifestation': projected['action_proof']['manifestation']}
    return previous


def factual_feedback(feedback, content, source):
    """Only keep the previous decision when the defect does not challenge its evidence."""
    if not feedback or feedback['class'] != 'response':
        return feedback
    try:
        value = loads(content or '')
    except (ValueError, TypeError):
        value = None
    if feedback['code'] == 'M6_OUTPUT_SCHEMA_INVALID' and all(
        issue['code'] == 'extra_forbidden' for issue in feedback['issues']
    ):
        previous = _verified_decision(value, source)
        if previous is not None:
            return {**feedback, 'previous_decision': previous}
    if uses_wire_recovery(source):
        if feedback['code'] == 'M6_OUTPUT_JSON_INVALID':
            return feedback
        structural = {'missing', 'extra_forbidden', 'string_type', 'list_type',
                      'model_type', 'dict_type', 'int_type', 'bool_type', 'model_attributes_type'}
        if feedback['code'] == 'M6_OUTPUT_SCHEMA_INVALID' and all(
            issue['code'] in structural for issue in feedback['issues']
        ):
            return feedback
    return {**feedback, 'class': 'reassessment'}


def provider_feedback(exc, source=None):
    sent = getattr(exc, 'sent', {}) or {}
    if sent.get('input_audit', {}).get('status') == 'invalid':
        return {'class': 'permanent', 'code': 'M6_RESEARCH_INPUT_MISMATCH'}
    kind = provider_failure_kind(exc)
    if kind == 'response':
        feedback = response_feedback(JSONDecodeError('incomplete', '', 0), exc.response_content, source)
        if uses_wire_recovery(source):
            feedback['issues'][0]['transport_outcome'] = exc.provider['transport_attempts'][-1]['outcome']
        return feedback
    return {'class': kind, 'code': 'M6_PROVIDER_TEMPORARY' if kind == 'transport' else 'M6_PROVIDER_FAILED'}
