"""Проверка композиции снимка исторической AS на синтетических данных."""
from uuid import UUID
from Api.m5_case_runtime import checksum
from .legacy_json import checksum as functional_checksum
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
