"""Привязка W02 к назначению. Старая форма с отметками нужна только для проверки исторического повтора."""

from Api import assessment_assignment_sources, m5_one_reply_catalog as catalog
from Api.assessment import one_reply
from Api.assessment.one_reply_templates import PROFILE_REQUIRED, valid_value
from Api.assessment.validation import decode_json, require
from Api.m5_case_runtime import checksum
from Api.one_reply_profile import MANDATE_SCHEMA_VERSION, read_mandate


STALE = "ONE_REPLY_MANDATE_STALE"
CONDITIONS = catalog.ROOT / "assessment_definitions/cases/competencies_4k/specialist-one-reply-mandate/1.0.0/conditions.json"
CONDITIONS_SHA256 = "51b54c66294aabf2a254ad9d1d57bb33a0c00a4f6a23a13389e096ac8f4ffac0"


def _conditions():
    """Сверяем каждую формулировку с ограничением единственного параметра М4."""
    data = CONDITIONS.read_bytes()
    require(catalog.digest(data) == CONDITIONS_SHA256, STALE)
    document = decode_json(data)
    entries = catalog.trusted_manifest()["cases"]
    require(document["manifest_sha256"] == catalog.MANIFEST_SHA256
            and len(document["cases"]) == len(entries), STALE)
    cases = []
    for item, entry in zip(document["cases"], entries):
        raw = (catalog.ROOT / catalog.CATALOG_PATH / entry["name"]).read_bytes()
        require(item["id"] == entry["case_id"] and catalog.digest(raw) == entry["sha256"], STALE)
        fields = decode_json(raw)["Сценарий"]["Параметры персонализации"]
        require([f["Ограничение"] for f in fields if f["Источник"] == catalog.M4]
                == [item["source_condition"]], STALE)
        cases.append({"id": item["id"], "condition": item["condition"]})
    return cases


def scope(connection, user_id, readiness, *, lock=False):
    """Используем закреплённое назначение, даже если у организации уже другая программа."""
    assignment_id = readiness.get("assignment_id")
    if (not assignment_id or readiness.get("assignment_ref") != "specialist-pilot"
            or one_reply.admission() != "shared_test"):
        return None
    row = connection.execute("""SELECT a.assignment_id, a.owner_user_id, a.program_checksum,
            a.profile_id, p.code, p.version, p.definition_checksum,
            a.plan_json #> '{profile,content,user_context}' AS confirmed_profile,
            p.source_refs_json->'assessment_execution'->>'admission' AS admission
        FROM organization_assessment_assignments oa
        JOIN assessments a ON a.assignment_id=oa.id AND a.owner_user_id=oa.recipient_user_id
        JOIN assessment_program_definitions p ON p.id=a.program_definition_id
        WHERE oa.id=%s AND oa.organization_id=%s AND oa.recipient_user_id=%s
          AND oa.assignment_ref=%s AND oa.status='active' AND oa.revoked_at IS NULL"""
        + (" FOR UPDATE OF oa, a" if lock else ""),
        (assignment_id, readiness["organization_id"], user_id, readiness["assignment_ref"])).fetchone()
    if not row or not one_reply.selected(row):
        return None
    try:
        mode = one_reply.require_program_environment(connection, one_reply.package_version(row))
    except PermissionError as exc:
        raise ValueError(STALE) from exc
    if mode != "shared_test" or row["admission"] != mode or row["program_checksum"] != row["definition_checksum"]:
        raise ValueError(STALE)
    binding = assessment_assignment_sources.current_binding(
        connection, user_id=user_id, organization_id=readiness["organization_id"],
        assignment_ref=readiness["assignment_ref"], questionnaire_revision_id=readiness["questionnaire_revision_id"])
    if not binding or binding["assignment_id"] != assignment_id:
        raise ValueError(STALE)
    mandate, _ = read_mandate(row.pop("confirmed_profile") or {})
    return {**row, "binding_id": binding["id"], "confirmed_mandate": mandate}


def public(scope, position):
    data = {"assignment_id": scope["assignment_id"], "position": position if valid_value(position) else "",
            "cases": _conditions()}
    # Не привязываем ревизию к profile_id, который появляется при первой записи.
    revision = checksum([data, scope["owner_user_id"], scope["binding_id"],
                         scope["program_checksum"], catalog.MANIFEST_SHA256, CONDITIONS_SHA256])
    return {**data, "revision": revision}


def confirmed(scope, position, supplied):
    """Только сервер переводит отмеченные ID в ссылки на закреплённые версии паспортов."""
    if supplied is None:
        raise ValueError(PROFILE_REQUIRED)
    frozen = scope["profile_id"] is not None
    saved = scope.get("confirmed_mandate") or {}
    expected = public(scope, saved.get("function") if frozen else position)
    if supplied["assignment_id"] != expected["assignment_id"] or supplied["revision"] != expected["revision"]:
        raise ValueError(STALE)
    if frozen and saved.get("revision") != expected["revision"]:
        raise ValueError(STALE)
    selected = supplied["confirmed_cases"]
    cases = expected["cases"]
    if not expected["position"] or len(selected) != len(cases) or set(selected) != {item["id"] for item in cases}:
        raise ValueError(PROFILE_REQUIRED)
    if frozen:
        return saved
    return {"schema_version": MANDATE_SCHEMA_VERSION, "function": position,
            "assignment_id": expected["assignment_id"], "revision": expected["revision"],
            "conditions_checksum": CONDITIONS_SHA256,
            "confirmed_cases": [item["sha256"] for item in catalog.trusted_manifest()["cases"]], "facts": {}}
