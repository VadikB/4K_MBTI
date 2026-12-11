"""QA-only adapter для UX-P03 поверх контролируемого события отсутствия."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from Api.m5_case_runtime import checksum
from Api.m5_cycle_runtime import end_blocking_wait, read_cycle
from Api.m7_route_replacement import replacement_metadata


POLICY_ROOT = Path(__file__).resolve().parents[1] / "assessment_definitions/planning/m7_return_integration"
POLICY_PATHS = {
    "qa": POLICY_ROOT / "v1/policy.json",
    "assessment": POLICY_ROOT / "v2/policy.json",
}
TERMINAL_CYCLE = {"collection_closed", "calculation_pending", "calculated", "failed"}


def load_policy(path: Path | None = None, *, usage_scope: str = "qa") -> dict:
    path = path or POLICY_PATHS.get(usage_scope)
    if path is None:
        raise ValueError("M7_RETURN_POLICY_SCOPE_MISMATCH")
    policy = json.loads(path.read_text(encoding="utf-8"))
    manifest = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8"))
    if manifest["artifacts"][0]["path"] != path.name or manifest["artifacts"][0]["checksum"] != checksum(policy):
        raise ValueError("M7_RETURN_POLICY_CHECKSUM_MISMATCH")
    if (manifest["id"], manifest["version"], manifest["status"], manifest["usage_scope"]) != (
        policy["id"], policy["version"], policy["status"], policy["usage_scope"]
    ):
        raise ValueError("M7_RETURN_POLICY_REF_MISMATCH")
    return _validate_policy(policy, expected_scope=usage_scope)


def _validate_policy(policy: object, *, expected_scope: str) -> dict:
    if not isinstance(policy, dict):
        raise ValueError("M7_RETURN_POLICY_INVALID")
    if policy.get("schema_version") != 1 or policy.get("algorithm") not in {"m7-return-v1", "m7-return-r1"}:
        raise ValueError("M7_RETURN_POLICY_SCHEMA_UNSUPPORTED")
    if policy.get("usage_scope") != expected_scope:
        raise ValueError("M7_RETURN_POLICY_SCOPE_MISMATCH")
    admitted = {("draft", "qa"), ("published", "assessment")}
    if (policy.get("status"), expected_scope) not in admitted:
        raise ValueError("M7_RETURN_POLICY_NOT_ADMITTED")
    for name in ("heartbeat_interval_seconds", "presence_lease_seconds"):
        if type(policy.get(name)) is not int or int(policy[name]) <= 0:
            raise ValueError("M7_RETURN_POLICY_INVALID")
    if int(policy["heartbeat_interval_seconds"]) >= int(policy["presence_lease_seconds"]):
        raise ValueError("M7_RETURN_POLICY_INVALID")
    if policy["algorithm"] == "m7-return-v1":
        for name in ("replacement_threshold_seconds", "max_successful_replacements_per_position"):
            if type(policy.get(name)) is not int or int(policy[name]) <= 0:
                raise ValueError("M7_RETURN_POLICY_INVALID")
        if policy.get("terminal_branches") != ["time_limit_reached", "replacement_limit_closed"]:
            raise ValueError("M7_RETURN_POLICY_BRANCHES_UNSUPPORTED")
    else:
        if (policy.get("resume_mode"), policy.get("continue_requires_explicit_command"),
                policy.get("replacement_policy"), policy.get("terminal_branches")) != (
                "same_assessment_situation", True, "not_applicable", ["time_limit_reached"]):
            raise ValueError("M7_RETURN_POLICY_INVALID")
    return dict(policy)


def policy_snapshot_for_plan(*, usage_scope: str) -> dict | None:
    """Resolve the admitted current package once, before a Cycle can use it."""
    if usage_scope not in POLICY_PATHS:
        return None
    policy = _validate_policy(load_policy(usage_scope=usage_scope), expected_scope=usage_scope)
    return {"content": policy, "checksum": checksum(policy)}


def _saved_policy(connection, cycle: dict) -> dict:
    row = connection.execute("""SELECT r.content_json FROM m7_cycle_plans p
        JOIN LATERAL(SELECT content_json FROM m7_plan_revisions
          WHERE plan_id=p.id ORDER BY revision_no DESC LIMIT 1) r ON TRUE
        WHERE p.cycle_db_id=%s""", (cycle["id"],)).fetchone()
    snapshot = (row["content_json"] or {}).get("return_policy_snapshot") if row else None
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("content"), dict):
        raise ValueError("M7_RETURN_POLICY_NOT_SNAPSHOTTED")
    policy = snapshot["content"]
    if snapshot.get("checksum") != checksum(policy):
        raise ValueError("M7_RETURN_POLICY_SNAPSHOT_CHECKSUM_MISMATCH")
    return _validate_policy(policy, expected_scope=str(cycle["usage_scope"]))


def ensure_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_return_absence_events (
        id UUID PRIMARY KEY,cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        session_db_id BIGINT NOT NULL REFERENCES m5_cycle_sessions(id),
        position_id UUID NOT NULL REFERENCES m7_route_positions(id),
        assessment_situation_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        source_kind TEXT NOT NULL CHECK(source_kind IN('controlled_fixture','presence_lease')),source_ref TEXT NOT NULL,
        recognized_at TIMESTAMPTZ NOT NULL,policy_ref_json JSONB NOT NULL,
        status TEXT NOT NULL CHECK(status IN('recognized','consumed')),consumed_at TIMESTAMPTZ,
        result_json JSONB,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),UNIQUE(cycle_db_id,source_ref))""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_m7_one_open_return_event
        ON m7_return_absence_events(cycle_db_id) WHERE status='recognized'""")
    connection.execute("ALTER TABLE m7_return_absence_events DROP CONSTRAINT IF EXISTS m7_return_absence_events_source_kind_check")
    connection.execute("""ALTER TABLE m7_return_absence_events ADD CONSTRAINT m7_return_absence_events_source_kind_check
        CHECK(source_kind IN('controlled_fixture','presence_lease'))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_return_commands (
        cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),request_key TEXT NOT NULL,
        request_checksum TEXT NOT NULL,result_json JSONB NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        PRIMARY KEY(cycle_db_id,request_key))""")



def recognized_absence(connection, *, cycle_db_id: int) -> dict | None:
    """Read an absence already recorded by the historical assessment."""
    return connection.execute("""SELECT * FROM m7_return_absence_events
        WHERE cycle_db_id=%s AND status='recognized'""", (cycle_db_id,)).fetchone()


def _context(connection, cycle_id: str, *, lock: bool = False) -> tuple[dict, dict, dict, dict]:
    suffix = " FOR UPDATE" if lock else ""
    cycle = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s" + suffix, (UUID(cycle_id),)).fetchone()
    if not cycle:
        raise ValueError("M7_CYCLE_NOT_FOUND")
    session = connection.execute("SELECT * FROM m5_cycle_sessions WHERE cycle_db_id=%s ORDER BY ordinal DESC LIMIT 1" + suffix,
                                 (cycle["id"],)).fetchone()
    position = connection.execute("SELECT * FROM m7_route_positions WHERE cycle_db_id=%s AND state IN('in_progress','awaiting_replacement') ORDER BY position_no LIMIT 1" + suffix,
                                  (cycle["id"],)).fetchone()
    if not session or not position or not position["current_as_db_id"]:
        raise ValueError("M7_RETURN_CURRENT_POSITION_NOT_FOUND")
    situation = connection.execute("SELECT * FROM m5_assessment_situations WHERE id=%s" + suffix,
                                   (position["current_as_db_id"],)).fetchone()
    return dict(cycle), dict(session), dict(position), dict(situation)


def record_controlled_absence(connection, *, cycle_id: str, expected_as_id: str,
                              source_ref: str, recognized_at: datetime) -> dict:
    """Test seam: production D08 event source intentionally does not exist yet."""
    cycle, session, position, situation = _context(connection, cycle_id, lock=True)
    if cycle["usage_scope"] != "qa":
        raise ValueError("M7_RETURN_CONTROLLED_EVENT_QA_ONLY")
    if cycle["status"] in TERMINAL_CYCLE or situation["status"] not in {"active", "paused", "scenario_ended"}:
        raise ValueError("M7_RETURN_NOT_APPLICABLE")
    if str(situation["assessment_situation_id"]) != expected_as_id:
        raise ValueError("M7_RETURN_STALE_CURRENT_AS")
    if recognized_at.tzinfo is None:
        raise ValueError("M7_RETURN_RECOGNIZED_AT_TZ_REQUIRED")
    recognized_at = recognized_at.astimezone(timezone.utc)
    open_interval = connection.execute(
        "SELECT started_at FROM m5_cycle_time_intervals WHERE cycle_db_id=%s AND ended_at IS NULL FOR UPDATE",
        (cycle["id"],),
    ).fetchone()
    if not open_interval or recognized_at < open_interval["started_at"]:
        raise ValueError("M7_RETURN_RECOGNIZED_AT_OUTSIDE_ACTIVE_INTERVAL")
    if recognized_at > datetime.now(timezone.utc):
        raise ValueError("M7_RETURN_RECOGNIZED_AT_IN_FUTURE")
    policy = _saved_policy(connection, cycle)
    policy_ref = {"id": policy["id"], "version": policy["version"], "checksum": checksum(policy)}
    prior = connection.execute("SELECT * FROM m7_return_absence_events WHERE cycle_db_id=%s AND source_ref=%s",
                               (cycle["id"], source_ref)).fetchone()
    if prior:
        return dict(prior)
    if connection.execute("SELECT 1 FROM m7_return_absence_events WHERE cycle_db_id=%s AND status='recognized'",
                          (cycle["id"],)).fetchone():
        raise ValueError("M7_RETURN_EVENT_ALREADY_OPEN")
    connection.execute("UPDATE m5_cycle_time_intervals SET ended_at=%s WHERE cycle_db_id=%s AND ended_at IS NULL",
                       (recognized_at, cycle["id"]))
    operation_ref = f"return:{source_ref}"
    connection.execute("""INSERT INTO m5_cycle_time_intervals
        (cycle_db_id,session_db_id,interval_type,started_at,reason,operation_ref)
        VALUES(%s,%s,'blocking_system_wait',%s,'controlled_return_absence',%s)""",
        (cycle["id"], session["id"], recognized_at, operation_ref))
    return dict(connection.execute("""INSERT INTO m7_return_absence_events
        (id,cycle_db_id,session_db_id,position_id,assessment_situation_db_id,source_kind,source_ref,
         recognized_at,policy_ref_json,status)
        VALUES(%s,%s,%s,%s,%s,'controlled_fixture',%s,%s,%s::jsonb,'recognized') RETURNING *""",
        (uuid4(), cycle["id"], session["id"], position["id"], situation["id"], source_ref,
         recognized_at, json.dumps(policy_ref))).fetchone())


def read_return_state(connection, *, cycle_id: str, owner_user_id: int,
                      evaluated_at: datetime | None = None) -> dict:
    cycle, _session, position, situation = _context(connection, cycle_id)
    if int(cycle["owner_user_id"]) != int(owner_user_id):
        raise ValueError("M7_CYCLE_NOT_FOUND")
    policy = _saved_policy(connection, cycle)
    timing = read_cycle(connection, cycle_id)
    route = replacement_metadata(connection, cycle["id"])
    from Api.participant_dashboard import cycle_progress
    participant_progress = cycle_progress(connection, cycle)
    planned_positions = participant_progress["planned_total"]
    event = connection.execute("SELECT * FROM m7_return_absence_events WHERE cycle_db_id=%s AND status='recognized' ORDER BY created_at DESC LIMIT 1",
                               (cycle["id"],)).fetchone()
    now = evaluated_at or datetime.now(timezone.utc)
    limit_reached = (cycle["status"] in TERMINAL_CYCLE or timing["remaining_seconds"] <= 0 or
                     bool(timing["calendar_deadline"] and now >= timing["calendar_deadline"]))
    if limit_reached:
        action, absence_seconds, event_id = "time_limit_reached", None, str(event["id"]) if event else None
    elif not event:
        action, absence_seconds, event_id = "connected", None, None
    else:
        action = "continue_current"
        absence_seconds = max(0, int((now - event["recognized_at"]).total_seconds()))
        event_id = str(event["id"])
    progress = {**route["progress"]}
    progress["total_positions"] = planned_positions
    return {"cycle_id": cycle_id, "collection_status": cycle["status"],
            "position_no": position["position_no"],
            "current_assessment_situation_id": str(situation["assessment_situation_id"]),
            "current_assessment_situation_status": situation["status"],
            "absence_event_id": event_id, "recognized_absence_seconds": absence_seconds,
            "allowed_action": action, "remaining_seconds": timing["remaining_seconds"],
            "calendar_deadline": timing["calendar_deadline"], "progress": progress,
            "participant_progress": participant_progress,
            "planned_positions": planned_positions,
            "planned_total": planned_positions is not None,
            "heartbeat_interval_seconds": int(policy["heartbeat_interval_seconds"]),
            "presence_lease_seconds": int(policy["presence_lease_seconds"]),
            "policy_ref": {"id": policy["id"], "version": policy["version"], "checksum": checksum(policy)}}


def continue_return(connection, *, cycle_id: str, position_no: int, expected_as_id: str,
                    expected_state: str, key: str, owner_user_id: int,
                    generation_operation_id: str | None = None,
                    evaluated_at: datetime | None = None) -> dict:
    cycle, session, position, situation = _context(connection, cycle_id, lock=True)
    if int(cycle["owner_user_id"]) != int(owner_user_id):
        raise ValueError("M7_CYCLE_NOT_FOUND")
    _saved_policy(connection, cycle)
    request = {"position_no": position_no, "expected_as_id": expected_as_id,
               "expected_state": expected_state, "generation_operation_id": generation_operation_id}
    digest = checksum(request)
    prior = connection.execute("SELECT * FROM m7_return_commands WHERE cycle_db_id=%s AND request_key=%s",
                               (cycle["id"], key)).fetchone()
    if prior:
        if prior["request_checksum"] != digest:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return dict(prior["result_json"])
    if cycle["status"] in TERMINAL_CYCLE:
        raise ValueError("M7_COLLECTION_CLOSED")
    if situation["status"] not in {"active", "paused", "scenario_ended"}:
        raise ValueError("M7_RETURN_NOT_APPLICABLE")
    if position["position_no"] != position_no or str(situation["assessment_situation_id"]) != expected_as_id or situation["status"] != expected_state:
        raise ValueError("M7_RETURN_STALE_CURRENT_AS")
    event = connection.execute("SELECT * FROM m7_return_absence_events WHERE cycle_db_id=%s AND status='recognized' FOR UPDATE",
                               (cycle["id"],)).fetchone()
    if not event:raise ValueError("M7_RETURN_ACTIVE_CONNECTION")
    from Api.m7_completion import _effective_limit
    if _effective_limit(connection, cycle) != (None, None):
        raise ValueError("M7_TIME_LIMIT_REACHED")
    now = evaluated_at or datetime.now(timezone.utc)
    elapsed = max(0, int((now - event["recognized_at"]).total_seconds()))
    return_wait = connection.execute("""SELECT operation_ref FROM m5_cycle_time_intervals
        WHERE cycle_db_id=%s AND ended_at IS NULL AND interval_type='blocking_system_wait'
          AND (operation_ref=%s OR starts_with(operation_ref,%s)) FOR UPDATE""",
        (cycle["id"], f"return:{event['source_ref']}", f"return:{event['source_ref']}:")).fetchone()
    if return_wait:
        end_blocking_wait(connection, cycle_db_id=cycle["id"], session_db_id=session["id"],
                          operation_ref=return_wait["operation_ref"], reason="explicit_return_continue")
    timing = read_cycle(connection, cycle_id)
    result = {"cycle_id": cycle_id, "position_no": position_no, "status": "active", "branch": "continued_current",
              "assessment_situation_id": expected_as_id, "recognized_absence_seconds": elapsed,
              "remaining_seconds": timing["remaining_seconds"],
              "calendar_deadline": timing["calendar_deadline"].isoformat()}
    connection.execute("UPDATE m7_return_absence_events SET status='consumed',consumed_at=NOW(),result_json=%s::jsonb WHERE id=%s",
                       (json.dumps(result), event["id"]))
    if situation['status']=='scenario_ended':
        from Api.m7_clarification import sync_interim_wait
        sync_interim_wait(connection,situation)
    connection.execute("INSERT INTO m7_return_commands VALUES(%s,%s,%s,%s::jsonb,NOW())",
                       (cycle["id"], key, digest, json.dumps(result)))
    return result
