from __future__ import annotations

import json
from uuid import UUID, uuid4


def ensure_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_route_positions (
        id UUID PRIMARY KEY,
        cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        plan_revision_id UUID NOT NULL,
        position_no INTEGER NOT NULL CHECK(position_no > 0),
        case_id TEXT NOT NULL,
        case_version TEXT NOT NULL,
        expected_targets_json JSONB NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('not_presented','in_progress','awaiting_replacement','completed')),
        current_as_db_id BIGINT REFERENCES m5_assessment_situations(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        FOREIGN KEY(plan_revision_id,cycle_db_id) REFERENCES m7_plan_revisions(id,cycle_db_id),
        UNIQUE(cycle_db_id,position_no), UNIQUE(current_as_db_id), UNIQUE(id,cycle_db_id))""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_route_position_as_history (
        position_id UUID NOT NULL REFERENCES m7_route_positions(id),
        assessment_situation_db_id BIGINT NOT NULL UNIQUE REFERENCES m5_assessment_situations(id),
        ordinal INTEGER NOT NULL CHECK(ordinal > 0),
        disposition TEXT NOT NULL CHECK(disposition IN ('current','replaced')),
        replacement_operation_id UUID,
        exclusion_reason TEXT,
        attached_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        replaced_at TIMESTAMPTZ,
        PRIMARY KEY(position_id,ordinal))""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_m7_position_one_current
        ON m7_route_position_as_history(position_id) WHERE disposition='current'""")
    connection.execute("""CREATE TABLE IF NOT EXISTS m7_as_replacement_operations (
        id UUID PRIMARY KEY,
        cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id),
        position_id UUID NOT NULL,
        request_key TEXT NOT NULL,
        request_hash TEXT NOT NULL,
        expected_as_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id),
        expected_state TEXT NOT NULL,
        reason TEXT NOT NULL,
        policy_ref_json JSONB NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('preparing','preparation_failed','completed')),
        candidate_as_db_id BIGINT REFERENCES m5_assessment_situations(id),
        result_json JSONB,
        error_code TEXT,
        created_by BIGINT NOT NULL REFERENCES users(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        completed_at TIMESTAMPTZ,
        FOREIGN KEY(position_id,cycle_db_id) REFERENCES m7_route_positions(id,cycle_db_id),
        UNIQUE(cycle_db_id,request_key))""")
    connection.execute("""DO $$ BEGIN
        ALTER TABLE m7_route_position_as_history ADD CONSTRAINT fk_m7_position_replacement
            FOREIGN KEY(replacement_operation_id) REFERENCES m7_as_replacement_operations(id);
        EXCEPTION WHEN duplicate_object THEN NULL; END $$""")


def attach_initial(connection, *, decision_id, as_db_id: int) -> dict:
    decision = connection.execute(
        "SELECT cycle_db_id,plan_revision_id,selected_case_id,selected_case_version,expected_targets_json "
        "FROM m7_route_decisions WHERE id=%s", (decision_id,),
    ).fetchone()
    existing = connection.execute(
        "SELECT * FROM m7_route_positions WHERE current_as_db_id=%s", (as_db_id,),
    ).fetchone()
    if existing:
        return dict(existing)
    position_no = int(connection.execute(
        "SELECT COALESCE(MAX(position_no),0)+1 AS value FROM m7_route_positions WHERE cycle_db_id=%s",
        (decision["cycle_db_id"],),
    ).fetchone()["value"])
    position_id = uuid4()
    row = connection.execute("""INSERT INTO m7_route_positions
        (id,cycle_db_id,plan_revision_id,position_no,case_id,case_version,expected_targets_json,state,current_as_db_id)
        VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,'not_presented',%s) RETURNING *""",
        (position_id, decision["cycle_db_id"], decision["plan_revision_id"], position_no,
         decision["selected_case_id"], decision["selected_case_version"],
         json.dumps(decision["expected_targets_json"]), as_db_id)).fetchone()
    connection.execute("""INSERT INTO m7_route_position_as_history
        (position_id,assessment_situation_db_id,ordinal,disposition)
        VALUES(%s,%s,1,'current')""", (position_id, as_db_id))
    return dict(row)


def mark_presented(connection, as_db_id: int) -> None:
    connection.execute("""UPDATE m7_route_positions SET state='in_progress',updated_at=NOW()
        WHERE current_as_db_id=%s AND state='not_presented'""", (as_db_id,))


def is_excluded(connection, as_db_id: int) -> bool:
    return connection.execute("""SELECT 1 FROM m7_route_position_as_history
        WHERE assessment_situation_db_id=%s AND disposition='replaced'""", (as_db_id,)).fetchone() is not None


def replacement_metadata(connection, cycle_db_id: int) -> dict:
    positions = connection.execute("""SELECT p.*,s.assessment_situation_id AS current_as_id,s.status AS current_as_status
        FROM m7_route_positions p LEFT JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
        WHERE p.cycle_db_id=%s ORDER BY p.position_no""", (cycle_db_id,)).fetchall()
    history = connection.execute("""SELECT h.position_id,h.ordinal,h.disposition,h.exclusion_reason,
        h.replacement_operation_id,s.assessment_situation_id
        FROM m7_route_position_as_history h JOIN m7_route_positions p ON p.id=h.position_id
        JOIN m5_assessment_situations s ON s.id=h.assessment_situation_db_id
        WHERE p.cycle_db_id=%s ORDER BY p.position_no,h.ordinal""", (cycle_db_id,)).fetchall()
    by_position: dict[str, list] = {}
    for item in history:
        by_position.setdefault(str(item["position_id"]), []).append({
            "ordinal": item["ordinal"], "assessment_situation_id": str(item["assessment_situation_id"]),
            "disposition": item["disposition"], "exclusion_reason": item["exclusion_reason"],
            "replacement_operation_id": str(item["replacement_operation_id"]) if item["replacement_operation_id"] else None,
        })
    values = [{
        "position_id": str(p["id"]), "position_no": p["position_no"], "case_id": p["case_id"],
        "case_version": p["case_version"],
        "state": "completed" if p["current_as_status"] == "closed" else p["state"],
        "current_assessment_situation_id": str(p["current_as_id"]) if p["current_as_id"] else None,
        "expected_targets": p["expected_targets_json"], "history": by_position.get(str(p["id"]), []),
    } for p in positions]
    return {"schema_version": 1, "positions": values,
            "progress": {"total_positions": len(values),
                         "completed_positions": sum(1 for value in values if value["state"] == "completed")}}
