"""Worker for the versioned M6 Indicator Assessment mechanisms."""
from Api.assessment_configuration import definition_checksum
from Api.m6_assessment_package_v2 import FINAL_REF
from Api.m6_assessment_repository import claim, finish
from Api.m6_assessment_service_v2 import evaluate
from Api.m6_validation_retry import validation_failure


def run_request(request_id, *, connection_factory=None, gateway=None):
    from Api import cycle_review_capture, cycle_review_store

    if connection_factory is None:
        from Api.database import get_connection
        connection_factory = get_connection
    with connection_factory() as connection:
        job = claim(connection, request_id)
        run = cycle_review_store.for_situation(connection, job["as_db_id"]) if job is not None else None
        connection.commit()
    if job is None:
        return
    trace = {}
    try:
        if definition_checksum(job["input_json"]) != job["input_hash"]:
            raise ValueError("CHECKSUM_MISMATCH")
        refs = {key: str(value) for key, value in (run or {}).items() if key != "run_no"}
        with cycle_review_capture.observing(run, connection_factory, **refs, phase="assessment",
                operation_id=str(job["id"]), attempt_token=str(job["lease_token"]), mode=job["mode"]):
            cycle_review_capture.record("evaluation_input", job["input_json"])
            output, trace = evaluate(job["input_json"], job["mechanism_json"], job["mechanism_hash"], gateway=gateway)
            cycle_review_capture.record("evaluation_output", output)
    except Exception as exc:
        output = None
        trace = getattr(exc, "ai_trace", {})
        error = validation_failure(exc)[0] if job["mechanism_json"]["ref"] == FINAL_REF else type(exc).__name__
    else:
        error = None
    with connection_factory() as connection:
        finish(connection, job, output, trace, error)
        connection.commit()
