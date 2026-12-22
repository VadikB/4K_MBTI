from __future__ import annotations

import json
from uuid import UUID, uuid4

from Api.assessment_configuration import definition_checksum
from Api.m5_case_runtime import checksum
from Api.m8_report_package import load_package as load_report_package
from Api.typst_pdf_renderer import render_typst_report

REPORT_TEMPLATE_VERSION = "m8-basic-report/1.5.0"
ALLOWED_AUDIENCES = {"assessee", "customer", "methodology_qa"}


def _integrity(value: dict, digest: str) -> None:
    if checksum(value) != digest and definition_checksum(value) != digest:
        raise ValueError("CHECKSUM_MISMATCH")


def _comparison(skill: dict, target: dict | None) -> dict:
    if target is None:
        return {"status": "NO_TARGET_REQUIREMENT"}
    if target.get("target_level") is None:
        return {"status": "NO_TARGET_REQUIREMENT"}
    if skill["outcome"] == "no_result":
        return {"status": "NO_SKILL_RESULT", "target_level": target["target_level"]}
    return {"status": "NOT_COMPARABLE", "target_level": target["target_level"],
            "reason": "NORMATIVE_SKILL_LEVEL_NOT_AVAILABLE"}


def _partial_result_projection(c46: dict, c56: dict, processing: dict, template: dict) -> dict:
    situations = list(c56["cycle_context"].get("assessment_situations") or [])
    route = list((c46["payload_json"].get("plan") or {}).get("untraversed_route") or [])
    positions = list((c46["payload_json"].get("route") or {}).get("positions") or [])
    planned = len(route)
    presented = [x for x in situations if x.get("handoff_id") or x.get("status") not in {"prepared", "admitted"}]
    completed = [x for x in situations if x.get("handoff_id")]
    interrupted = [x for x in presented if x.get("status") in {"terminated", "closed"} and not x.get("handoff_id")]
    presented_count = (sum(value.get("state") not in {"not_presented", None} for value in positions)
                       if positions else len(presented))
    not_presented = max(0, planned - presented_count)
    full_cut = c56["coverage"]["full_m2"]["indicator_assessments"]
    plan_cut = c56["coverage"]["cycle_plan"]["indicator_assessments"]
    codes = []
    if c56["coverage"]["cycle_plan"]["indicator_assessments"]["denominator"] < full_cut["denominator"]:
        codes.append("plan_scope")
    close_reason = str(c46["payload_json"].get("collection", {}).get("reason") or "")
    completed_positions = {int(value["position_no"]) for value in positions
                           if value.get("state") == "completed" and value.get("position_no") is not None}
    plan_complete = (planned > 0 and len(completed_positions) >= planned
                     if positions else planned > 0 and len(completed) >= planned and not interrupted)
    if not plan_complete:
        codes.append("collection_incomplete")
    if plan_cut["numerator"] < plan_cut["denominator"]:
        codes.append("observation_missing")
    if processing["status"] == "failed":
        codes.append("technical_failure")
    messages = template["partial_result"]
    reason_messages = messages["reasons"]
    result = {
        "contract_version": "m8-partial-result/1.1.0",
        "is_incomplete": not plan_complete, "plan_completed": plan_complete,
        "plan_scope_limited": "plan_scope" in codes,
        "observation_limited": "observation_missing" in codes,
        "context_limited": "context_limited" in codes,
        "source_limited": bool(c56.get("limitations")),
        "technical_failure": "technical_failure" in codes,
        "close_reason": close_reason,
        "progress": {"completed": len(completed_positions) if positions else len(completed), "planned": planned,
                     "presented": presented_count, "interrupted": len(interrupted),
                     "not_presented": not_presented,
                     "formula": "completed AS with final handoff / immutable accepted plan route"},
        "plan_revision_id": (c46["payload_json"].get("plan") or {}).get("revision_id"),
        "limitation_reasons": [{"code": code, "message": reason_messages.get(code, messages.get("unknown_reason") or messages["not_inferred"])} for code in dict.fromkeys(codes)],
        "messages": {"title": (messages.get("completed_title") or "Оценка завершена") if plan_complete else messages["incomplete_title"],
                     "confirmed": messages["confirmed"], "not_inferred": messages["not_inferred"]},
    }
    return result


def _skill_presentation(skill: dict, c56: dict, c46: dict, processing: dict, template: dict) -> dict:
    """Explain an M6 outcome using saved composition and plan facts, without scoring."""
    copy = template["skill_result"]
    components = skill.get("components") or []
    required = {str(value) for component in components for value in component.get("required_indicator_ids") or []}
    included = {str(value) for component in components for value in component.get("included_indicator_ids") or []}
    missing = required - included
    planned = {str(value["indicator_id"]) for value in c56.get("planned_target_set") or []}
    outcome = skill.get("outcome")
    codes = []
    if required and required - planned:
        codes.append("plan_scope")
    if outcome == "partial_score":
        codes.append("partial_composition")
    elif outcome == "result_without_score":
        codes.append("numeric_not_admissible")
    elif outcome == "no_result":
        codes.append("no_justified_result")
    affected = {str(value) for value in processing.get("affected_indicator_ids") or []}
    if required & affected:
        codes.append("technical_failure")
    source_reasons = (c56.get("coverage") or {}).get("full_m2", {}).get("admissible_contributions", {}).get("missing_reasons") or {}
    source_codes = sorted({str(source_reasons[value]) for value in missing if value in source_reasons})
    plan = c46["payload_json"].get("plan") or {}
    coverage = plan.get("route_coverage") or {}
    route_gaps = [gap for gap in coverage.get("target_gaps", []) if gap["indicator_id"] in required - planned]
    unrouted = {gap["indicator_id"] for gap in route_gaps}
    route_reasons = []
    if route_gaps:
        missing_ids = ", ".join(sorted(unrouted))
        route_reasons.append({"code": "program_route_gap", "message":
                              f"Для индикаторов {missing_ids} при подготовке оценки не удалось подобрать ситуации."})
    rendered_source_codes = {str(source_reasons[value]) for value in missing - unrouted if value in source_reasons}
    # M6's admission code describes the same missing usable final assessment
    # as the older coverage code. Keep the original code in the projection.
    source_copy = {**copy["source_reasons"],
                   "NO_INTERPRETABLE_IA": copy["source_reasons"]["NO_JUSTIFIED_FINAL_IA"]}
    if "NO_INTERPRETABLE_IA" in rendered_source_codes:
        rendered_source_codes.discard("NO_JUSTIFIED_FINAL_IA")
    route = list(plan.get("untraversed_route") or [])
    positions = {int(value["position_no"]): value for value in (c46["payload_json"].get("route") or {}).get("positions") or []
                 if value.get("position_no") is not None}
    remaining_targets = set()
    targets_known = bool(route and required)
    for index, item in enumerate(route, 1):
        position = positions.get(index)
        if position and position.get("state") == "completed":
            continue
        target_ids = (position.get("expected_targets") if position else None) or item.get("purpose_target_ids")
        if not isinstance(target_ids, list):
            targets_known = False
            continue
        remaining_targets.update(str(value) for value in target_ids)
    return {
        "outcome": outcome,
        "label": copy["outcomes"].get(outcome, copy["unknown_outcome"]),
        "reasons": ([{"code": code, "message": copy["reasons"].get(code, copy["unknown_reason"])} for code in codes]
                    + route_reasons + [{"code": code, "message": source_copy.get(code, copy["unknown_reason"])}
                       for code in sorted(rendered_source_codes)]),
        "source_reason_codes": source_codes,
        "required_indicator_ids": sorted(required),
        "included_indicator_ids": sorted(included),
        "missing_indicator_ids": sorted(missing),
        "planned_indicator_ids": sorted(required & planned),
        "remaining_plan_relevant": bool(required & remaining_targets) if targets_known else None,
        **({"program_route_gaps": route_gaps} if route_gaps else {}),
    }


def _coverage_context(c46: dict, c56: dict) -> dict:
    """Describe coverage scopes without turning them into an assessment score."""
    full_ids = {str(item["indicator_id"]) for item in c56.get("full_target_set") or []}
    planned_ids = {str(item["indicator_id"]) for item in c56.get("planned_target_set") or []}
    plan = c46.get("payload_json", {}).get("plan") or {}
    catalog_ids = {
        str(indicator_id)
        for route_item in plan.get("untraversed_route") or []
        for indicator_id in route_item.get("purpose_target_ids") or []
    } & full_ids
    full_coverage = c56.get("coverage", {}).get("full_m2", {})

    def cut(ids: set[str], denominator: int) -> dict:
        return {
            "numerator": len(ids),
            "denominator": denominator,
            "ratio": (len(ids) / denominator) if denominator else None,
        }

    result = {
        "contract_version": "m8-coverage-context/1.0.0",
        "not_a_score": True,
        "catalog_possibility": {
            **cut(catalog_ids, len(full_ids)),
            "meaning": "IndicatorID addressable by the immutable accepted Cycle route",
        },
        "cycle_plan": {
            **cut(planned_ids, len(full_ids)),
            "meaning": "IndicatorID selected for this Cycle; it does not guarantee an opportunity or Evidence",
        },
        "actual_trajectory": {
            "opportunities": full_coverage.get("opportunities"),
            "indicator_assessments": full_coverage.get("indicator_assessments"),
            "admissible_contributions": full_coverage.get("admissible_contributions"),
            "meaning": "Observed opportunities, final IA and admitted contributions are separate facts",
        },
        "result_sufficiency": {
            "skill_outcomes": [
                {"skill_id": item.get("skill_id"), "outcome": item.get("outcome")}
                for item in c56.get("skill_outcomes") or []
            ],
            "meaning": "Result sufficiency is determined by M6/M8 rules, not by catalog or plan coverage",
        },
    }
    if route_coverage := plan.get("route_coverage"):
        program_ids = set(route_coverage["program_target_ids"])
        battery_ids = {indicator for case in route_coverage["battery_cases"] for indicator in case["target_ids"]}
        result["catalog_possibility"] = {
            **cut(battery_ids & full_ids, len(full_ids)),
            "meaning": "IndicatorID addressable by the assigned battery before case selection",
        }
        result["program_plan"] = {
            **cut(planned_ids & program_ids, len(program_ids)),
            "minimum_target_count": route_coverage["minimum_target_count"],
            "minimum_target_count_met": route_coverage["minimum_target_count_met"],
            "required_target_count": route_coverage["required_target_count"],
            "available_required_target_count": route_coverage["available_required_target_count"],
            "required_target_ids_met": route_coverage["required_target_ids_met"],
            "program_target_ids": sorted(program_ids),
            "planned_target_ids": sorted(planned_ids),
            "missing_required_target_ids": route_coverage["missing_required_target_ids"],
            "target_gaps": route_coverage["target_gaps"],
            "excluded_cases": [{key: row[key] for key in
                                ("case_id", "case_version", "reason_code", "affected_target_ids")}
                               for row in route_coverage["excluded_cases"]],
        }
    return result


def read_results_revision(connection, revision_id) -> dict:
    from Api.assessment.results import read

    return read(connection, revision_id)


def read_latest_results(connection, assessment_id: str) -> dict:
    from Api.assessment.results import latest

    return latest(connection, assessment_id)


def _admission_summary(decision: dict) -> dict:
    fields = ("schema_version", "cycle_id", "indicator_id", "considered_revision_ids",
              "interpretable_revision_ids", "included_revision_ids", "excluded_revision_ids",
              "interpretation_admissible", "numeric_admissible", "reason_code", "sufficiency",
              "source", "processing_status", "mechanism_ref")
    result = {k: decision[k] for k in fields if k in decision}
    # Provider trace contains full sent messages. C-67 receives findings, never raw prompts/material.
    result["individual"] = [{k: v for k, v in item.items() if k != "ai_trace"}
                            for item in decision.get("individual", [])]
    result["joint"] = {k: v for k, v in decision.get("joint", {}).items() if k != "ai_trace"}
    return result


def _report_content(results: dict, audience: str, target_profile: dict | None, *, connection=None, gateway=None,
                    descriptive_override: dict | None = None) -> dict:
    from Api.assessment import results as assessment_results

    if connection is None:
        # Pure projection fixtures carry their already saved C56.
        package = load_report_package()
        descriptive_path = None
    else:
        _, report_path, descriptive_path, source_set = assessment_results.report_packages(
            connection, results["assessment_id"], result=results)
        package = load_report_package(report_path, source_set / "manifest.json")
    payload = results["results"]
    if audience not in ALLOWED_AUDIENCES:
        raise ValueError("M8_AUDIENCE_INVALID")
    detail = "full" if audience == "methodology_qa" else ("summary_with_coverage" if audience == "customer" else "personal")
    skills = []
    targets = {x["skill_id"]: x for x in (target_profile or {}).get("requirements", [])}
    for source in payload["assessed_skill_profile"]:
        item = dict(source)
        item["comparison"] = _comparison(source, targets.get(source["skill_id"])) if target_profile else source["comparison"]
        if audience == "assessee":
            item.pop("components", None)
        skills.append(item)
    admission_summary = [_admission_summary(d) for d in payload.get("admissions", []) if d.get("schema_version") == 2]
    descriptive = descriptive_override or {
        "contract_version":"m8-descriptive-report/1.2.0", "status":"failed",
        "failure_reason":"DESCRIPTION_GENERATION_FAILED", "summary":[], "claims":[]}
    if descriptive_override is None and connection is not None:
        try:
            from Api.m8_descriptive_report import generate

            descriptive = generate(
                results, assessment_results.resolve_basis(connection, results), gateway=gateway,
                package_path=descriptive_path,
                wire_package=assessment_results.report_wire_package(results, descriptive_path),
            )
        except (ValueError, KeyError, OSError):
            pass
    report = {"schema_version": 1, "contract": "C-67", "message_version": "1.1", "owner": "PM-06", "consumer": "PM-07",
            "results_id": results["id"], "results_revision_id": results["revision_id"],
            "results_revision_no": results["revision_no"], "cycle_id": results["cycle_id"], "audience": audience,
            "disclosure": detail, "profile_ref": payload["profile_ref"], "role_ref": payload["role_ref"],
            "display": payload.get("display_snapshot"),
            "goal": payload["goal"], "time": payload["time"], "collection": payload["collection"],
            "sessions": payload["sessions"], "assessment_situations": payload["assessment_situations"],
            "skills": skills, "competencies": payload["competencies"], "coverage": payload["coverage"],
            "coverage_context": payload.get("coverage_context"),
            "confidence": payload["confidence"], "reliability": payload["reliability"],
            "limitations": payload["limitations"], "target_profile": target_profile or payload.get("target_profile"),
            "partial_result": payload.get("partial_result"),
            "provenance": {"composition_checksum": payload["composition_checksum"], "result_ref": payload.get("result_ref"),
                           **({"c46_ref":payload["c46_ref"], "c56_ref":payload["c56_ref"]} if "c46_ref" in payload else {}), "sources": payload["sources"], "algorithm": payload["algorithm"],
                           "comparison_evidence": payload.get("comparison_evidence")},
            "admission_summary": admission_summary, "processing": payload.get("processing", {
                "contract_version":"m10-processing-recovery/1.0.0","status":"completed",
                "stage":"substantive_admission","error_code":None,"affected_indicator_ids":[],
                "message":"Обработка завершена.","allowed_actions":[]}),
            "report_mechanism": {"id": package["manifest"]["id"], "version": package["manifest"]["version"],
                                 "checksum": package["template_hash"]},
            "descriptive": descriptive, "recommendations": [], "recommendation_notices": []}
    if payload.get("test_result"):
        report["test_result"] = payload["test_result"]
    return report


def create_report(connection, *, results_revision_id: str, audience: str, key: str,
                  target_profile: dict | None, created_by: int, gateway=None,
                  descriptive_override: dict | None = None) -> dict:
    results = read_results_revision(connection, results_revision_id)
    from Api.assessment.results import report_packages

    _, report_path, _, source_set = report_packages(connection, results["assessment_id"], result=results)
    package = load_report_package(report_path, source_set / "manifest.json")
    template_version = "m8-basic-report/" + package["manifest"]["version"]
    request = {"audience": audience, "target_profile": target_profile, "template_version": template_version}
    request_hash = checksum(request)
    prior = connection.execute("SELECT id,request_hash FROM m8_reports WHERE result_revision_id=%s AND request_key=%s",
                               (UUID(results_revision_id), key)).fetchone()
    if prior:
        if prior["request_hash"] != request_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return read_report(connection, prior["id"])
    revision_no = connection.execute("SELECT COALESCE(MAX(revision_no),0)+1 AS n FROM m8_reports WHERE result_revision_id=%s",
                                     (UUID(results_revision_id),)).fetchone()["n"]
    report_id = uuid4()
    c67 = _report_content(results, audience, target_profile, connection=connection, gateway=gateway,
                          descriptive_override=descriptive_override)
    c67["report_id"] = str(report_id); c67["report_revision_no"] = revision_no
    c67["template_version"] = template_version
    target_hash = checksum(target_profile) if target_profile else None
    connection.execute("""INSERT INTO m8_reports
        (id,result_revision_id,revision_no,audience,target_profile_json,target_profile_checksum,template_version,c67_json,c67_checksum,status,request_key,request_hash,created_by)
        VALUES(%s,%s,%s,%s,%s::jsonb,%s,%s,%s::jsonb,%s,'ready',%s,%s,%s)""",
        (report_id, UUID(results_revision_id), revision_no, audience, json.dumps(target_profile) if target_profile else None,
         target_hash, template_version, json.dumps(c67, ensure_ascii=False), checksum(c67), key, request_hash, created_by))
    return read_report(connection, report_id)


def _require_assessment_report_claim(connection, results, work_id, token):
    claimed = connection.execute("""SELECT attempt FROM assessment_work
        WHERE id=%s AND assessment_id=%s AND kind='report' AND payload->>'results_revision_id'=%s
          AND state='running' AND attempt_token=%s AND lease_until>clock_timestamp() FOR UPDATE""",
        (work_id, UUID(results["assessment_id"]), results["revision_id"], token)).fetchone()
    if claimed is None:
        raise ValueError("ASSESSMENT_REPORT_CLAIM_LOST")
    return claimed["attempt"]


def create_report_detached(*, results_revision_id: str, audience: str, key: str,
                           target_profile: dict | None, created_by: int, gateway=None,
                           claim_work_id, claim_work_token, expected_assessment_id,
                           connection_factory=None, receipts: list | None = None) -> dict:
    """Сформировать отчёт Assessment по квитанции работы, с повторной проверкой lease перед публикацией."""
    if connection_factory is None:
        from Api.database import get_connection as connection_factory
    from Api.assessment import results as assessment_results
    from Api.assessment.report import record_transport
    from Api.m8_descriptive_report import generate
    from Api.m8_input_policy import TERMINAL_ERRORS
    with connection_factory() as connection:
        results = assessment_results.read(connection, results_revision_id)
        if results["assessment_id"] != str(expected_assessment_id):
            raise ValueError("ASSESSMENT_REPORT_RESULT_MISMATCH")
        _, report_path, descriptive_path, source_set = assessment_results.report_packages(
            connection, expected_assessment_id, result=results)
        template_version = "m8-basic-report/" + load_report_package(report_path, source_set / "manifest.json")["manifest"]["version"]
        request = {"audience": audience, "target_profile": target_profile,
                   "template_version": template_version}
        request_hash = checksum(request)
        prior = connection.execute(
            "SELECT id,request_hash FROM m8_reports WHERE result_revision_id=%s AND request_key=%s",
            (UUID(results_revision_id), key),
        ).fetchone()
        if prior:
            if prior["request_hash"] != request_hash:
                raise ValueError("IDEMPOTENCY_CONFLICT")
            return read_report(connection, prior["id"])
        if audience == "assessee":
            existing = connection.execute("""SELECT p.id FROM m8_results r
                JOIN m8_result_revisions rr ON rr.results_id=r.id
                JOIN m8_reports p ON p.result_revision_id=rr.id
                WHERE r.id=%s
                  AND p.audience='assessee' AND p.status='ready' LIMIT 1""",
                (UUID(results["id"]),)).fetchone()
            if existing:
                raise ValueError("M8_REPORT_ALREADY_PUBLISHED")
        _require_assessment_report_claim(connection, results, claim_work_id, claim_work_token)
        wire_package = assessment_results.report_wire_package(results, descriptive_path)
        resolved = assessment_results.resolve_basis(connection, results)
        frozen_checksum = checksum({"revision_id": results["revision_id"], "results": results["results"]})
        connection.commit()
    if receipts is None:
        receipts = []
    descriptive = generate(results, resolved, gateway=gateway, package_path=descriptive_path,
                           wire_package=wire_package, receipts=receipts)
    if descriptive.get("failure_code") in TERMINAL_ERRORS:
        raise ValueError(descriptive["failure_code"])
    if audience == "assessee" and (descriptive.get("status") != "ready"
                                  or not (descriptive.get("summary") or descriptive.get("claims"))):
        raise ValueError("M8_REPORT_CONTENT_NOT_PUBLISHABLE")
    with connection_factory() as connection:
        if audience == "assessee":
            connection.execute('SELECT assessment_id FROM assessments WHERE assessment_id=%s FOR UPDATE',
                               (UUID(results['assessment_id']),)).fetchone()
        work_attempt = _require_assessment_report_claim(connection, results, claim_work_id, claim_work_token)
        current = assessment_results.read(connection, results_revision_id)
        if checksum({"revision_id": current["revision_id"], "results": current["results"]}) != frozen_checksum:
            raise ValueError("M8_RESULTS_REVISION_CHANGED")
        if audience == "assessee":
            existing = connection.execute("""SELECT p.id FROM m8_results r
                JOIN m8_result_revisions rr ON rr.results_id=r.id
                JOIN m8_reports p ON p.result_revision_id=rr.id
                WHERE r.id=%s
                  AND p.audience='assessee' AND p.status='ready' LIMIT 1""",
                (UUID(results["id"]),)).fetchone()
            if existing:
                raise ValueError("M8_REPORT_ALREADY_PUBLISHED")
        saved = create_report(
            connection, results_revision_id=results_revision_id, audience=audience, key=key,
            target_profile=target_profile, created_by=created_by,
            descriptive_override=descriptive,
        )
        record_transport(connection, work_id=claim_work_id, attempt_token=claim_work_token,
                         work_attempt=work_attempt, revision_id=results_revision_id, receipts=receipts)
        connection.commit()
        return saved


PROGRAM_PARTIAL_CONTRACT = 'm8-partial-result/1.2.0'

def is_limited_report(status: str | None, partial: dict | None) -> bool:
    partial = partial if isinstance(partial, dict) else {}
    if partial.get("contract_version") == PROGRAM_PARTIAL_CONTRACT:
        return status == "limited" or any(partial.get(key) is True for key in (
            "observation_limited", "context_limited", "source_limited", "technical_failure"))
    progress = partial.get("progress")
    progress = progress if isinstance(progress, dict) else {}
    completed, planned = progress.get("completed"), progress.get("planned")
    incomplete = (type(completed) is int and type(planned) is int and planned > 0
                  and (completed < planned or bool(progress.get("interrupted"))))
    return bool(status == "limited" or partial.get("plan_completed") is False
                or partial.get("limitation_reasons") or incomplete
                or any(partial.get(key) is True for key in (
                    "is_incomplete", "plan_scope_limited", "observation_limited",
                    "context_limited", "source_limited", "technical_failure")))


def list_owned_reports(connection, user_id: int) -> list[dict]:
    from Api.assessment.results import owned_history

    return [item for item in owned_history(connection, user_id) if item['report_id']]


def read_report(connection, report_id) -> dict:
    from Api.assessment.results import read_report as read_assessment_report

    return read_assessment_report(connection, report_id)


def _present_report(saved: dict) -> dict:
    """Pure projection: immutable historical C-67 remains untouched; no generation on GET."""
    from copy import deepcopy
    from Api.m8_report_access import present_public_copy
    c67 = deepcopy(saved)
    partial = c67.get("partial_result")
    if isinstance(partial, dict) and "plan_completed" not in partial:
        progress = partial.get("progress") or {}
        completed, planned = progress.get("completed"), progress.get("planned")
        if isinstance(completed, int) and isinstance(planned, int) and planned > 0:
            partial["plan_completed"] = completed >= planned and not progress.get("interrupted")
            partial["is_incomplete"] = not partial["plan_completed"]
            partial.setdefault("messages", {})["title"] = (
                "Оценка завершена" if partial["plan_completed"] else "Оценка завершена не полностью")
        partial["plan_scope_limited"] = any(x.get("code") == "plan_scope" for x in partial.get("limitation_reasons") or [])
        partial["observation_limited"] = any(x.get("code") == "observation_missing" for x in partial.get("limitation_reasons") or [])
        partial["context_limited"] = any(x.get("code") == "context_limited" for x in partial.get("limitation_reasons") or [])
        partial["technical_failure"] = any(x.get("code") == "technical_failure" for x in partial.get("limitation_reasons") or [])
    if c67.get("recommendations") or c67.get("recommendation_generation"):
        c67["recommendations"] = []
        c67["recommendation_notices"] = []
        c67.pop("recommendation_generation", None)
        c67["recommendation_presentation"] = {
            "policy_version":"m8-descriptive-report/1.1.0", "status":"historical_hidden",
            "message":load_report_package()["template"]["states"]["historical"]}
    if "descriptive" not in c67:
        c67["descriptive"] = {"contract_version":"m8-descriptive-report/1.1.0",
            "status":"historical", "failure_reason":None, "summary":[], "claims":[]}
    return present_public_copy(c67)


def _pdf_coverage(coverage: dict, context: dict | None = None) -> list[dict]:
    if not isinstance(coverage, dict):
        return []
    plan = (context or {}).get("assessment_plan")
    scoped = isinstance(plan, dict) and "complete_components" in plan
    groups = ({"cycle_plan": "Полнота по программе оценки"} if scoped else
              {"full_m2": "Навыки, предусмотренные методикой", "cycle_plan": "Задания этой оценки"})
    labels = {
        "opportunities": "Фактическая возможность наблюдения",
        "indicator_assessments": "Обоснованные оценки индикаторов",
        "admissible_contributions": ("Индикаторы, учтённые в расчёте баллов" if scoped else
                                     "Ответы, которые можно учесть в результате"),
        "components_with_score": "Компоненты с баллом",
        "complete_components": "Полностью оценённые компоненты",
        "skills_with_score": "Навыки с баллом",
        "complete_skills": "Полностью оценённые навыки",
    }
    sections = []
    if program := (context or {}).get("program_plan"):
        sections.append({"title": "Состав оценки по программе", "rows": [{
            "label": "Индикаторы в принятом маршруте от цели программы",
            "value": f"{program['numerator']}/{program['denominator']}",
        }]})
    for scope, title in groups.items():
        cuts = coverage.get(scope)
        if not isinstance(cuts, dict):
            continue
        rows = []
        for key, label in labels.items():
            cut = cuts.get(key)
            if not isinstance(cut, dict):
                continue
            numerator, denominator = cut.get("numerator"), cut.get("denominator")
            if type(numerator) is not int or type(denominator) is not int:
                continue
            value = f"{numerator}/{denominator}"
            if denominator == 0:
                value += " · доля не определена"
            rows.append({"label": label, "value": value})
        if rows:
            sections.append({"title": title, "rows": rows})
    return sections


def render_pdf(report: dict, *, audience: str = "assessee") -> bytes:
    from copy import deepcopy
    from Api.m8_report_access import apply_report_disclosure
    from Api.typst_pdf_renderer import TypstRenderError
    c67 = _present_report(report["c67"])
    # Explicitly supported saved C-67 readers. Never select a legacy PDF using the
    # mutable current template constant.
    if c67.get("template_version") not in {"m8-basic-report/1.4.1", "m8-basic-report/1.5.0"}:
        raise TypstRenderError("PDF_REPORT_VERSION_UNSUPPORTED")
    if (not isinstance(c67.get("skills"), list)
            or not isinstance(c67.get("limitations"), list)
            or not isinstance(c67.get("descriptive"), dict)
            or any(not isinstance(skill, dict) or skill.get("outcome") not in {
                "full_score", "partial_score", "result_without_score", "no_result"}
                or (skill.get("score") is not None and (
                    not isinstance(skill.get("score"), dict)
                    or type(skill["score"].get("value")) not in (int, float)))
                or not (skill.get("skill_name") or skill.get("skill_id"))
                for skill in c67["skills"])):
        raise TypstRenderError("PDF_REPORT_MODEL_UNSUPPORTED")
    apply_report_disclosure(c67, audience=audience)
    participant_labels = {
        "full_score": "Результат по полному составу навыка",
        "partial_score": "Результат по части навыка",
        "result_without_score": "Есть наблюдения без общего балла по навыку",
        "no_result": "Недостаточно оснований для результата",
    }
    skills = []
    for skill in c67["skills"]:
        value = (skill.get("score") or {}).get("value")
        score_text = "—" if value is None else str(value).removesuffix(".0")
        skills.append({
            "name": skill.get("skill_name") or skill["skill_id"],
            "description": skill.get("skill_description") or "",
            "outcome": (skill.get("presentation") or {}).get("label") or participant_labels.get(skill["outcome"], "Неизвестный формат результата"),
            "reasons": [item.get("message") or "Причина ограничения требует уточнения."
                        for item in (skill.get("presentation") or {}).get("reasons") or []],
            "score": score_text,
            "partial": skill["outcome"] == "partial_score",
            "value": value,
            "competency_id": skill.get("competency_id") or skill.get("competency_name") or "Группа навыков",
            "competency": skill.get("competency_name") or "Группа навыков",
        })
    radars = []
    for competency_id in dict.fromkeys(skill["competency_id"] for skill in skills):
        group = [skill for skill in skills if skill["competency_id"] == competency_id]
        radars.append({"name": group[0]["competency"], "competency_id": competency_id, "axes": [
            {"name": skill["name"], "current": skill["value"], "score": skill["score"], "partial": skill["partial"]}
            for skill in group]})
    payload = {
        "title": ("ТЕСТОВЫЙ РЕЗУЛЬТАТ — 4K" if c67.get("test_result")
                  else "4K — базовый индивидуальный отчёт"),
        "program_name": report.get("program_name") or (c67.get("display") or {}).get("program_name"),
        "closed_at": report.get("collection_closed_at") or (c67.get("collection") or {}).get("closed_at"),
        "participant_name": report.get("participant_name"),
        "correction": deepcopy(report.get("correction")),
        "skills": skills,
        "radars": radars,
        "coverage": _pdf_coverage(c67.get("coverage") or {}, c67.get("coverage_context")),
        "limitations": c67["limitations"],
        "partial_result": c67.get("partial_result"),
        "processing": c67.get("processing", {"status":"completed","message":"Обработка завершена."}),
        "descriptive": c67["descriptive"],
    }
    return render_typst_report(payload, "m8_participant_report_v3.typ")
