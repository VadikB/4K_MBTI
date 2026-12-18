"""Read-only UX-CMP01 projection for two immutable assessee reports."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


CONTRACT_VERSION = "m8-report-comparison/1.2.0"
REASON_LABELS = {
    "different_role": "Роли в оценках различаются.",
    "role_snapshot_missing": "Не сохранено достаточное подтверждение роли.",
    "m2_composition_not_confirmed": "Совпадение состава навыков не подтверждено.",
    "m2_sources_not_confirmed": "Совпадение версий методологии не подтверждено.",
    "m6_rules_not_confirmed": "Совпадение правил расчёта не подтверждено.",
    "assessment_context_not_confirmed": "Сопоставимость условий оценки не подтверждена.",
    "assessment_conditions_not_confirmed": "Сопоставимость бюджета, календарного окна и правил возврата не подтверждена.",
    "role_requirements_not_confirmed": "Сопоставимость требований роли не подтверждена.",
    "partial_cycle": "Одна из оценок завершена не полностью.",
    "full_score_required": "Для одного из срезов нет полного результата по навыку.",
    "numeric_score_missing": "В одном из срезов нет числового результата.",
    "skill_definition_not_confirmed": "Совпадение определения навыка не подтверждено.",
    "skill_absent_in_previous_cycle": "В предыдущей оценке навык отсутствует.",
    "skill_absent_in_current_cycle": "В текущей оценке навык отсутствует.",
    "skill_composition_not_confirmed": "Состав показателя по навыку не подтверждён.",
    "skill_composition_changed": "Обязательный или включённый состав показателя изменился.",
    "score_completeness_changed": "Полный и частичный результаты не являются одним показателем.",
    "score_completeness_conflict": "Сохранённые сведения о полноте результата противоречат друг другу.",
    "score_completeness_not_confirmed": "Полнота результата не подтверждена.",
}


def _score(skill: dict[str, Any]) -> Decimal | None:
    score = skill.get("score")
    if not isinstance(score, dict) or score.get("value") is None:
        return None
    try:
        value = Decimal(str(score["value"]))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _same(left: Any, right: Any) -> bool:
    return left is not None and right is not None and left == right


def _skill_definition(skill: dict[str, Any]) -> dict[str, Any]:
    return {key: skill.get(key) for key in (
        "skill_id", "skill_code", "skill_name", "skill_description",
        "competency_id",
    )}


def _substantive_ref(value: Any) -> Any:
    if not isinstance(value, dict):
        return None
    # IDs identify storage rows, while a saved checksum identifies their contents.
    result = {key: item for key, item in value.items() if key not in {"id", "revision_id", "db_id"}}
    return result if result.get("checksum") else None


def _indicator_set(presentation: dict[str, Any], key: str) -> frozenset[str] | None:
    value = presentation.get(key)
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        return None
    return frozenset(value)


def _axis_composition(skill: dict[str, Any]) -> tuple[frozenset[str], frozenset[str]] | None:
    presentation = skill.get("presentation") or {}
    required = _indicator_set(presentation, "required_indicator_ids")
    included = _indicator_set(presentation, "included_indicator_ids")
    if not required or not included or not included <= required:
        return None
    if skill.get("outcome") == "full_score" and included != required:
        return None
    return required, included


def _has_consistency_conflict(skill: dict[str, Any]) -> bool:
    presentation = skill.get("presentation") or {}
    return (presentation.get("consistency") or {}).get("status") == "conflict"


def _complete_comparison_evidence(value: dict[str, Any]) -> bool:
    if not isinstance(value, dict):
        return False
    semantic = value.get("semantic_composition") or {}
    conditions = value.get("assessment_conditions") or {}
    return (
        value.get("contract_version") == "m8-comparison-evidence/1.0.0"
        and isinstance(semantic, dict)
        and isinstance(conditions, dict)
        and bool(semantic.get("full_target_set_checksum"))
        and type(conditions.get("time_budget_seconds")) is int
        and conditions["time_budget_seconds"] > 0
        and type(conditions.get("calendar_window_seconds")) is int
        and conditions["calendar_window_seconds"] > 0
        and bool(conditions.get("return_policy_checksum"))
    )


def _global_evidence(current: dict[str, Any], previous: dict[str, Any]) -> tuple[str | None, str | None]:
    role, old_role = _substantive_ref(current.get("role_ref")), _substantive_ref(previous.get("role_ref"))
    if role is None or old_role is None:
        return "not_confirmed", "role_snapshot_missing"
    if role != old_role:
        if role is not None and old_role is not None:
            return "not_allowed", "different_role"
    current_provenance = current.get("provenance") or {}
    previous_provenance = previous.get("provenance") or {}
    evidence = current_provenance.get("comparison_evidence") or {}
    previous_evidence = previous_provenance.get("comparison_evidence") or {}
    if not _complete_comparison_evidence(evidence) or not _complete_comparison_evidence(previous_evidence):
        return "not_confirmed", "assessment_conditions_not_confirmed"
    # The global target set may differ while a particular Skill remains comparable.
    if not _same(evidence.get("assessment_conditions"), previous_evidence.get("assessment_conditions")):
        return "not_confirmed", "assessment_conditions_not_confirmed"
    for key, reason in (
        ("sources", "m2_sources_not_confirmed"),
        ("algorithm", "m6_rules_not_confirmed"),
    ):
        left, right = current_provenance.get(key), previous_provenance.get(key)
        required = ("M2", "M6") if key == "sources" else ("version", "rules_hash")
        if not isinstance(left, dict) or not isinstance(right, dict) or any(not left.get(field) or not right.get(field) for field in required) or left != right:
            return "not_confirmed", reason
    profile, old_profile = _substantive_ref(current.get("profile_ref")), _substantive_ref(previous.get("profile_ref"))
    if profile is None or old_profile is None or profile != old_profile:
        return "not_confirmed", "assessment_context_not_confirmed"
    return None, None


def compare_reports(current_report: dict[str, Any], previous_report: dict[str, Any]) -> dict[str, Any]:
    """Compare saved reports already selected by the Assessment access policy."""
    current_id = current_report.get("assessment_id")
    previous_id = previous_report.get("assessment_id")
    if not current_id or not previous_id:
        raise ValueError("COMPARISON_REQUIRES_ASSESSMENTS")
    if str(current_id) == str(previous_id):
        raise ValueError("COMPARISON_REQUIRES_DISTINCT_ASSESSMENTS")
    owner = current_report.get("owner_user_id")
    if owner is None or owner != previous_report.get("owner_user_id"):
        raise ValueError("COMPARISON_REQUIRES_SAME_OWNER")
    current = current_report["c67"]
    previous = previous_report["c67"]
    from Api.m8_report_access import public_projection

    public_current = public_projection(current_report)["c67"]
    public_previous = public_projection(previous_report)["c67"]
    public_current_by_id = {str(item.get("skill_id")): item for item in public_current["skills"]}
    public_previous_by_id = {str(item.get("skill_id")): item for item in public_previous["skills"]}
    global_status, global_reason = _global_evidence(current, previous)
    previous_by_id = {str(item.get("skill_id")): item for item in previous.get("skills", [])}
    rows = []
    for current_skill in current.get("skills", []):
        skill_id = str(current_skill.get("skill_id"))
        previous_skill = previous_by_id.get(skill_id)
        status, reason = global_status, global_reason
        current_score = _score(current_skill)
        previous_score = _score(previous_skill or {})
        if previous_skill is None:
            status, reason = "not_allowed", "skill_absent_in_previous_cycle"
        elif status is None and (not current_skill.get("skill_description") or not previous_skill.get("skill_description")
                                 or not _same(_skill_definition(current_skill), _skill_definition(previous_skill))):
            status, reason = "not_confirmed", "skill_definition_not_confirmed"
        elif status is None and (current_skill.get("outcome") not in {"full_score", "partial_score"}
                                 or previous_skill.get("outcome") not in {"full_score", "partial_score"}):
            status, reason = "not_allowed", "full_score_required"
        elif status is None and current_skill.get("outcome") != previous_skill.get("outcome"):
            status, reason = "not_allowed", "score_completeness_changed"
        elif status is None and (current_score is None or previous_score is None):
            status, reason = "not_allowed", "numeric_score_missing"
        elif status is None and any(_has_consistency_conflict(skill) for skill in (
            public_current_by_id[skill_id], public_previous_by_id[skill_id],
        )):
            status, reason = "not_confirmed", "score_completeness_conflict"
        elif status is None and any(skill.get("completeness") is None for skill in (current_skill, previous_skill)):
            status, reason = "not_confirmed", "score_completeness_not_confirmed"
        elif status is None:
            composition = _axis_composition(current_skill)
            old_composition = _axis_composition(previous_skill)
            if composition is None or old_composition is None:
                status, reason = "not_confirmed", "skill_composition_not_confirmed"
            elif composition != old_composition:
                status, reason = "not_confirmed", "skill_composition_changed"
        if status is None:
            status, reason = "allowed", None
        delta = current_score - previous_score if status == "allowed" else None
        rows.append({
            "skill_id": skill_id,
            "skill_name": current_skill.get("skill_name") or skill_id,
            "competency_id": current_skill.get("competency_id"),
            "previous": None if previous_score is None else float(previous_score),
            "current": None if current_score is None else float(current_score),
            "difference": None if delta is None else float(delta),
            "comparability": {"status": status, "reason": reason},
        })
    current_ids = {str(item.get("skill_id")) for item in current.get("skills", [])}
    for old_skill in previous.get("skills", []):
        skill_id = str(old_skill.get("skill_id"))
        if skill_id in current_ids:
            continue
        old_score = _score(old_skill)
        rows.append({
            "skill_id": skill_id,
            "skill_name": old_skill.get("skill_name") or skill_id,
            "competency_id": old_skill.get("competency_id"),
            "previous": None if old_score is None else float(old_score),
            "current": None,
            "difference": None,
            "comparability": {"status": "not_allowed", "reason": "skill_absent_in_current_cycle"},
        })
    for row in rows:
        skill_id = row["skill_id"]
        row["current_result"] = _public_skill_result(current_report, public_current, skill_id, public_current_by_id.get(skill_id))
        row["previous_result"] = _public_skill_result(previous_report, public_previous, skill_id, public_previous_by_id.get(skill_id))
        source = row["current_result"] if row["current_result"]["present"] else row["previous_result"]
        row["competency_name"] = source.get("competency_name")
    statuses = {row["comparability"]["status"] for row in rows}
    mode = "numeric" if statuses == {"allowed"} else "mixed" if "allowed" in statuses else "separate"
    return {
        "contract_version": CONTRACT_VERSION,
        "mode": mode,
        "current": _report_ref(current_report, public_current),
        "previous": _report_ref(previous_report, public_previous),
        "skills": rows,
    }


def _public_skill_result(report: dict, public: dict, skill_id: str, skill: dict | None) -> dict:
    """Allowlisted material from this side only; unknown completeness stays null."""
    presentation = (skill or {}).get("presentation") or {}
    return {
        "present": skill is not None,
        "outcome": (skill or {}).get("outcome"),
        "completeness": (skill or {}).get("completeness"),
        "score": (skill or {}).get("score"),
        "label": presentation.get("label") if skill else "Навык отсутствует в этой оценке",
        "competency_name": (skill or {}).get("competency_name"),
        "description": (skill or {}).get("skill_description"),
        "reasons": presentation.get("reasons", []),
        "consistency": presentation.get("consistency"),
        "limitations": list(dict.fromkeys([*(skill or {}).get("limitations", []),
            *[item["message"] for item in (public.get("partial_result") or {}).get("limitation_reasons", [])
              if item.get("message")]])),
        "claims": [item for item in (public.get("descriptive") or {}).get("claims", [])
                   if skill_id in [str(value) for value in item.get("skill_ids", [])]],
        "skill_ref": {"report_id": str(report["id"]), "assessment_id": str(report["assessment_id"]), "skill_id": skill_id},
    }


def _report_ref(report: dict[str, Any], public: dict) -> dict[str, Any]:
    c67 = report["c67"]
    role = c67.get("role_ref") or {}
    return {
        "assessment_id": str(report["assessment_id"]),
        "report_id": str(report["id"]),
        "report_revision_no": report["revision_no"],
        "results_revision_id": str(report["results_revision_id"]),
        "created_at": report.get("created_at"),
        "program_name": report.get("program_name") or (c67.get("display") or {}).get("program_name"),
        "role_ref": {key: role[key] for key in ("code", "name", "title", "role_name", "version") if key in role},
        "started_at": (c67.get("time") or {}).get("started_at"),
        "closed_at": (c67.get("collection") or {}).get("closed_at"),
        "limitations": public.get("limitations", []),
        "partial_result": public.get("partial_result"),
    }


def render_comparison_pdf(comparison: dict[str, Any]) -> bytes:
    """Render the exact selected pair with the existing server PDF pipeline."""
    from Api.typst_pdf_renderer import render_typst_report

    comparable = [row for row in comparison["skills"] if row["comparability"]["status"] == "allowed"]
    payload = {
        "title": "Сравнение оценок 4К",
        "mode": comparison["mode"],
        "current": comparison["current"],
        "previous": comparison["previous"],
        "comparable": comparable,
        "radars": [{"name": "Сопоставимые навыки", "axes": [
            {"name": row["skill_name"],
             "current": row["current"] if row["comparability"]["status"] == "allowed" else None,
             "previous": row["previous"] if row["comparability"]["status"] == "allowed" else None,
             "partial": (row.get("current_result") or {}).get("outcome") == "partial_score",
             "previous_partial": (row.get("previous_result") or {}).get("outcome") == "partial_score"}
            for row in comparison["skills"]]}] if comparable else [],
        "separate": [{**row, "reason_text": REASON_LABELS.get(
            row["comparability"]["reason"], "Сопоставимость не подтверждена."
        )} for row in comparison["skills"] if row["comparability"]["status"] != "allowed"],
    }
    def formatted(value, *, signed=False):
        return "—" if value is None else format(value, "+.2f" if signed and value > 0 else ".2f").replace(".", ",")

    # Also accepts an older comparison projection without inventing full outcomes.
    payload["rows"] = [{**row, "previous_text": formatted(row["previous"]),
        "current_text": formatted(row["current"]), "difference_text": formatted(row["difference"], signed=True),
        "reason_text": REASON_LABELS.get(row["comparability"].get("reason"), "Сопоставимость не подтверждена.")}
        for row in comparison["skills"]]
    return render_typst_report(payload, "m8_report_comparison_v3.typ")
