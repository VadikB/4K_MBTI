"""Техническая политика М8 на границе HTTP. Размер тела служит для наблюдения."""
import json
import re
from http.client import HTTPException


POLICY = "m8-input-policy/1"
PROVIDER_BODY_LIMIT = "M8_DESCRIPTION_PROVIDER_BODY_LIMIT"
PROVIDER_CONTEXT_LIMIT = "M8_DESCRIPTION_PROVIDER_CONTEXT_LIMIT"
PROVIDER_DIAGNOSTIC_LIMIT = "M8_DESCRIPTION_PROVIDER_DIAGNOSTIC_LIMIT"
TERMINAL_ERRORS = frozenset({PROVIDER_BODY_LIMIT, PROVIDER_CONTEXT_LIMIT, PROVIDER_DIAGNOSTIC_LIMIT})

# Читаем целый JSON диагностики в фиксированном бюджете памяти. При его
# исчерпании останавливаем работу с отдельной причиной, без разбора префикса.
ERROR_ENVELOPE_BYTES = 64 * 1024
_CONTEXT_LENGTH_MESSAGE = re.compile(
    r"This model's maximum context length is (\d{1,12}) tokens\. "
    r"However, you requested (\d{1,12}) tokens(?:[. (].*)?", re.ASCII,
)


def provider_input_error(error):
    """Вернуть только устойчивый код. Тело ответа поставщика не сохраняется."""
    if error.headers is not None and error.headers.get("Retry-After") is not None:
        return None
    if error.code == 413:
        return PROVIDER_BODY_LIMIT
    if error.code not in (400, 422) or error.fp is None:
        return None
    try:
        payload = error.read(ERROR_ENVELOPE_BYTES + 1)
        if len(payload) > ERROR_ENVELOPE_BYTES:
            return PROVIDER_DIAGNOSTIC_LIMIT
        envelope = json.loads(payload)
    except RecursionError:
        return PROVIDER_DIAGNOSTIC_LIMIT
    except (ValueError, OSError, HTTPException):
        return None
    detail = envelope.get("error") if isinstance(envelope, dict) else None
    if not isinstance(detail, dict):
        return None
    if detail.get("code") == "context_length_exceeded":
        return PROVIDER_CONTEXT_LIMIT
    message = detail.get("message")
    match = _CONTEXT_LENGTH_MESSAGE.fullmatch(message) if isinstance(message, str) else None
    if match and int(match[2]) > int(match[1]):
        return PROVIDER_CONTEXT_LIMIT
    return None


def receipt(*, stage, attempt, transport, result):
    attempts = [{"attempt": item["attempt"], "outcome": item["outcome"],
                 **({"http_status": item["status"]} if type(item.get("status")) is int else {})}
                for item in transport.get("attempts", ())]
    dispatched = transport.get("dispatched")
    if dispatched and len(attempts) < dispatched:
        attempts.append({"attempt": dispatched, "outcome": "unknown"})
    if attempts and type(transport.get("http_status")) is int:
        attempts[-1].setdefault("http_status", transport["http_status"])
    return {"stage": stage, "attempt": attempt, "actual_bytes": transport.get("actual_bytes"),
            "dispatched": dispatched, "transport_attempts": attempts, "result": result}
