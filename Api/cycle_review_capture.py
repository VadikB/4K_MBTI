"""Write provider evidence in its own transaction before application validation."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from Api import cycle_review_store as store


@dataclass(frozen=True)
class Scope:
    run_no: str
    factory: object
    refs: dict


_scope = ContextVar("cycle_review_scope", default=None)
_attempt = ContextVar("cycle_review_attempt", default=None)


@contextmanager
def observing(run, factory, **refs):
    scope = Scope(run["run_no"], factory, refs) if run is not None else None
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def scoped(**refs):
    current = _scope.get()
    if current is None:
        yield
    else:
        with observing({"run_no": current.run_no}, current.factory, **{**current.refs, **refs}):
            yield


def record(kind, body, **refs):
    scope = _scope.get()
    if scope is None:
        return None
    with scope.factory() as connection:
        return store.append(connection, scope.run_no, kind, {**scope.refs, **refs}, body)


def record_exchange(kind, messages, details, **refs):
    scope = _scope.get()
    if scope is None:
        return None
    with scope.factory() as connection:
        scope_refs = {**scope.refs, **refs}
        if messages is not None:
            scope_refs["messages"] = [
                {**{key: value for key, value in message.items() if key != "content"},
                 **({"content_sha256": store.put(connection, scope.run_no, message["content"])}
                    if "content" in message else {})}
                for message in messages
            ]
        return store.append(connection, scope.run_no, kind, scope_refs, details)


def invoke(gateway, messages, *, role, trace=False, capture_refs=None, **options):
    call = gateway.chat_with_trace if trace else gateway.chat
    if _scope.get() is None:
        return call(messages, **options)
    request_key = options.get("routing_key")
    refs = {**(capture_refs or {}), "role": role, "request_key": request_key}
    parameters = {key: options[key] for key in ("temperature", "timeout_seconds", "max_tokens", "response_format",
                                               "thinking") if key in options}
    attempt_id = record_exchange("request_prepared", messages,
                                  {"model": getattr(gateway, "model", None), "parameters": parameters}, **refs)
    token = _attempt.set(attempt_id)
    try:
        result = call(messages, **options)
    except Exception as exc:
        _response(getattr(exc, "sent", {}), getattr(exc, "provider", {}), getattr(exc, "response_content", None),
                  type(exc).__name__, attempt_id)
        raise
    else:
        if trace:
            _response(getattr(result, "sent", {}), getattr(result, "provider", {}), result.content, "received", attempt_id)
        else:
            _response({}, {}, result, "received", attempt_id)
        return result
    finally:
        _attempt.reset(token)


def _response(sent, provider, content, status, attempt_id):
    sent = sent or {}
    provider = provider or {}
    record_exchange("provider_result", sent.get("messages"), {
        "response_content": content,
        "status": status,
        "model": sent.get("model"),
        "provider": {key: provider[key] for key in ("model", "request_id", "revision", "finish_reason",
                     "usage", "queue_wait_ms", "transport_attempts") if key in provider},
    }, attempt_id=attempt_id)


def transport_started(number, sent, timeout):
    attempt_id = _attempt.get()
    if attempt_id is not None:
        record_exchange("transport_started", sent.get("messages"), {
            "provider": sent.get("provider"), "model": sent.get("model"),
            "gateway_version": sent.get("gateway_version"), "contract": sent.get("contract"),
            "parameters": {**sent.get("parameters", {}), "effective_timeout_seconds": timeout},
        }, attempt_id=attempt_id, transport_attempt=number)


def transport_finished(number, outcome, content=None, **details):
    attempt_id = _attempt.get()
    if attempt_id is not None:
        record("transport_finished", {"outcome": outcome, "response_content": content, **details},
               attempt_id=attempt_id, transport_attempt=number)

def _review_results(tester):
    return {key: tester[key] for key in ("protocol", "review_source", "review_skipped", "review_statuses",
            "independent_checks", "candidate_checksum") if key in tester}


def record_preparation(generated):
    if _scope.get() is None:
        return
    facts = {key: generated[key] for key in ("candidate_as", "candidate_checksum", "admission_decision",
             "deterministic_validation", "compiled_case_checksum") if key in generated}
    facts["tester"] = _review_results(generated["tester"])
    if repair := generated.get("repair"):
        facts["repair"] = {key: repair[key] for key in ("original_candidate_as", "original_candidate_checksum",
                           "original_deterministic_validation", "outcome") if key in repair}
        facts["repair"]["original_tester"] = _review_results(repair["original_tester"])
    record("as_prepared", facts)


def admission_projection(decision):
    """Reuse the saved verdicts and references, with provider messages in call records."""
    fields = ("indicator_id", "schema_version", "reason_code", "considered_revision_ids", "included_revision_ids",
              "excluded_revision_ids", "interpretable_revision_ids", "numeric_admissible",
              "interpretation_admissible", "sufficiency", "source", "mechanism_ref", "processing_status")
    result = {key: decision[key] for key in fields if key in decision}
    row_fields = ("revision_id", "status", "reason_code", "rationale", "refs", "limitations", "output_checksum")
    result["individual"] = [{key: row[key] for key in row_fields if key in row}
                            for row in decision.get("individual", ())]
    joint = decision.get("joint") or {}
    result["joint"] = {key: joint[key] for key in row_fields if key in joint}
    return result
