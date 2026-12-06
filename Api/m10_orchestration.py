from __future__ import annotations

import json
import logging
import threading
from uuid import UUID, uuid4

from Api import m6_cycle_aggregation_repository
from Api import m7_clarification, m7_completion, m8_results
from Api.database import get_connection
from Api import preparation_observation as observation
from Api.m6_admission import VERSION as ADMISSION_VERSION
from Api.m6_assessment_package_v2 import FINAL_REF, INTERIM_REF, load_mechanism as load_assessment_mechanism
from Api.m10_input_resolver import resolve
from Api.m10_product_queue import enqueue_assessment, enqueue_evidence
from Api.m6_package_v2 import load_mechanism as load_evidence_mechanism
from Api.qa_orchestration import sql_scope
from Api.cycle_execution_manifest import M6_FINAL_ASSESSMENT_DEPENDENCY, resolve_cycle_dependency

logger = logging.getLogger(__name__)
PROCESSING_CONTRACT_VERSION = "m10-processing-recovery/1.0.0"
RECOVERABLE_STAGES = frozenset({
    "admission_processing_failed", "report_failed", "calculation_failed", "processing_failed", "recovery_failed",
})
_stop = threading.Event()
_thread = None


def ensure_schema(connection) -> None:
    observation.ensure_schema(connection)
    # The frozen M6 QA package keeps its synthetic-only enqueue contract intact.
    # Product requests are enabled here as a separate adapter-owned migration.
    connection.execute("ALTER TABLE IF EXISTS m6_processing_requests DROP CONSTRAINT IF EXISTS m6_processing_requests_synthetic_confirmed_check")
    connection.execute("ALTER TABLE IF EXISTS m6_assessment_requests DROP CONSTRAINT IF EXISTS m6_assessment_requests_synthetic_confirmed_check")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_pipeline_runs(
        cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id), status TEXT NOT NULL,
        stage TEXT NOT NULL, error_code TEXT, latest_calculation_id UUID,
        latest_results_revision_id UUID, latest_report_id UUID,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_report_claims(
        cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id),
        token UUID NOT NULL, lease_until TIMESTAMPTZ NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_pipeline_revisions(
        id BIGSERIAL PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id), revision_no INTEGER NOT NULL,
        status TEXT NOT NULL, stage TEXT NOT NULL, error_code TEXT, calculation_id UUID,
        results_revision_id UUID, report_id UUID, contract_version TEXT NOT NULL,
        origin TEXT NOT NULL, created_by BIGINT REFERENCES users(id), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE(cycle_db_id,revision_no))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m10_processing_recoveries(
        id UUID PRIMARY KEY, cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, status TEXT NOT NULL,
        frozen_input_json JSONB NOT NULL, frozen_input_checksum TEXT NOT NULL,
        source_pipeline_revision_no INTEGER NOT NULL, mechanism_version TEXT NOT NULL,
        created_by BIGINT NOT NULL REFERENCES users(id), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, calculation_id UUID,
        results_revision_id UUID, report_id UUID, error_code TEXT,
        UNIQUE(created_by,idempotency_key))""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m10_processing_history_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M10 processing history is immutable'; END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m10_pipeline_revisions ON m10_pipeline_revisions")
    connection.execute("CREATE TRIGGER immutable_m10_pipeline_revisions BEFORE UPDATE OR DELETE ON m10_pipeline_revisions "
                       "FOR EACH ROW EXECUTE FUNCTION prevent_m10_processing_history_change()")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_finished_m10_recovery_change() RETURNS trigger AS $$
        BEGIN IF TG_OP='DELETE' OR OLD.status IN ('succeeded','failed') THEN
          RAISE EXCEPTION 'Finished M10 recovery is immutable'; END IF;
          IF NEW.cycle_db_id IS DISTINCT FROM OLD.cycle_db_id
             OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
             OR NEW.request_hash IS DISTINCT FROM OLD.request_hash
             OR NEW.frozen_input_json IS DISTINCT FROM OLD.frozen_input_json
             OR NEW.frozen_input_checksum IS DISTINCT FROM OLD.frozen_input_checksum
             OR NEW.source_pipeline_revision_no IS DISTINCT FROM OLD.source_pipeline_revision_no
             OR NEW.mechanism_version IS DISTINCT FROM OLD.mechanism_version
             OR NEW.created_by IS DISTINCT FROM OLD.created_by
             OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'M10 recovery frozen input is immutable'; END IF;
          RETURN NEW; END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m10_processing_recoveries ON m10_processing_recoveries")
    connection.execute("""CREATE TRIGGER immutable_m10_processing_recoveries BEFORE UPDATE OR DELETE
        ON m10_processing_recoveries FOR EACH ROW EXECUTE FUNCTION prevent_finished_m10_recovery_change()""")


def _set_state(connection, cycle_db_id: int, *, status: str, stage: str, error: str | None = None,
               calculation_id=None, results_revision_id=None, report_id=None,
               origin: str = "orchestration", created_by: int | None = None) -> None:
    connection.execute("SELECT id FROM m5_cycles WHERE id=%s FOR UPDATE", (cycle_db_id,)).fetchone()
    connection.execute("""INSERT INTO m10_pipeline_runs
        (cycle_db_id,status,stage,error_code,latest_calculation_id,latest_results_revision_id,latest_report_id)
        VALUES(%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(cycle_db_id) DO UPDATE SET status=EXCLUDED.status,stage=EXCLUDED.stage,
          error_code=EXCLUDED.error_code,
          latest_calculation_id=COALESCE(EXCLUDED.latest_calculation_id,m10_pipeline_runs.latest_calculation_id),
          latest_results_revision_id=COALESCE(EXCLUDED.latest_results_revision_id,m10_pipeline_runs.latest_results_revision_id),
          latest_report_id=COALESCE(EXCLUDED.latest_report_id,m10_pipeline_runs.latest_report_id),updated_at=NOW()""",
        (cycle_db_id,status,stage,error,calculation_id,results_revision_id,report_id))
    revision_no = connection.execute(
        "SELECT COALESCE(MAX(revision_no),0)+1 AS n FROM m10_pipeline_revisions WHERE cycle_db_id=%s",
        (cycle_db_id,),
    ).fetchone()["n"]
    connection.execute("""INSERT INTO m10_pipeline_revisions
        (cycle_db_id,revision_no,status,stage,error_code,calculation_id,results_revision_id,report_id,
         contract_version,origin,created_by)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (cycle_db_id, revision_no, status, stage, error, calculation_id, results_revision_id,
         report_id, PROCESSING_CONTRACT_VERSION, origin, created_by))

    if stage in {'evidence_queued', 'assessment_queued'}:
        _observe_report_queue(connection)
    if status in {"ready", "failed"}:
        from Api import cycle_review_publication, cycle_review_store

        cycle_review_publication.queue_terminal(connection, cycle_review_store.for_cycle(connection, cycle_db_id))


def _observe_report_queue(connection):
    # Interim analysis belongs to an open AS. Report preparation begins only at
    # the persisted collection close, even when its first M6 request predates it.
    connection.execute("""INSERT INTO preparation_observations
        (source,operation_id,attempt_token,kind,stage,started_at,stage_started_at,history_json)
        SELECT 'report',c.cycle_id::text,'collection','report','answers',c.collection_closed_at,c.collection_closed_at,
            jsonb_build_array(jsonb_build_object('stage','answers','at',c.collection_closed_at))
        FROM m10_pipeline_runs p JOIN m5_cycles c ON c.id=p.cycle_db_id
        WHERE c.collection_closed_at IS NOT NULL AND p.status='processing'
          AND p.stage IN ('evidence_queued','assessment_queued')
          AND NOT EXISTS(SELECT 1 FROM preparation_observations o WHERE o.source='report'
              AND o.operation_id=c.cycle_id::text AND o.attempt_token='collection')
        ON CONFLICT(source,operation_id,attempt_token) DO NOTHING""")


def _make_participant_report(factory, *, cycle_db_id, results, **options):
    from Api import cycle_review_capture, cycle_review_store

    with factory() as review_connection:
        run = cycle_review_store.for_cycle(review_connection, cycle_db_id)
    if not run:
        return m8_results.create_report_detached(results_revision_id=results["revision_id"], **options)
    # The detached report builder owns the otherwise independent provider work.
    with cycle_review_capture.observing(run, factory, phase="report", cycle_id=str(run["cycle_id"]),
            operation_id=str(results["revision_id"])):
        cycle_review_capture.record("results_input", {
            "revision_id": results["revision_id"], "checksum": results.get("checksum"),
            "c56_ref": results["results"].get("c56_ref"), "coverage": results["results"].get("coverage"),
        })
        report = m8_results.create_report_detached(results_revision_id=results["revision_id"], **options)
        cycle_review_capture.record("report_output", {"report_id": report["id"], "status": report["status"]})
        return report


def _processing_failure(calculation: dict) -> dict | None:
    failed = [decision for decision in calculation["c56"].get("admissions", [])
              if decision.get("processing_status") == "failed"]
    if not failed:
        return None
    codes = sorted({item.get("reason_code") or item.get("joint", {}).get("reason_code")
                    or "M6_ADMISSION_PROCESSING_FAILED" for item in failed})
    return {"code": "M6_ADMISSION_PROCESSING_FAILED", "reason_codes": codes,
            "indicator_ids": sorted(item["indicator_id"] for item in failed)}


def enqueue_handoff(connection, *, handoff_id: str, created_by: int) -> dict:
    # Keep Cycle -> AS order even on HTTP enqueue and accepted-request replay.
    connection.execute('''SELECT c.id FROM m5_cycles c
        JOIN m5_assessment_situations s ON s.cycle_db_id=c.id
        JOIN m5_c45_handoffs h ON h.assessment_situation_db_id=s.id
        WHERE h.handoff_id=%s FOR UPDATE OF c''',(UUID(handoff_id),)).fetchone()
    as_db_id, material = resolve(connection, handoff_id)
    cycle = connection.execute("SELECT * FROM m5_cycles WHERE id=(SELECT cycle_db_id FROM m5_assessment_situations WHERE id=%s)",
                               (as_db_id,)).fetchone()
    cycle = dict(cycle)
    prior=connection.execute('SELECT request_id FROM m6_request_keys WHERE as_db_id=%s AND key=%s',
                             (as_db_id,f"product-evidence:{handoff_id}")).fetchone()
    request = enqueue_evidence(
        connection, as_db_id=as_db_id, handoff_id=handoff_id, key=f"product-evidence:{handoff_id}",
        material=material, mechanism=load_evidence_mechanism(
            directory=resolve_cycle_dependency(cycle, "m6_evidence"),
            source_set=resolve_cycle_dependency(cycle, "source_set") / "manifest.json",
            provider_contract=resolve_cycle_dependency(cycle, "provider_contract"),
        ), created_by=created_by,
    )
    if prior:return dict(request)
    situation=connection.execute('SELECT * FROM m5_assessment_situations WHERE id=%s',(as_db_id,)).fetchone()
    handoff=connection.execute('SELECT mode FROM m5_c45_handoffs WHERE handoff_id=%s',(UUID(handoff_id),)).fetchone()
    if handoff['mode']=='interim':m7_clarification.sync_interim_wait(connection,dict(situation))
    cycle = connection.execute("SELECT cycle_db_id FROM m5_assessment_situations WHERE id=%s", (as_db_id,)).fetchone()
    _set_state(connection, int(cycle["cycle_db_id"]), status="processing", stage="evidence_queued")
    return dict(request)


def _queue_outbox(connection) -> bool:
    # Product mutations use the global Cycle -> Assessment Situation lock order.
    # Claim the owning Cycle here; enqueue_handoff locks the AS afterwards.
    row = connection.execute(f"""SELECT o.*,c.created_by,c.id AS cycle_db_id FROM m7_finalization_outbox o
        JOIN m5_assessment_situations s ON s.id=o.assessment_situation_db_id
        JOIN m5_cycles c ON c.id=s.cycle_db_id
        WHERE o.status='pending' AND {sql_scope('c')} ORDER BY o.created_at
        FOR UPDATE OF c SKIP LOCKED LIMIT 1""").fetchone()
    if not row:
        return False
    try:
        request = enqueue_handoff(connection, handoff_id=str(row["handoff_id"]), created_by=int(row["created_by"]))
    except Exception as exc:
        connection.execute("UPDATE m7_finalization_outbox SET status='failed' WHERE assessment_situation_db_id=%s",
                           (row["assessment_situation_db_id"],))
        _set_state(connection, int(row["cycle_db_id"]), status="failed", stage="evidence_enqueue", error=type(exc).__name__)
        raise
    connection.execute("UPDATE m7_finalization_outbox SET status='queued',m6_request_id=%s WHERE assessment_situation_db_id=%s",
                       (request["id"], row["assessment_situation_db_id"]))
    return True


def _queue_assessment(connection) -> bool:
    # Claim the owning Cycle before enqueue_assessment locks the AS.
    row = connection.execute(f"""SELECT a.id,r.mode,r.created_by,s.cycle_db_id FROM m6_analysis_revisions a
        JOIN m6_processing_requests r ON r.id=a.request_id
        JOIN m5_assessment_situations s ON s.id=a.as_db_id JOIN m5_cycles c ON c.id=s.cycle_db_id
        WHERE {sql_scope('c')} AND NOT EXISTS(
          SELECT 1 FROM m6_assessment_requests q WHERE q.evidence_revision_id=a.id)
        ORDER BY a.created_at FOR UPDATE OF c SKIP LOCKED LIMIT 1""").fetchone()
    if not row:
        return False
    cycle = connection.execute("SELECT * FROM m5_cycles WHERE id=%s", (row["cycle_db_id"],)).fetchone()
    cycle = dict(cycle)
    pinned = (cycle.get("execution_manifest_json") or {}).get("dependencies", {})
    final_pinned = row["mode"] in {"final", "final_as"} and M6_FINAL_ASSESSMENT_DEPENDENCY in pinned
    dependency = M6_FINAL_ASSESSMENT_DEPENDENCY if final_pinned else "m6_indicator_assessment"
    request = enqueue_assessment(
        connection, evidence_revision_id=str(row["id"]), key=f"product-assessment:{row['id']}",
        mechanism=load_assessment_mechanism(
            FINAL_REF if final_pinned else INTERIM_REF,
            resolve_cycle_dependency(cycle, dependency),
            resolve_cycle_dependency(cycle, "source_set") / "manifest.json",
            resolve_cycle_dependency(cycle, "provider_contract"),
        ), created_by=int(row["created_by"]),
    )
    _set_state(connection, int(row["cycle_db_id"]), status="processing", stage="assessment_queued")
    return bool(request)


def _clarify_interim(connection, gateway=None, connection_factory=None) -> bool:
    # m7_clarification.decide/present recheck and lock Cycle -> AS.  Claiming the
    # AS here first used to deadlock with runtime presence/closure transactions.
    if gateway is None:
        from Api.m10_test_gateway import acceptance_fixture, BrowserAcceptanceGateway
        if acceptance_fixture():
            gateway=BrowserAcceptanceGateway()
    # A pause can win after detached generation committed ASK but before its
    # delivery. Resume retries that immutable decision, without another LLM call.
    pending=connection.execute(f"""SELECT d.id,d.c54_revision_id,s.cycle_db_id,cy.created_by
        FROM m7_clarification_decisions d JOIN m5_assessment_situations s ON s.id=d.assessment_situation_db_id
        JOIN m5_cycles cy ON cy.id=s.cycle_db_id
        WHERE d.status='ASK' AND s.status='scenario_ended' AND cy.status='active' AND {sql_scope('cy')}
          AND NOT EXISTS(SELECT 1 FROM m7_clarification_deliveries q WHERE q.decision_id=d.id)
          AND d.c54_revision_id=(SELECT id FROM m6_c54_revisions WHERE as_db_id=s.id AND mode='interim'
              ORDER BY created_at DESC,id DESC LIMIT 1)
        ORDER BY d.created_at FOR UPDATE OF cy SKIP LOCKED LIMIT 1""").fetchone()
    if pending:
        m7_clarification.present(connection,decision_id=str(pending['id']),expected_c54_revision_id=str(pending['c54_revision_id']))
        _set_state(connection,int(pending['cycle_db_id']),status='processing',stage='clarification_waiting')
        return True
    row = connection.execute(f"""SELECT c.id,c.as_db_id,s.cycle_db_id,cy.created_by FROM m6_c54_revisions c
        JOIN m5_assessment_situations s ON s.id=c.as_db_id JOIN m5_cycles cy ON cy.id=s.cycle_db_id
        WHERE c.mode='interim' AND {sql_scope('cy')} AND NOT EXISTS(
          SELECT 1 FROM m7_clarification_decisions d WHERE d.c54_revision_id=c.id)
          AND NOT EXISTS(SELECT 1 FROM m6_c54_revisions newer
              WHERE newer.as_db_id=c.as_db_id AND newer.mode='interim'
                AND (newer.created_at,newer.id)>(c.created_at,c.id))
        ORDER BY c.created_at FOR UPDATE OF cy SKIP LOCKED LIMIT 1""").fetchone()
    if not row:
        return False
    connection.commit()
    try:
        decision = m7_clarification.decide_detached(c54_revision_id=str(row["id"]),
            key=f"product-clarification:{row['id']}", created_by=int(row["created_by"]), gateway=gateway,
            connection_factory=connection_factory or get_connection)
    except ValueError as exc:
        if str(exc) not in {"M7_STALE_C54", "M7_CLARIFICATION_STATE_CHANGED"}:
            raise
        # A concurrent Evidence/IA or runtime transition won the fence.  The late
        # provider output remains rejected; a following orchestration pass selects
        # only the newest still-applicable interim revision.
        return True
    if decision["status"] == "ASK":
        current=connection.execute('SELECT status FROM m5_cycles WHERE id=%s FOR UPDATE',(row['cycle_db_id'],)).fetchone()
        if current['status']!='active':return True
        m7_clarification.present(connection, decision_id=str(decision["id"]), expected_c54_revision_id=str(row["id"]))
    stage = "clarification_waiting" if decision["status"] == "ASK" else "clarification_resolved"
    status = "failed" if decision["status"] == "WAIT_TECHNICAL" else "processing"
    _set_state(connection, int(row["cycle_db_id"]), status=status, stage=stage,
               error="M7_QUESTION_GENERATION_FAILED" if status == "failed" else None)
    return True


def _finalize_cycle(connection, gateway=None, connection_factory=None) -> bool:
    if gateway is None:
        from Api.m10_test_gateway import enabled, BrowserAcceptanceGateway
        if enabled():
            gateway = BrowserAcceptanceGateway()
    row = connection.execute(f"""SELECT c.id,c.cycle_id,c.created_by FROM m5_cycles c
        WHERE {sql_scope('c')} AND c.status IN('collection_closed','calculation_pending','calculated')
          AND NOT EXISTS (SELECT 1 FROM m10_pipeline_runs p WHERE p.cycle_db_id=c.id
                          AND p.status IN ('ready','failed'))
          AND NOT EXISTS(SELECT 1 FROM m7_finalization_outbox o JOIN m5_assessment_situations s ON s.id=o.assessment_situation_db_id
              LEFT JOIN m6_processing_requests e ON e.id=o.m6_request_id
              LEFT JOIN m6_analysis_revisions ar ON ar.request_id=e.id
              LEFT JOIN m6_assessment_requests q ON q.evidence_revision_id=ar.id
              WHERE s.cycle_db_id=c.id AND COALESCE(q.status,'missing')<>'succeeded')
        ORDER BY c.updated_at FOR UPDATE OF c SKIP LOCKED LIMIT 1""").fetchone()
    if not row:
        return False
    # A committed claim survives detached provider calls and pooled connection
    # releases. Only an expired claim can be taken over after a worker crash.
    from uuid import uuid4
    claim_token = uuid4()
    claimed = connection.execute("""INSERT INTO m10_report_claims(cycle_db_id,token,lease_until)
        VALUES(%s,%s,NOW() + INTERVAL '10 minutes')
        ON CONFLICT(cycle_db_id) DO UPDATE SET token=EXCLUDED.token,lease_until=EXCLUDED.lease_until
        WHERE m10_report_claims.lease_until < NOW() RETURNING token""",
        (row["id"], claim_token)).fetchone()
    if not claimed:
        return False
    connection.commit()
    factory = connection_factory or get_connection
    observer = observation.begin('report', str(row['cycle_id']), claim_token, 'report', 'unknown', factory=factory)
    heartbeat_stop = threading.Event()
    claim_lost = threading.Event()

    def renew_claim() -> None:
        while not heartbeat_stop.wait(30):
            try:
                with factory() as heartbeat_connection:
                    renewed = heartbeat_connection.execute("""UPDATE m10_report_claims
                        SET lease_until=NOW() + INTERVAL '10 minutes'
                        WHERE cycle_db_id=%s AND token=%s RETURNING token""",
                        (row["id"], claim_token)).fetchone()
                    heartbeat_connection.commit()
                observation.record(observer, heartbeat=True)
                if not renewed:
                    claim_lost.set()
                    return
            except Exception:
                claim_lost.set()
                return

    heartbeat = threading.Thread(target=renew_claim, name="m10-report-claim", daemon=True)
    heartbeat.start()
    cycle_id = str(row["cycle_id"])
    failure_stage = 'processing_failed'
    try:
        try:
            saved_report = m8_results.read_latest_report(connection, cycle_id, "assessee")
        except ValueError:
            saved_report = None
        if saved_report and saved_report["status"] == "ready":
            saved_results = m8_results.read_results_revision(
                connection, saved_report["results_revision_id"])
            saved_calculation = m6_cycle_aggregation_repository.read(
                connection, saved_results["results"]["c56_ref"]["calculation_id"])
            failure = _processing_failure(saved_calculation)
            _set_state(connection, int(row["id"]), status="failed" if failure else "ready",
                       stage="admission_processing_failed" if failure else "report_ready",
                       error=failure["code"] if failure else None,
                       calculation_id=UUID(saved_calculation["id"]),
                       results_revision_id=UUID(saved_report["results_revision_id"]),
                       report_id=UUID(saved_report["id"]), created_by=int(row["created_by"]))
            return True
        c46 = m7_completion.read_c46(connection, cycle_id)
        connection.commit()
        observation.record(observer, 'results', heartbeat=True)
        failure_stage = 'calculation_failed'
        calculation = m6_cycle_aggregation_repository.create_substantive_detached(
            cycle_id=cycle_id,
            key=f"product-calculation:{c46['composition_checksum']}:{ADMISSION_VERSION}",
            expected_composition_checksum=c46["composition_checksum"],
            created_by=int(row["created_by"]), gateway=gateway, connection_factory=factory,
        )
        failure_stage = 'processing_failed'
        results = m8_results.create_results(connection, cycle_id=cycle_id, calculation_id=calculation["id"],
            key=f"product-results:{calculation['id']}", target_profile=None, created_by=int(row["created_by"]))
        connection.commit()
        if claim_lost.is_set():
            raise RuntimeError("M10_REPORT_CLAIM_LOST")
        try:
            observation.record(observer, 'report', heartbeat=True)
            report = _make_participant_report(factory, cycle_db_id=row["id"],
                results=results, audience="assessee",
                key="product-report:assessee", target_profile=None, created_by=int(row["created_by"]), gateway=gateway,
                connection_factory=factory, claim_cycle_db_id=int(row["id"]), claim_token=claim_token)
        except Exception as exc:
            _set_state(connection, int(row["id"]), status="failed", stage="report_failed",
                       error=type(exc).__name__, calculation_id=UUID(calculation["id"]),
                       results_revision_id=UUID(results["revision_id"]), created_by=int(row["created_by"]))
            return True
        failure = _processing_failure(calculation)
        _set_state(connection, int(row["id"]), status="failed" if failure else "ready",
                   stage="admission_processing_failed" if failure else "report_ready",
                   error=failure["code"] if failure else None, calculation_id=UUID(calculation["id"]),
                   results_revision_id=UUID(results["revision_id"]), report_id=UUID(report["id"]),
                   created_by=int(row["created_by"]))
        return True
    except Exception as exc:
        connection.rollback()
        _set_state(connection, int(row["id"]), status="failed", stage=failure_stage,
                   error=type(exc).__name__, created_by=int(row["created_by"]))
        return True
    finally:
        heartbeat_stop.set()
        heartbeat.join(timeout=1)
        connection.execute("DELETE FROM m10_report_claims WHERE cycle_db_id=%s AND token=%s",
                           (row["id"], claim_token))
        connection.commit()


def request_processing_recovery(connection, *, cycle_id: str, idempotency_key: str, created_by: int,
                                expected_pipeline_revision: int | None = None) -> dict:
    from Api.m5_case_runtime import checksum
    from Api.m8_report_access import CUSTOMER_REPORT_FOR_CYCLE_SQL

    # Select the current pipeline revision only after taking the same Cycle lock
    # that serializes publication and pipeline transitions.
    connection.execute("SELECT id FROM m5_cycles WHERE cycle_id=%s FOR UPDATE", (UUID(cycle_id),)).fetchone()
    cycle = connection.execute("""SELECT c.*,p.revision_no AS pipeline_revision_no,p.status AS pipeline_status,
        p.stage AS pipeline_stage FROM m5_cycles c
        JOIN m10_pipeline_runs run ON run.cycle_db_id=c.id
        JOIN m10_pipeline_revisions p ON p.cycle_db_id=c.id
        WHERE c.cycle_id=%s ORDER BY p.revision_no DESC LIMIT 1""", (UUID(cycle_id),)).fetchone()
    prior = connection.execute("SELECT * FROM m10_processing_recoveries WHERE created_by=%s AND idempotency_key=%s",
                               (created_by, idempotency_key)).fetchone()
    if prior:
        if (not cycle or int(prior["cycle_db_id"]) != int(cycle["id"])
                or (expected_pipeline_revision is not None
                    and prior["source_pipeline_revision_no"] != expected_pipeline_revision)):
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return dict(prior)
    if (not cycle or cycle["pipeline_status"] != "failed"
            or cycle["pipeline_stage"] not in RECOVERABLE_STAGES):
        raise ValueError("M10_PROCESSING_RECOVERY_NOT_AVAILABLE")
    if expected_pipeline_revision is not None:
        if cycle["pipeline_revision_no"] != expected_pipeline_revision:
            raise ValueError("M10_PROCESSING_RECOVERY_STALE")
        report = connection.execute(f"""SELECT report.can_open FROM m5_cycles cycle
            LEFT JOIN LATERAL ({CUSTOMER_REPORT_FOR_CYCLE_SQL}) report ON TRUE
            WHERE cycle.id=%s""", (cycle["id"],)).fetchone()
        if report and report["can_open"]:
            raise ValueError("M10_PROCESSING_RECOVERY_NOT_AVAILABLE")
    try:
        published = m8_results.read_latest_report(connection, cycle_id, "assessee")
    except ValueError:
        published = None
    if published and published["c67"].get("processing", {}).get("status") == "completed":
        raise ValueError("M10_PROCESSING_RECOVERY_NOT_AVAILABLE")
    frozen = {"cycle_id": cycle_id, "catalog_ref": cycle["catalog_ref_json"],
              "profile_ref": cycle["profile_ref_json"], "target_set_checksum": cycle["target_set_checksum"],
              "collection_closed_at": cycle["collection_closed_at"] and cycle["collection_closed_at"].isoformat(),
              "source_pipeline_revision_no": cycle["pipeline_revision_no"]}
    request_hash = checksum(frozen)
    recovery_id = uuid4()
    row = connection.execute("""INSERT INTO m10_processing_recoveries
        (id,cycle_db_id,idempotency_key,request_hash,status,frozen_input_json,frozen_input_checksum,
         source_pipeline_revision_no,mechanism_version,created_by)
        VALUES(%s,%s,%s,%s,'queued',%s::jsonb,%s,%s,%s,%s) RETURNING *""",
        (recovery_id, cycle["id"], idempotency_key, request_hash, json.dumps(frozen), checksum(frozen),
         cycle["pipeline_revision_no"], ADMISSION_VERSION, created_by)).fetchone()
    _set_state(connection, int(cycle["id"]), status="processing", stage="recovery_queued",
               origin="authorized_recovery", created_by=created_by)
    return dict(row)


def _process_recovery(connection, gateway=None, connection_factory=None) -> bool:
    from Api.m5_case_runtime import checksum
    # A crashed worker releases its DB locks but can leave a committed running
    # receipt. Reclaim only after the bounded provider window has elapsed.
    connection.execute("""UPDATE m10_processing_recoveries SET status='queued',started_at=NULL
        WHERE status='running' AND started_at < NOW() - INTERVAL '10 minutes'""")
    row = connection.execute("""SELECT r.*,c.cycle_id,c.catalog_ref_json,c.profile_ref_json,c.target_set_checksum,
        c.collection_closed_at FROM m10_processing_recoveries r JOIN m5_cycles c ON c.id=r.cycle_db_id
        WHERE r.status='queued' ORDER BY r.created_at FOR UPDATE OF r SKIP LOCKED LIMIT 1""").fetchone()
    if not row:
        return False
    frozen = dict(row["frozen_input_json"])
    actual = {"cycle_id": str(row["cycle_id"]), "catalog_ref": row["catalog_ref_json"],
              "profile_ref": row["profile_ref_json"], "target_set_checksum": row["target_set_checksum"],
              "collection_closed_at": row["collection_closed_at"] and row["collection_closed_at"].isoformat(),
              "source_pipeline_revision_no": row["source_pipeline_revision_no"]}
    if checksum(frozen) != row["frozen_input_checksum"] or actual != frozen:
        raise ValueError("M10_RECOVERY_FROZEN_INPUT_MISMATCH")
    connection.execute("UPDATE m10_processing_recoveries SET status='running',started_at=NOW() WHERE id=%s", (row["id"],))
    observer_heartbeat = None
    failure_stage = 'recovery_failed'
    try:
        c46 = m7_completion.read_c46(connection, str(row["cycle_id"]))
        connection.commit()
        factory = connection_factory or get_connection
        observer = observation.begin('recovery', str(row['cycle_id']), uuid4(), 'report', 'unknown', factory=factory)
        with factory() as observation_connection:
            observation_connection.execute("UPDATE preparation_observations SET scope_json=%s::jsonb WHERE source='recovery' AND operation_id=%s AND attempt_token=%s",
                (json.dumps({'recovery_id': str(row['id'])}), str(row['cycle_id']), observer[2]))
        observer_heartbeat = observation.start_heartbeat(observer)
        try:
            saved_results = m8_results.read_latest_results(connection, str(row["cycle_id"]))
        except ValueError:
            saved_results = None
        if saved_results and saved_results["results"].get("processing", {}).get("status") == "completed":
            # A report-only failure must never recalculate a valid C-56/Results.
            results = saved_results
            calculation = m6_cycle_aggregation_repository.read(
                connection, saved_results["results"]["c56_ref"]["calculation_id"])
        else:
            # The outer Results read starts a transaction even when no revision exists.
            connection.commit()
            observation.record(observer, 'results', heartbeat=True)
            failure_stage = 'calculation_failed'
            calculation = m6_cycle_aggregation_repository.create_substantive_detached(
                cycle_id=str(row["cycle_id"]),
                key=f"processing-recovery:{row['id']}:{ADMISSION_VERSION}",
                expected_composition_checksum=c46["composition_checksum"], created_by=int(row["created_by"]), gateway=gateway,
                connection_factory=factory, previous_calculation_id=(
                    saved_results["results"]["c56_ref"]["calculation_id"] if saved_results else None))
            failure_stage = 'recovery_failed'
            results = m8_results.create_results(connection, cycle_id=str(row["cycle_id"]), calculation_id=calculation["id"],
                key=f"processing-recovery-results:{row['id']}", target_profile=None, created_by=int(row["created_by"]))
        # Persist new Results or finish the saved-calculation read before provider I/O.
        connection.commit()
        observation.record(observer, 'report', heartbeat=True)
        failure_stage = 'report_failed'
        report = _make_participant_report(factory, cycle_db_id=row["cycle_db_id"],
            results=results, audience="assessee",
            key="product-report:assessee" if saved_results else f"processing-recovery-report:{row['id']}",
            target_profile=None, created_by=int(row["created_by"]), gateway=gateway, connection_factory=factory,
            service_recovery=True)
        failure_stage = 'recovery_failed'
        failure = _processing_failure(calculation)
        status = "failed" if failure else "succeeded"
        connection.execute("""UPDATE m10_processing_recoveries SET status=%s,finished_at=NOW(),calculation_id=%s,
            results_revision_id=%s,report_id=%s,error_code=%s WHERE id=%s""",
            (status, calculation["id"], results["revision_id"], report["id"],
             failure["code"] if failure else None, row["id"]))
        _set_state(connection, int(row["cycle_db_id"]), status="failed" if failure else "ready",
                   stage="recovery_failed" if failure else "recovered_report_ready",
                   error=failure["code"] if failure else None, calculation_id=UUID(calculation["id"]),
                   results_revision_id=UUID(results["revision_id"]), report_id=UUID(report["id"]),
                   origin="authorized_recovery", created_by=int(row["created_by"]))
    except Exception as exc:
        calculation_id = UUID(calculation['id']) if failure_stage == 'report_failed' else None
        results_revision_id = UUID(results['revision_id']) if failure_stage == 'report_failed' else None
        connection.execute("""UPDATE m10_processing_recoveries SET status='failed',finished_at=NOW(),error_code=%s,
            calculation_id=%s,results_revision_id=%s WHERE id=%s""",
            (type(exc).__name__, calculation_id, results_revision_id, row["id"]))
        _set_state(connection, int(row["cycle_db_id"]), status="failed", stage=failure_stage,
                   error="M10_PROCESSING_RECOVERY_FAILED", calculation_id=calculation_id,
                   results_revision_id=results_revision_id, origin="authorized_recovery", created_by=int(row["created_by"]))
    finally:
        observation.stop_heartbeat(observer_heartbeat)
    return True


def _propagate_failure(connection) -> bool:
    row = connection.execute(f"""SELECT c.id,
        CASE WHEN e.status='failed' THEN 'M6_EVIDENCE_FAILED' ELSE 'M6_ASSESSMENT_FAILED' END AS error
        FROM m5_cycles c JOIN m5_assessment_situations s ON s.cycle_db_id=c.id
        LEFT JOIN m6_processing_requests e ON e.as_db_id=s.id
        LEFT JOIN m6_analysis_revisions a ON a.request_id=e.id
        LEFT JOIN m6_assessment_requests q ON q.evidence_revision_id=a.id
        WHERE {sql_scope('c')} AND (e.status='failed' OR q.status='failed')
          AND NOT EXISTS(SELECT 1 FROM m10_pipeline_runs p WHERE p.cycle_db_id=c.id AND p.status='failed')
        ORDER BY c.id LIMIT 1""").fetchone()
    if not row:
        return False
    _set_state(connection, int(row["id"]), status="failed", stage="processing_failed", error=row["error"])
    return True


def advance_once(*, gateway=None, connection_factory=None) -> bool:
    factory = connection_factory or get_connection
    with factory() as connection:
        try:
            _observe_report_queue(connection)
            observation.notice_delays(connection)
            changed = (_propagate_failure(connection) or _process_recovery(connection, gateway=gateway, connection_factory=factory)
                       or _queue_outbox(connection) or _queue_assessment(connection)
                       or _clarify_interim(connection, gateway=gateway, connection_factory=factory)
                       or _finalize_cycle(connection, gateway=gateway, connection_factory=factory))
            connection.commit()
            return changed
        except Exception:
            connection.rollback()
            raise


def _run_browser_test_gateway_once() -> bool:
    from Api.m10_test_gateway import BrowserAcceptanceGateway, enabled
    if not enabled():
        return False
    from Api.m6_worker_v2 import recover_pending
    return recover_pending(get_connection, gateway=BrowserAcceptanceGateway())


def _loop() -> None:
    from Api.cycle_review_publication import publish_pending

    while not _stop.wait(2):
        try:
            while advance_once() or _run_browser_test_gateway_once():
                continue
        except Exception:
            logger.exception("Task 10 product orchestration failed")
        try:
            publish_pending(get_connection)
        except Exception as exc:
            logger.warning("Cycle review scan deferred error=%s", type(exc).__name__)


def start() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="m10-product-orchestration", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
    if _thread:
        _thread.join(timeout=5)
