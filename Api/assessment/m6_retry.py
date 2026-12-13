"""Адресная диагностика М6. В очередь попадают коды и ссылки на попытки."""
from hashlib import sha256
from json import JSONDecodeError

from pydantic import ValidationError
from Api.assessment.m6_result import ResponseIssue
from Api.llm.contracts import LlmCapacityError, LlmGatewayError

_MAX_DIAGNOSTICS = 32
_FIELDS = {'outcome', 'level', 'opportunity', 'status', 'basis', 'history_ids',
           'fragments', 'turn_id', 'quote', 'rationale'}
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


def provider_feedback(exc):
    if isinstance(exc, LlmCapacityError):
        return {'class': 'transport', 'code': 'M6_PROVIDER_TEMPORARY'}
    if isinstance(exc, LlmGatewayError):
        attempts = exc.provider.get('transport_attempts') or []
        last = attempts[-1] if attempts else {}
        status = last.get('status', 0)
        if last.get('outcome') in {'timeout', 'network_error'} or (
            last.get('outcome') == 'http_error' and isinstance(status, int) and (status == 429 or 500 <= status < 600)
        ):
            return {'class': 'transport', 'code': 'M6_PROVIDER_TEMPORARY'}
        if last.get('outcome') in {'truncated', 'empty_response'}:
            return response_feedback(JSONDecodeError('incomplete', '', 0), exc.response_content)
    return {'class': 'permanent', 'code': 'M6_PROVIDER_FAILED'}


def next_attempt(payload, feedback, attempt_token):
    """Отдельные бюджеты: одна коррекция ответа и один временный повтор."""
    if not feedback:
        return None, False
    if feedback['class'] == 'transport' and not payload.get('m6_transport_retried'):
        return {**payload, 'm6_transport_retried': True}, True
    if feedback['class'] == 'response' and not payload.get('m6_repair'):
        return {**payload, 'm6_repair': feedback, 'm6_repair_attempt_token': str(attempt_token)}, False
    return None, False
