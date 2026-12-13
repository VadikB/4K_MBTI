"""Технические бюджеты повторов Assessment по типу сбоя."""
from Api.llm.contracts import LlmCapacityError, LlmGatewayError


def provider_failure_kind(exc):
    if isinstance(exc, LlmCapacityError):
        return 'transport'
    if isinstance(exc, LlmGatewayError):
        attempts = exc.provider.get('transport_attempts') or []
        last = attempts[-1] if attempts else {}
        status = last.get('status', 0)
        if last.get('outcome') in {'timeout', 'network_error'} or (
            last.get('outcome') == 'http_error' and isinstance(status, int) and (status == 429 or 500 <= status < 600)
        ):
            return 'transport'
        if last.get('outcome') in {'truncated', 'empty_response'}:
            return 'response'
    return 'permanent'


def next_attempt(payload, feedback, attempt_token, *, prefix='m6'):
    """Одна коррекция ответа и один временный повтор в текущем цикле."""
    if not feedback:
        return None, False
    transport = f'{prefix}_transport_retried'
    repair = f'{prefix}_repair'
    if feedback['class'] == 'transport' and not payload.get(transport):
        return {**payload, transport: True}, True
    if feedback['class'] in {'response', 'reassessment'} and not payload.get(repair):
        return {**payload, repair: feedback, f'{repair}_attempt_token': str(attempt_token)}, False
    return None, False
