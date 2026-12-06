"""Lineage for versioned M4 inputs passed to model calls in internal reviews."""

from __future__ import annotations

import json

from Api import cycle_review_store as store


SECTIONS = {
    "organization_context": "organization",
    "role_profile": "role",
    "user_context": "participant",
}
DIRECT_PROFILE = {"generator", "tester", "challenger", "repair"}
ANSWER_FIELDS = ("regular_tasks", "decision_situations", "constraints_and_interactions")
PROJECTION_ROLES = DIRECT_PROFILE | {
    "context_review", "profile_fit", "profile_work_task", "m5-specialist-profile-evidence",
    "m5-specialist-profile-verification", "m8-description", "m8-description-validation",
}
M8_FIELDS = (
    "user_context/regular_tasks", "user_context/decision_situations",
    "user_context/constraints_and_interactions", "role_profile/card/typical_tasks",
    "organization_context/activity_description",
)
QUESTIONNAIRE_FIELDS = {
    "C01": {"name", "organization_type", "industry", "activity_description"},
    "C17": {"case_reality_level", "organization_name_usage_rules", "restrictions"},
}


def pointer(*parts):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _path(value):
    return tuple(value.strip("/").split("/")) if isinstance(value, str) and value else ()


def _get(node, parts):
    for part in parts:
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and str(part).isdecimal() and len(str(part)) <= 9 and int(part) < len(node):
            node = node[int(part)]
        else:
            return False, None
    return True, node


def fields(node, path=()):
    if isinstance(node, dict) and node:
        for key, value in node.items():
            yield from fields(value, (*path, key))
    else:
        yield path, node


def _profile(connection, run_no, profile_id):
    return connection.execute("""SELECT p.id,p.checksum,p.content_json,
          jsonb_build_object('id',oc.id,'version',oc.version,'checksum',oc.checksum,
                             'manifest',oc.source_manifest_json) AS organization,
          jsonb_build_object('id',uc.id,'version',uc.version,'checksum',uc.checksum) AS participant,
          jsonb_build_object('id',r.id,'version',r.version,'checksum',r.checksum) AS role
        FROM internal_cycle_review_runs run
        JOIN organization_assessment_assignments a ON a.id=run.assignment_id
        LEFT JOIN m5_cycles c ON c.cycle_id=run.cycle_id
        JOIN assessment_personalized_profiles p ON p.id=COALESCE(%s,c.personalized_profile_id)
           AND p.user_id=a.recipient_user_id AND p.organization_id=a.organization_id
        LEFT JOIN assessment_organization_context_versions oc ON oc.id=p.organization_context_version_id
        LEFT JOIN assessment_user_context_versions uc ON uc.id=p.user_context_version_id
        LEFT JOIN assessment_role_profile_versions r ON r.id=p.role_profile_version_id
        WHERE run.run_no=%s""", (profile_id, run_no)).fetchone()


def record_profile(connection, run_no, confirmation, *, source_position=None):
    """Freeze known source mappings while the confirmed profile is created."""
    profile = _profile(connection, run_no, confirmation["personalized_profile_id"])
    if not profile:
        return
    org = profile["organization"]
    questionnaire_id = (org.get("manifest") or {}).get("questionnaire_revision_id")
    questionnaire = connection.execute("""SELECT id,template_version,source_checksum,answers_json
        FROM questionnaire_response_revisions
        WHERE id=%s AND organization_context_version_id=%s""", (questionnaire_id, org["id"])).fetchone()
    answers = confirmation["answers_json"]
    source_items = answers.get("items") or []
    lineage = []
    for path, value in fields(profile["content_json"]):
        if len(path) < 2 or path[0] not in SECTIONS:
            continue
        source = profile[SECTIONS[path[0]]]
        source_ref = {"kind": SECTIONS[path[0]], **{key: source.get(key) for key in ("id", "version", "checksum")},
                      "path": pointer(*path[1:])}
        step = {"field": pointer(*path), "value": value, "source": source_ref,
                "transform": "frozen_copy"}
        if questionnaire and path[0] == "organization_context":
            for section, keys in QUESTIONNAIRE_FIELDS.items():
                if path[1] in keys:
                    upstream_path = (section, *path[1:])
                    found, answer = _get(questionnaire["answers_json"], upstream_path)
                    if found and answer == value:
                        step["upstream"] = {
                            "kind": "questionnaire", "id": questionnaire["id"],
                            "version": questionnaire["template_version"], "checksum": questionnaire["source_checksum"],
                            "path": pointer(*upstream_path), "value": answer, "transform": "confirmed_questionnaire_selection",
                        }
        if path[0] == "user_context" and answers.get("schema_variant") != "student":
            field = path[1]
            if field in ANSWER_FIELDS:
                index = ANSWER_FIELDS.index(field)
                if index < len(source_items) and source_items[index].get("raw_answer") == value:
                    item = source_items[index]
                    step["upstream"] = {"kind": "acquaintance", "id": confirmation["id"],
                                        "version": item.get("question_version"),
                                        "checksum": confirmation["answers_checksum"],
                                        "question": item.get("question_text"),
                                        "path": pointer("items", index, "raw_answer"),
                                        "value": item["raw_answer"], "transform": item.get("normalization_source")}
            elif field == "position_or_status" and str(source_position or "").strip() == value:
                step["upstream"] = {"kind": "position_at_confirmation", "id": confirmation["id"],
                                    "path": "/job_description", "value": source_position,
                                    "transform": "strip"}
        lineage.append(step)
    store.append(connection, run_no, "profile_provenance", {},
                 {"profile_id": profile["id"], "profile_checksum": profile["checksum"], "fields": lineage})


def _quoted_fields(node, path):
    if isinstance(node, dict):
        if source := _path(node.get("path")):
            if "quote" in node:
                yield (*path, "quote"), source, "quoted_excerpt"
        for key, value in node.items():
            yield from _quoted_fields(value, (*path, key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _quoted_fields(value, (*path, index))


def _projections(payload, role):
    """Yield actual JSON addresses and their documented profile source paths."""
    if role in DIRECT_PROFILE:
        yield ("profile",), (), "projection"
        yield from _quoted_fields(payload.get("work_task"), ("work_task",))
        _, p00 = _get(payload, ("spec02_p00", "profile_sources"))
        if isinstance(p00, dict):
            for ref in p00:
                source = _path(ref.removeprefix("profile/"))
                if source:
                    yield ("spec02_p00", "profile_sources", ref), source, "nonempty_text_list"
    elif role == "context_review":
        yield ("sources", "context"), (), "projection"
    elif role == "profile_fit":
        yield ("profile",), ("user_context",), "projection"
    elif role in {"m5-specialist-profile-evidence", "m5-specialist-profile-verification", "profile_work_task"}:
        for key in ("profile", "work_object_context", "source_context"):
            value = payload.get(key)
            if isinstance(value, dict):
                for ref in value:
                    if source := _path(ref):
                        yield (key, ref), source, "projection"
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    if isinstance(item, dict) and (source := _path(item.get("path"))):
                        yield (key, index, "text"), source, "projection"
        for key in ("evidence", "profile_fit_basis"):
            yield from _quoted_fields(payload.get(key), (key,))


def _confirmed_context_bindings(profile, payload, role):
    prefix = ("evidence", "context") if role == "m8-description-validation" else ("context",)
    found, values = _get(payload, prefix)
    if not found or not isinstance(values, list):
        return None
    rows = []
    expected = []
    for field in M8_FIELDS:
        source_path = _path(field)
        _, raw = _get(profile, source_path)
        items = enumerate(raw) if isinstance(raw, list) else [(None, raw)]
        for index, item in items:
            text = str(item or "").strip()
            if text:
                expected.append({"ref": field.replace("/", "."), "text": text[:1000]})
                rows.append(((*prefix, len(rows), "text"),
                             source_path if index is None else (*source_path, index), "strip_and_limit_1000"))
    return rows if expected == values else None


def _bind(profile, payload, role):
    if role in {"m8-description", "m8-description-validation"}:
        bindings = _confirmed_context_bindings(profile, payload, role)
        return (bindings, True) if bindings is not None else ([], False)
    projections = list(_projections(payload, role))
    if not projections:
        return [], False
    values = []
    coverage = True
    for target, source, transform in projections:
        if source and source[0] not in SECTIONS:
            continue
        exists, sent = _get(payload, target)
        if not exists or (not source and not isinstance(sent, dict)):
            coverage = False
            continue
        for trail, item in fields(sent):
            source_path = (*source, *trail)
            if not source_path or source_path[0] not in SECTIONS:
                continue
            present, raw = _get(profile, source_path)
            if transform == "nonempty_text_list":
                raw_items = raw if isinstance(raw, list) else [raw]
                raw = [value for value in raw_items if isinstance(value, str) and value.strip()]
            matches = type(raw) is type(item) and raw == item
            excerpt = (transform == "quoted_excerpt" and isinstance(item, str) and isinstance(raw, str)
                       and bool(item.strip()) and item in raw)
            if present and (matches or excerpt):
                values.append(((*target, *trail), source_path, transform))
            elif item not in ({}, []):
                coverage = False
    return values, coverage


def capture(connection, run_no, scope, messages, *, cache=None):
    """Persist addresses for known projections of the frozen profile, without text searches."""
    role = scope.get("role")
    if role not in PROJECTION_ROLES:
        return None
    profile_id = scope.get("frozen_profile_id")
    profile_key = (run_no, profile_id, scope.get("cycle_id"))
    profile = cache.get(profile_key) if cache is not None else None
    if profile is None:
        profile = _profile(connection, run_no, profile_id)
        if profile and cache is not None:
            cache[profile_key] = profile
    if not profile:
        return None
    rows = []
    coverage = False
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        try:
            payload = json.loads(content)
        except (ValueError, RecursionError):
            continue
        if not isinstance(payload, dict):
            continue
        try:
            values, complete = _bind(profile["content_json"], payload, role)
        except (RecursionError, TypeError, ValueError):
            continue
        coverage |= complete
        for target, source, transform in values:
            binding = {"field": pointer(*source), "message": index, "address": pointer(*target),
                       "transform": transform}
            if transform != "projection":
                _, binding["value"] = _get(payload, target)
            rows.append(binding)
    return {"profile_id": profile["id"], "profile_checksum": profile["checksum"],
            "coverage": "profile_projection" if coverage else "undetermined",
            "bindings": rows}
