"""Dispatcher preserving legacy 1.0.0 and executing current M6 mechanisms."""
import logging
import re
import threading

from Api.assessment_configuration import definition_checksum
from Api.m6_assessment_package_v2 import SUPPORTED_REFS
from Api.m6_repository import claim, finish
from Api.m6_evidence_service_v2 import evaluate

_stop = threading.Event()
_thread = None
_lock = threading.Lock()


def _error_code(exc: Exception) -> str:
    """Keep stable domain codes while never persisting arbitrary provider content."""
    message = str(exc).strip()
    if isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_:-]{2,199}", message):
        return message
    return type(exc).__name__


def run_request(request_id, *, connection_factory=None, gateway=None):
    if connection_factory is None:
        from Api.database import get_connection
        connection_factory = get_connection
    with connection_factory() as connection:
        job = claim(connection, request_id)
        connection.commit()
    if job is not None:
        process_claimed_request(job, connection_factory=connection_factory, gateway=gateway)


def process_claimed_request(job, *, connection_factory, gateway=None, claim_trace=None):
    """Evaluate an already committed claim and publish under its lease."""
    from Api import cycle_review_capture, cycle_review_store

    with connection_factory() as connection:
        run = cycle_review_store.for_situation(connection, job["as_db_id"])
    trace = {}
    try:
        if definition_checksum(job["input_json"]) != job["input_hash"]:
            raise ValueError("CHECKSUM_MISMATCH")
        refs = {key: str(value) for key, value in (run or {}).items() if key != "run_no"}
        with cycle_review_capture.observing(run, connection_factory, **refs, phase="evidence",
                operation_id=str(job["id"]), attempt_token=str(job["lease_token"]), mode=job["mode"]):
            cycle_review_capture.record("evaluation_input", job["input_json"])
            output, trace = evaluate(job["input_json"], job["mechanism_json"], job["mechanism_hash"], gateway=gateway)
            cycle_review_capture.record("evaluation_output", output)
    except Exception as exc:
        output = None
        trace = getattr(exc, "ai_trace", {})
        error = _error_code(exc)
    else:
        error = None
    if claim_trace:
        trace = {**trace, **claim_trace}
    with connection_factory() as connection:
        finish(connection, job, output, trace, error)
        connection.commit()


def recover_pending(connection_factory=None, *, gateway=None):
    if connection_factory is None:
        from Api.database import get_connection
        connection_factory = get_connection
    with connection_factory() as connection:
        evidence = connection.execute("""SELECT id,as_db_id,mechanism_json->>'ref' AS mechanism_ref
            FROM m6_processing_requests WHERE status='queued' OR
            (status='running' AND lease_expires_at<=NOW()) ORDER BY created_at LIMIT 1""").fetchone()
        assessment = connection.execute("""SELECT id,mechanism_json->>'ref' AS mechanism_ref
            FROM m6_assessment_requests WHERE status='queued' OR
            (status='running' AND lease_expires_at<=NOW()) ORDER BY created_at LIMIT 1""").fetchone()
    if evidence:
        if evidence["mechanism_ref"] == "m6_evidence/1.0.0":
            from Api import cycle_review_capture, cycle_review_store
            from Api.m6_worker import run_request as run_legacy

            with connection_factory() as connection:
                run = cycle_review_store.for_situation(connection, evidence["as_db_id"])
            refs = {key: str(value) for key, value in (run or {}).items() if key != "run_no"}
            with cycle_review_capture.observing(run, connection_factory, **refs,
                    phase="evidence", operation_id=str(evidence["id"])):
                run_legacy(evidence["id"], connection_factory=connection_factory, gateway=gateway)
        else:
            run_request(evidence["id"], connection_factory=connection_factory, gateway=gateway)
        return True
    if assessment:
        if assessment["mechanism_ref"] in SUPPORTED_REFS:
            from Api.m6_assessment_worker_v2 import run_request as run_assessment
        else:
            from Api.m6_assessment_worker import run_request as run_assessment
        run_assessment(assessment["id"], connection_factory=connection_factory, gateway=gateway)
        return True
    return False


def _poll():
    while not _stop.is_set():
        try:
            if recover_pending():
                continue
        except Exception as exc:
            logging.getLogger(__name__).warning("M6 worker technical failure: %s", type(exc).__name__)
        _stop.wait(2)


def start():
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_poll, name="m6-current-worker", daemon=True)
        _thread.start()


def stop():
    _stop.set()
    if _thread:
        _thread.join(timeout=5)
