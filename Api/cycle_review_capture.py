"""Write provider evidence in its own transaction before application validation."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from Api import cycle_review_store as store


@dataclass(frozen=True)
class Scope:
    run_no: str
    factory: object
    refs: dict
    provenance_cache: dict = field(default_factory=dict)


_scope = ContextVar("cycle_review_scope", default=None)
_attempt = ContextVar("cycle_review_attempt", default=None)
_last_attempt = ContextVar("cycle_review_last_attempt", default=None)


def is_recording():
    return _scope.get() is not None


def last_attempt_id():
    return _last_attempt.get()


def record_processing(body, *, attempt_id, **refs):
    if attempt_id is not None:
        record("model_validation", body, attempt_id=attempt_id, **refs)


@contextmanager
def observing(run, factory, *, provenance_cache=None, **refs):
    scope = Scope(run["run_no"], factory, refs, {} if provenance_cache is None else provenance_cache) if run is not None else None
    token = _scope.set(scope)
    last = _last_attempt.set(None)
    try:
        yield
    finally:
        _last_attempt.reset(last)
        _scope.reset(token)


@contextmanager
def scoped(**refs):
    current = _scope.get()
    if current is None:
        yield
    else:
        with observing({"run_no": current.run_no}, current.factory,
                       provenance_cache=current.provenance_cache, **{**current.refs, **refs}):
            yield


def record(kind, body, **refs):
    scope = _scope.get()
    if scope is None:
        return None
    with scope.factory() as connection:
        return record_in(connection, kind, body, **refs)


def record_in(connection, kind, body, **refs):
    scope = _scope.get()
    if scope is not None:
        return store.append(connection, scope.run_no, kind, {**scope.refs, **refs}, body)
    return None


def record_exchange(kind, messages, details, **refs):
    scope = _scope.get()
    if scope is None:
        return None
    with scope.factory() as connection:
        scope_refs = {**scope.refs, **refs}
        if messages is not None:
            from Api import cycle_review_provenance

            scope_refs["provenance"] = cycle_review_provenance.capture(
                connection, scope.run_no, scope_refs, messages, cache=scope.provenance_cache,
            )
            scope_refs["messages"] = [
                {**{key: value for key, value in message.items() if key != "content"},
                 **({"content_sha256": store.put(connection, scope.run_no, message["content"])}
                    if "content" in message else {})}
                for message in messages
            ]
        return store.append(connection, scope.run_no, kind, scope_refs, details)


def invoke(gateway, messages, *, role, trace=False, capture_refs=None, capture_content=True, **options):
    call = gateway.chat_with_trace if trace else gateway.chat
    if _scope.get() is None:
        return call(messages, **options)
    request_key = options.get("routing_key")
    refs = {**(capture_refs or {}), "role": role, "request_key": request_key}
    parameters = {key: options[key] for key in ("temperature", "timeout_seconds", "max_tokens", "response_format",
                                               "thinking") if key in options}
    attempt_id = record_exchange("request_prepared", messages if capture_content else None,
                                  {"model": getattr(gateway, "model", None), "parameters": parameters}, **refs)
    _last_attempt.set(attempt_id)
    token = _attempt.set({"attempt_id": attempt_id, "role": role, "request_key": request_key,
                          "capture_content": capture_content})
    try:
        result = call(messages, **options)
    except Exception as exc:
        _response(getattr(exc, "sent", {}), getattr(exc, "provider", {}), getattr(exc, "response_content", None),
                  type(exc).__name__)
        raise
    else:
        if trace:
            _response(getattr(result, "sent", {}), getattr(result, "provider", {}), result.content, "received")
        else:
            _response({}, {}, result, "received")
        return result
    finally:
        _attempt.reset(token)


def _response(sent, provider, content, status):
    sent = sent or {}
    provider = provider or {}
    refs = dict(_attempt.get())
    capture_content = refs.pop("capture_content")
    record_exchange("provider_result", sent.get("messages") if capture_content else None, {
        **({"response_content": content} if capture_content else {}),
        "status": status,
        "model": sent.get("model"),
        "provider": {key: provider[key] for key in ("model", "request_id", "revision", "finish_reason",
                     "usage", "queue_wait_ms", "transport_attempts") if key in provider},
    }, **refs)


def transport_started(number, sent, timeout):
    refs = _attempt.get()
    if refs is not None:
        refs = dict(refs)
        capture_content = refs.pop("capture_content")
        record_exchange("transport_started", sent.get("messages") if capture_content else None, {
            "provider": sent.get("provider"), "model": sent.get("model"),
            "gateway_version": sent.get("gateway_version"), "contract": sent.get("contract"),
            "parameters": {**sent.get("parameters", {}), "effective_timeout_seconds": timeout},
        }, transport_attempt=number, **refs)


def transport_finished(number, outcome, content=None, **details):
    refs = _attempt.get()
    if refs is not None:
        refs = dict(refs)
        capture_content = refs.pop("capture_content")
        record("transport_finished", {"outcome": outcome, **({"response_content": content, **details}
               if capture_content else {})},
               transport_attempt=number, **refs)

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
