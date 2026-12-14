"""Адресная диагностика М6. В очередь попадают коды и ссылки на попытки."""
from hashlib import sha256
from json import JSONDecodeError, loads

from pydantic import ValidationError
from Api.assessment.m6_result import ResponseIssue, canonicalize, decision_fields, FRAGMENT_DECISION_VERSION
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


def response_feedback(exc, content):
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
    else:
        return None
    return {'class': 'response', 'code': code, 'issues': issues,
            'previous_response_sha256': sha256((content or '').encode()).hexdigest()}


def factual_feedback(feedback, content, source):
    """Only keep the previous decision when the defect does not challenge its evidence."""
    if not feedback or feedback['class'] != 'response':
        return feedback
    try:
        value = loads(content or '')
    except (ValueError, TypeError):
        value = None
    outcome = value.get('outcome') if isinstance(value, dict) else None
    level = value.get('level') if isinstance(value, dict) else None
    linked_decision = source['mechanism']['ref']['version'] == FRAGMENT_DECISION_VERSION
    if linked_decision and isinstance(value, dict) and isinstance(value.get('decision'),str):
        decision = decision_fields(value['decision'])
        outcome, level = decision['outcome'], decision['level']
    # Invalid evidence, opportunity or assessment fields need an independent decision.
    technical = outcome == 'level' and level in ('L0', 'L1', 'L2', 'L3') and (
        feedback['code'] == 'M6_OUTPUT_SCHEMA_INVALID'
        and all(issue['code'] == 'extra_forbidden' for issue in feedback['issues'])
    )
    if technical:
        allowed = {'opportunity', 'fragments', 'rationale', 'action_proof'}
        allowed.update({'decision'} if linked_decision else {'outcome', 'level'})
        projected = {key: item for key, item in value.items() if key in allowed}
        try:
            canonicalize(projected, source)
        except ValueError:
            pass
        else:
            previous = {'outcome': outcome, 'level': level, 'fragments': projected['fragments']}
            return {**feedback, 'previous_decision': previous}
    return {**feedback, 'class': 'reassessment'}


def provider_feedback(exc):
    kind = provider_failure_kind(exc)
    if kind == 'response':
        return response_feedback(JSONDecodeError('incomplete', '', 0), exc.response_content)
    return {'class': kind, 'code': 'M6_PROVIDER_TEMPORARY' if kind == 'transport' else 'M6_PROVIDER_FAILED'}
