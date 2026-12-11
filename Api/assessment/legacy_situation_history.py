"""Только чтение прежних AS; новые исполнения находятся в assessment.runtime."""
from uuid import UUID
from Api.m5_case_runtime import checksum
from Api.assessment.legacy_json import checksum as functional_checksum
from Api.assessment import legacy_scenario_history as legacy
from Api.snapshot_integrity import (SnapshotIntegrityError,SNAPSHOT_INTEGRITY_FAILED,
 SNAPSHOT_OWNER_MISMATCH,SNAPSHOT_DEPENDENCY_UNAVAILABLE,SNAPSHOT_COMPOSITION_MISMATCH)

def _as_row(connection, assessment_situation_id: str):
    row = connection.execute("SELECT * FROM m5_assessment_situations WHERE assessment_situation_id=%s",
                             (UUID(assessment_situation_id),)).fetchone()
    if not row:
        raise ValueError("M5_AS_NOT_FOUND")
    snapshot = row.get("snapshot_json")
    if not isinstance(snapshot, dict) or checksum(snapshot) != row.get("snapshot_checksum"):
        raise SnapshotIntegrityError(SNAPSHOT_INTEGRITY_FAILED, "M5 AS checksum does not match payload.")
    if str(snapshot.get("assessment_situation_id")) != str(row["assessment_situation_id"]):
        raise SnapshotIntegrityError(SNAPSHOT_OWNER_MISMATCH, "M5 AS snapshot belongs to another AS.")
    if (str((snapshot.get("cycle_ref") or {}).get("id")) != str(row.get("cycle_db_id"))
            or str((snapshot.get("session_ref") or {}).get("id")) != str(row.get("session_db_id"))):
        raise SnapshotIntegrityError(SNAPSHOT_OWNER_MISMATCH, "M5 AS Cycle/Session ownership mismatch.")
    execution_payload = row.get("execution_payload_json")
    execution_ref = snapshot.get("execution_payload_ref") or {}
    if not isinstance(execution_payload, dict) or checksum(execution_payload) != execution_ref.get("checksum"):
        raise SnapshotIntegrityError(
            SNAPSHOT_INTEGRITY_FAILED,
            "M5 execution payload checksum does not match its frozen reference.",
        )
    dependencies = connection.execute(
        """
        SELECT cv.case_id, cv.case_version, cv.content_checksum, pp.checksum AS profile_checksum
        FROM m5_case_versions cv
        JOIN assessment_personalized_profiles pp ON pp.id = %s
        WHERE cv.id = %s
        """,
        (row["personalized_profile_id"], row["case_version_id"]),
    ).fetchone()
    if not dependencies:
        raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "M5 AS dependency is unavailable.")
    case_ref = snapshot.get("case_ref") or {}
    profile_ref = snapshot.get("profile_ref") or {}
    functional = ((execution_payload.get("ai_operations") or {}).get("functional_personalization") or {})
    layers = functional.get("indicator_target_layers")
    layer_integrity = (
        functional.get("schema_version") == 2
        or (
            functional.get("schema_version") == 3
            and isinstance(layers, dict)
            and layers == (functional.get("accepted_as") or {}).get("IndicatorTargetLayers")
            and functional_checksum(layers) == functional.get("indicator_target_layers_checksum")
        )
    )
    functional_case_ok = bool(functional) and (
        layer_integrity
        and case_ref.get("checksum") == functional.get("compiled_case_checksum")
        and ((functional.get("source_snapshot") or {}).get("refs") or {}).get("case", {}).get(
            "case_version_checksum") == dependencies["content_checksum"]
    )
    if (
        case_ref.get("id") != dependencies["case_id"]
        or str(case_ref.get("version")) != str(dependencies["case_version"])
        or (case_ref.get("checksum") != dependencies["content_checksum"] and not functional_case_ok)
        or profile_ref.get("checksum") != dependencies["profile_checksum"]
        or profile_ref.get("id") != f"assessment_personalized_profiles:{row['personalized_profile_id']}"
    ):
        raise SnapshotIntegrityError(
            SNAPSHOT_COMPOSITION_MISMATCH,
            "M5 AS references do not match its frozen CaseVersion or PersonalizedProfile.",
        )
    return row

def trace(connection, assessment_situation_id: str) -> dict:
    row = _as_row(connection, assessment_situation_id)
    turns = [dict(x) for x in connection.execute("SELECT * FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s ORDER BY sequence_no", (row["id"],)).fetchall()]
    character_names = {x['character_id']: x['name_and_role'] for x in row['execution_payload_json'].get('characters', [])}
    if legacy.scenario_contract(row["execution_payload_json"]):
        from Api.assessment.legacy_scenario_history import FACILITATOR

        character_names[FACILITATOR] = "Ведущий"
    for turn in turns:
        if turn['speaker_type'] == 'character':
            turn['speaker_name'] = character_names.get(turn['speaker_id'])
    events = [dict(x) for x in connection.execute("SELECT * FROM m5_scenario_events WHERE assessment_situation_db_id=%s ORDER BY sequence_no", (row["id"],)).fetchall()]
    state = connection.execute("SELECT * FROM m5_scenario_states WHERE assessment_situation_db_id=%s", (row["id"],)).fetchone()
    decisions = [dict(x) for x in connection.execute(
        "SELECT * FROM m5_rule_decisions WHERE assessment_situation_db_id=%s ORDER BY id", (row["id"],)).fetchall()]
    ai_attempts = [dict(x) for x in connection.execute(
        "SELECT * FROM m5_ai_attempts WHERE assessment_situation_db_id=%s ORDER BY id", (row["id"],)).fetchall()]
    c54_receipts = [dict(x) for x in connection.execute(
        "SELECT * FROM m5_c54_receipts WHERE assessment_situation_db_id=%s ORDER BY id", (row["id"],)).fetchall()]
    return {"assessment_situation_id": assessment_situation_id, "status": row["status"], "turns": turns,
            "events": events, "state": dict(state) if state else None, "decisions": decisions,
            "ai_attempts": ai_attempts, "c54_receipts": c54_receipts}
