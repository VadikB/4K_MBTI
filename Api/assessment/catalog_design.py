"""Pure catalog projection used to verify versioned historical publications."""
from pathlib import Path
from Api.m5_catalog_integrity import case_admission

def _catalog(connection, *, role: str, rules: dict, planned_ids: set[str],
             catalog_db_id: int | None, usage_scope: str, battery_profile: dict | None = None,
             battery_scenario_package: Path | None = None,
             profile_fit: dict | None = None, specialist_policy: dict | None = None,
             evidence_scope: dict | None = None) -> list[dict]:
    if catalog_db_id is None:
        rows=connection.execute("""SELECT cv.id,cv.case_id,cv.case_version,cv.status,cv.base_role,cv.content_json,
            array_agg(t.indicator_id ORDER BY t.display_order) AS target_ids
            FROM m5_case_versions cv JOIN m5_case_targets t ON t.case_version_id=cv.id
            JOIN m5_packages package ON package.id=cv.package_id
            WHERE package.manifest_json->'diagnostic_only' IS DISTINCT FROM 'true'::jsonb
              AND package.manifest_json->'battery_pilot' IS DISTINCT FROM 'true'::jsonb
            GROUP BY cv.id ORDER BY cv.case_id,cv.case_version""").fetchall()
    else:
        rows=connection.execute("""SELECT cv.id,cv.case_id,cv.case_version,cv.status,cv.base_role,cv.content_json,
        array_agg(t.indicator_id ORDER BY t.display_order) AS target_ids
        FROM m5_catalog_case_versions member
        JOIN m5_case_versions cv ON cv.id=member.case_version_id
        JOIN m5_case_targets t ON t.case_version_id=cv.id
        WHERE member.catalog_db_id=%s
        GROUP BY cv.id ORDER BY cv.case_id,cv.case_version""",(catalog_db_id,)).fetchall()
    result=[]
    for row in rows:
        content=row["content_json"];reasons=[]
        fit = None
        if row["base_role"] != role:reasons.append("ROLE_NOT_ALLOWED")
        if battery_profile is not None:
            from Api.cycle_execution_manifest import ROOT
            from Api.m5_battery_contract import RULE_PACKAGE, load_scenario, validate_profile

            design = load_scenario(content, battery_scenario_package or ROOT / RULE_PACKAGE,
                                   pilot=usage_scope == "assessment")
            try:
                fit = validate_profile(battery_profile, design, (profile_fit or {}).get(row["case_id"]),
                                       specialist_policy=specialist_policy, evidence_scope=evidence_scope)
            except ValueError as exc:
                if "profile_fit" in design:
                    raise
                reasons.append(str(exc))
            if fit is not None and fit["status"] != "applicable":
                address = fit.get("stage")
                if not address or address == "18/profile_fit":
                    address = f"18/{fit['criterion']}"
                reasons.append(f"M5_BATTERY_PROFILE_{fit['status'].upper()}:{address}")
        if catalog_db_id is None:
            evidence={item["scope"]:item["result"] for item in connection.execute(
                "SELECT DISTINCT ON(scope) scope,result FROM m5_qa_evidence "
                "WHERE case_version_id=%s AND assessment_situation_id IS NULL ORDER BY scope,id DESC",
                (row["id"],)).fetchall()}
            if row["status"] != "FROZEN": reasons.append(f"CASE_STATUS_NOT_ADMITTED:{row['status']}")
            for scope in ("case_format","case_dialogue","assessment_situation"):
                if evidence.get(scope) != "PASS": reasons.append(f"QA_EVIDENCE_MISSING_OR_FAIL:{scope}")
        else:
            decision=case_admission(connection,case_version_id=int(row["id"]),usage_scope=usage_scope,
                                    catalog_db_id=catalog_db_id)
            reasons.extend(decision["reasons"])
        targets=sorted(set(row["target_ids"]) & planned_ids)
        if not targets:reasons.append("NO_PLAN_CONTRIBUTION")
        result.append({"case_id":row["case_id"],"case_version":row["case_version"],"base_role":row["base_role"],
            "planned_min_minutes":content["planned_min_minutes"],"planned_max_minutes":content["planned_max_minutes"],
            "target_ids":list(row["target_ids"]),"contribution_target_ids":targets,
            "eligible":not reasons,"reasons":reasons, **({"profile_fit": fit} if fit is not None else {})})
    return result


def _rank(candidates: list[dict], uncovered: set[str], target_meta: dict[str,dict]) -> list[dict]:
    def key(item):
        contribution=set(item["contribution_target_ids"]) & uncovered
        skills={target_meta[x]["skill_id"].split('.')[0] for x in contribution}
        return (-len(contribution),-len(skills),item["planned_max_minutes"],item["case_id"],item["case_version"])
    return sorted((x for x in candidates if x["eligible"] and set(x["contribution_target_ids"]) & uncovered),key=key)


def ranked_route(catalog: list[dict], targets: list[dict]) -> tuple[list[dict], set[str]]:
    metadata = {item["indicator_id"]: item for item in targets}
    route, uncovered = [], set(metadata)
    while ranked := _rank(catalog, uncovered, metadata):
        chosen = ranked[0]
        contribution = sorted(set(chosen["contribution_target_ids"]) & uncovered)
        route.append({**chosen, "purpose_target_ids": contribution,
                      "duration_source": "M5 CaseVersion planned range", "conditional": True, "reserve_for": []})
        uncovered.difference_update(contribution)
    return route, uncovered
