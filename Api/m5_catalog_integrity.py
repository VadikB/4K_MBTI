"""Immutable M5 catalog publication and exact QA-evidence admission."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from Api.m5_case_runtime import checksum


POLICY_PATH = (
    Path(__file__).resolve().parents[1]
    / "assessment_definitions/catalog_contracts/competencies_4k/1.0/catalog-integrity-policy.json"
)


def load_policy() -> dict[str, Any]:
    value = json.loads(POLICY_PATH.read_bytes())
    expected = (1, "m5_catalog_integrity", "1.0.0", "sha256-canonical-json-v1")
    if tuple(value.get(key) for key in (
        "schema_version", "id", "version", "evidence_checksum_algorithm"
    )) != expected:
        raise ValueError("M5_CATALOG_POLICY_INVALID")
    if set(value.get("required_evidence_scopes") or []) != {
        "case_format", "case_dialogue", "assessment_situation"
    }:
        raise ValueError("M5_CATALOG_POLICY_INVALID")
    value["checksum"] = hashlib.sha256(POLICY_PATH.read_bytes()).hexdigest()
    return value


def _reason(code: str, scope: str | None = None) -> str:
    return code if scope is None else f"{code}:{scope}"


def _validate_evidence(
    *, row: dict[str, Any], case: dict[str, Any], usage_scope: str, policy: dict[str, Any]
) -> list[str]:
    scope = str(row["scope"])
    payload = dict(row.get("evidence_json") or {})
    reasons: list[str] = []
    if checksum(payload) != row.get("evidence_checksum"):
        reasons.append(_reason("QA_EVIDENCE_CHECKSUM_MISMATCH", scope))
    if payload.get("eligibility") != policy["evidence_eligibility"]:
        reasons.append(_reason("QA_EVIDENCE_ELIGIBILITY_MISMATCH", scope))
    if payload.get("scope") != scope or payload.get("result") != row.get("result"):
        reasons.append(_reason("QA_EVIDENCE_PAYLOAD_MISMATCH", scope))
    case_ref = payload.get("case_ref") if isinstance(payload.get("case_ref"), dict) else {}
    expected_ref = {
        "id": str(case["case_id"]),
        "version": str(case["case_version"]),
        "checksum": str(case["content_checksum"]),
    }
    if any(case_ref.get(key) != value for key, value in expected_ref.items()):
        reasons.append(_reason("QA_EVIDENCE_CASE_REF_MISMATCH", scope))
    if payload.get("base_role") != case["base_role"]:
        reasons.append(_reason("QA_EVIDENCE_BASE_ROLE_MISMATCH", scope))
    scopes = payload.get("usage_scopes")
    if not isinstance(scopes, list) or usage_scope not in scopes:
        reasons.append(_reason("QA_EVIDENCE_USAGE_SCOPE_MISMATCH", scope))
    origin = payload.get("origin") if isinstance(payload.get("origin"), dict) else {}
    if origin.get("type") not in policy["allowed_origins"][usage_scope]:
        reasons.append(_reason("QA_EVIDENCE_ORIGIN_NOT_ALLOWED", scope))
    if row.get("result") != "PASS":
        reasons.append(_reason(f"QA_EVIDENCE_{str(row.get('result')).upper()}", scope))
    return reasons


def case_admission(
    connection,
    *,
    case_version_id: int,
    usage_scope: str,
    catalog_db_id: int | None = None,
) -> dict[str, Any]:
    """Return one shared, failure-preserving admission result for planner and AS."""
    if usage_scope not in {"assessment", "qa"}:
        raise ValueError("M7_USAGE_SCOPE_INVALID")
    policy = load_policy()
    case = connection.execute(
        "SELECT id,package_id,case_id,case_version,status,base_role,content_json,content_checksum "
        "FROM m5_case_versions WHERE id=%s",
        (case_version_id,),
    ).fetchone()
    if case is None:
        raise ValueError("M5_CASE_VERSION_NOT_IMPORTED")
    case = dict(case)
    reasons: list[str] = []
    release = None
    if catalog_db_id is not None:
        membership = connection.execute(
            """SELECT c.manifest_json,c.manifest_checksum,c.usage_scope
               FROM m5_catalog_case_versions m JOIN m5_catalogs c ON c.id=m.catalog_db_id
               WHERE m.catalog_db_id=%s AND m.case_version_id=%s""",
            (catalog_db_id, case_version_id),
        ).fetchone()
        if membership is None:
            reasons.append("CASE_OUTSIDE_FROZEN_CATALOG")
        else:
            manifest = membership["manifest_json"]
            release = manifest.get("publisher_release")
            if release is not None and (
                membership["usage_scope"] != "assessment" or usage_scope != "assessment"
                or manifest.get("battery_pilot") is not True
                or checksum(manifest) != membership["manifest_checksum"]
                or case_version_id not in manifest["case_version_ids"]
                or release["case_checksums"].get(case["case_id"]) != case["content_checksum"]
                or checksum(case["content_json"]) != case["content_checksum"]
            ):
                raise ValueError("M5_PUBLISHER_RELEASE_CASE_MISMATCH")
    if case["status"] not in policy["allowed_case_statuses"]:
        reasons.append(f"CASE_STATUS_NOT_ADMITTED:{case['status']}")
    if (case.get("content_json") or {}).get("unresolved_decisions"):
        reasons.append("CASE_UNRESOLVED_DECISIONS")
    rows = connection.execute(
        """SELECT id,scope,result,evidence_json,evidence_checksum,created_at
           FROM m5_qa_evidence
           WHERE case_version_id=%s
           ORDER BY scope,id DESC""",
        (case_version_id,),
    ).fetchall()
    latest: dict[str, dict[str, Any]] = {}
    for raw in rows:
        latest.setdefault(str(raw["scope"]), dict(raw))
    accepted: list[dict[str, Any]] = []
    considered: list[dict[str, Any]] = []
    # Publisher releases do not depend on a human QA row. Any independent QA
    # evidence that exists still has to pass the usual validation.
    for scope in policy["required_evidence_scopes"]:
        row = latest.get(scope)
        if row is None:
            if release is None:
                reasons.append(_reason("QA_EVIDENCE_MISSING", scope))
            continue
        item_reasons = _validate_evidence(row=row, case=case, usage_scope=usage_scope, policy=policy)
        reasons.extend(item_reasons)
        considered.append({
            "id": int(row["id"]), "scope": scope, "result": row["result"],
            "reasons": item_reasons,
        })
        if not item_reasons:
            accepted.append({
                "id": int(row["id"]), "scope": scope, "result": row["result"],
                "artifact_ref": f"db:m5_qa_evidence:{row['id']}",
                "checksum": row["evidence_checksum"],
            })
    return {
        "admitted": not reasons,
        "code": "ADMITTED" if not reasons else "CASE_NOT_ADMITTED",
        "reasons": reasons,
        "case": case,
        "evidence": accepted,
        "evidence_considered": considered,
        **({"publisher_release": True} if release is not None else {}),
        "policy_ref": {"id": policy["id"], "version": policy["version"], "checksum": policy["checksum"]},
    }


def resolve_profile_base_role(connection, *, role_profile_version_id: int) -> dict[str, Any]:
    row = connection.execute(
        """SELECT selected.id,selected.checksum,selected.base_role_version_id,
                  profile.code,profile.scope
           FROM assessment_role_profile_versions selected
           JOIN assessment_role_profiles profile ON profile.id=selected.role_profile_id
           WHERE selected.id=%s AND selected.status='published'""",
        (role_profile_version_id,),
    ).fetchone()
    if row is None:
        raise ValueError("ROLE_NOT_ALLOWED")
    base_id = int(row["base_role_version_id"] or row["id"])
    base = connection.execute(
        """SELECT version.id,version.version,version.checksum,profile.code,profile.scope
           FROM assessment_role_profile_versions version
           JOIN assessment_role_profiles profile ON profile.id=version.role_profile_id
           WHERE version.id=%s AND version.status='published'""",
        (base_id,),
    ).fetchone()
    if base is None or base["scope"] != "base":
        raise ValueError("ROLE_BASE_ROLE_REQUIRED")
    return {"id": str(base["id"]), "version": str(base["version"]),
            "checksum": base["checksum"], "code": base["code"]}


def resolve_configuration_catalog(connection, *, configuration_id: int, usage_scope: str) -> dict[str, Any]:
    has_binding = connection.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() "
        "AND table_name='assessment_configurations' AND column_name='catalog_version_id'"
    ).fetchone()
    if has_binding is None:
        return {"db_id": None, "id": "legacy-unbound-test-catalog", "version": "0",
                "checksum": "legacy-unbound-test-catalog", "package_checksum": "legacy",
                "m2_checksum": "legacy", "organization_id": None, "usage_scope": usage_scope}
    row = connection.execute(
        """SELECT catalog.id,catalog.catalog_id,catalog.catalog_version,catalog.manifest_checksum,
                  catalog.manifest_json AS catalog_manifest,
                  catalog.package_db_id,package.package_checksum,package.manifest_json,
                  catalog.organization_id,catalog.usage_scope
           FROM assessment_configurations configuration
           LEFT JOIN m5_catalogs catalog ON catalog.id=configuration.catalog_version_id
           LEFT JOIN m5_packages package ON package.id=catalog.package_db_id
           WHERE configuration.id=%s AND configuration.status='published'""",
        (configuration_id,),
    ).fetchone()
    if row is None:
        raise ValueError("M5_CONFIGURATION_NOT_PUBLISHED")
    if row["id"] is None:
        raise ValueError("M5_CATALOG_REF_REQUIRED")
    if row["usage_scope"] != usage_scope and not (row["usage_scope"] == "qa" and usage_scope == "qa"):
        raise ValueError("M5_CATALOG_USAGE_SCOPE_MISMATCH")
    catalog_manifest = row["catalog_manifest"]
    if checksum(catalog_manifest) != row["manifest_checksum"]:
        raise ValueError("M5_CATALOG_CONTENT_MISMATCH")
    ref = {
        "db_id": int(row["id"]), "id": row["catalog_id"], "version": row["catalog_version"],
        "checksum": row["manifest_checksum"], "package_db_id": int(row["package_db_id"]),
        "package_checksum": row["package_checksum"], "m2_checksum": catalog_manifest["m2_checksum"],
        "organization_id": row["organization_id"], "usage_scope": row["usage_scope"],
    }
    if row["catalog_manifest"].get("diagnostic_only") is True:
        ref.update(diagnostic_only=True, package_version=row["manifest_json"]["version"],
                   runtime_rule_ref=row["catalog_manifest"]["runtime_rule_ref"])
    if row["manifest_json"].get("battery_pilot") is True:
        if (row["catalog_manifest"].get("battery_pilot") is not True
                or checksum(row["catalog_manifest"]) != row["manifest_checksum"]):
            raise ValueError("M5_BATTERY_PILOT_CATALOG_CHECKSUM_MISMATCH")
        ref.update(battery_pilot=True, package_version=row["manifest_json"]["version"],
                   runtime_rule_ref=row["catalog_manifest"]["runtime_rule_ref"])
        if "review_package" in row["catalog_manifest"]:
            ref["review_package"] = row["catalog_manifest"]["review_package"]
        if "case_sources" in row["catalog_manifest"]:
            ref["case_sources"] = row["catalog_manifest"]["case_sources"]
    if "scenario_ref" in row["catalog_manifest"] and (ref.get("diagnostic_only") or ref.get("battery_pilot")):
        if checksum(row["catalog_manifest"]) != row["manifest_checksum"]:
            raise ValueError("M5_BATTERY_SCENARIO_REF_INVALID")
        ref["scenario_ref"] = row["catalog_manifest"]["scenario_ref"]
    return ref


def publication_plan(
    connection, *, package_db_id: int, case_version_ids: list[int], usage_scope: str,
    organization_id: int | None = None, runtime_rule_version_id: int | None = None,
    release_case_checksums: dict[str, str] | None = None,
) -> dict[str, Any]:
    package = connection.execute("SELECT * FROM m5_packages WHERE id=%s", (package_db_id,)).fetchone()
    if package is None:
        raise ValueError("M5_PACKAGE_NOT_FOUND")
    selected = sorted(set(int(value) for value in case_version_ids))
    if package["package_id"] == "m5-specialist-passports":
        from Api.specialist_publication import publication_plan as passport_plan
        from Api import m5_one_reply_catalog
        if package["package_version"] in m5_one_reply_catalog.PACKAGE_VERSIONS and (
                len(selected) != len(case_version_ids) or organization_id is not None
                or runtime_rule_version_id is not None or release_case_checksums is not None):
            raise ValueError("SPECIALIST_PUBLICATION_SOURCE_MISMATCH")
        return passport_plan(connection, package, selected, usage_scope)
    diagnostic = package["manifest_json"].get("diagnostic_only") is True
    if diagnostic and (usage_scope != "qa" or organization_id is None or not selected):
        raise ValueError("M5_DIAGNOSTIC_CATALOG_REQUIRES_SCOPED_QA")
    battery_pilot = package["manifest_json"].get("battery_pilot") is True
    if battery_pilot and (usage_scope != "assessment" or runtime_rule_version_id is None
                          or len(selected) != len(package["package_json"]["cases"])):
        raise ValueError("M5_BATTERY_PILOT_CATALOG_CASE_SET_MISMATCH")
    cases = connection.execute(
        "SELECT id,case_id,case_version,status,content_json,content_checksum "
        "FROM m5_case_versions WHERE package_id=%s AND id=ANY(%s) ORDER BY id",
        (package_db_id, selected),
    ).fetchall() if selected else []
    if len(cases) != len(selected):
        raise ValueError("M5_CATALOG_CASE_OUTSIDE_PACKAGE")
    from Api.cycle_execution_manifest import STUDENT_BATTERY_BANK_VERSION
    from Api.m5_battery_contract import PILOT_CASE_SUFFIX

    if package["package_version"] == STUDENT_BATTERY_BANK_VERSION + PILOT_CASE_SUFFIX:
        if not battery_pilot:
            raise ValueError("M5_STUDENT_BATTERY_SOURCE_INVALID")
        case_versions = {row["case_id"]: row["case_version"] for row in cases}
        if case_versions != {f"CASE.STUD.{number:02d}": "v0.2" + PILOT_CASE_SUFFIX for number in range(1, 6)} or any(
            row["content_json"]["base_role"] != "student" for row in cases
        ):
            raise ValueError("M5_BATTERY_PILOT_CATALOG_CASE_SET_MISMATCH")
    from Api.m5_case_type_catalog import load_case_type_catalog

    case_types = load_case_type_catalog()
    if runtime_rule_version_id is None and any(row["content_json"].get("schema_version") == 4 for row in cases):
        raise ValueError("M5_PASSPORT_RUNTIME_BINDING_REQUIRED")
    for row in cases:
        content = row["content_json"]
        # Historical rows without the v2/v3 Case contract have no typed CaseTypeIDs.
        if content.get("schema_version") in (2, 3, 4) or "case_type_ids" in content:
            case_types.validate(content.get("case_type_ids"), case_id=row["case_id"], pointer="/case_type_ids")
    if runtime_rule_version_id is not None:
        covered = connection.execute(
            "SELECT case_version_id FROM m5_runtime_rule_case_bindings "
            "WHERE runtime_rule_version_id=%s AND case_version_id=ANY(%s)",
            (runtime_rule_version_id, selected),
        ).fetchall()
        if {int(item["case_version_id"]) for item in covered} != set(selected):
            raise ValueError("M5_RUNTIME_RULE_CASE_SET_MISMATCH")
    if diagnostic:
        from Api.m5_runtime_rules import resolve_preparation_binding

        if len(selected) != len(package["package_json"]["cases"]):
            raise ValueError("M5_DIAGNOSTIC_CATALOG_CASE_SET_MISMATCH")
        for case in cases:
            content = case["content_json"]
            if (case["status"] != "WORKING" or content.get("passport_version") != "1.2"
                    or checksum(content) != case["content_checksum"]):
                raise ValueError(f"M5_DIAGNOSTIC_CASE_INVALID:{case['case_id']}")
            rule = resolve_preparation_binding(connection, {**case, "runtime_rule_version_id": runtime_rule_version_id})
            if not rule or rule["version"] != package["manifest_json"]["runtime_rule_version"]:
                raise ValueError(f"M5_DIAGNOSTIC_RULE_VERSION_MISMATCH:{case['case_id']}")
        decisions = [{"case": case, "admitted": False, "reasons": ["DIAGNOSTIC_ONLY"]} for case in cases]
    elif release_case_checksums is not None:
        if not battery_pilot or organization_id is not None or usage_scope != "assessment":
            raise ValueError("M5_PUBLISHER_RELEASE_SCOPE_MISMATCH")
        policy = load_policy()
        if (release_case_checksums != {row["case_id"]: row["content_checksum"] for row in cases}
                or any(row["status"] not in policy["allowed_case_statuses"]
                       or row["content_json"].get("unresolved_decisions")
                       or checksum(row["content_json"]) != row["content_checksum"] for row in cases)):
            raise ValueError("M5_PUBLISHER_RELEASE_CASE_MISMATCH")
        decisions = [{"case": case, "admitted": True, "reasons": []} for case in cases]
    else:
        decisions = [case_admission(connection, case_version_id=value, usage_scope=usage_scope) for value in selected]
    return {
        "package_db_id": package_db_id, "package_id": package["package_id"],
        "package_version": package["package_version"], "package_checksum": package["package_checksum"],
        "m2_checksum": package["manifest_json"]["dependencies"]["m2"],
        "case_type_catalog_ref": case_types.ref.model_dump(),
        "organization_id": organization_id, "usage_scope": usage_scope,
        "runtime_rule_version_id": runtime_rule_version_id,
        "case_version_ids": selected, "decisions": [
            {"case_id": item["case"]["case_id"], "case_version": item["case"]["case_version"],
             "admitted": item["admitted"], "reasons": item["reasons"]} for item in decisions
        ],
        "publishable": diagnostic or all(item["admitted"] for item in decisions),
        **({"diagnostic_only": True} if diagnostic else {}),
        **({"battery_pilot": True} if battery_pilot else {}),
    }


def _require_installable_package(plan):
    from Api import m5_specialist_passport_catalog

    if plan["package_id"] == m5_specialist_passport_catalog.PACKAGE_ID:
        from Api.specialist_publication import require_installable

        require_installable(plan["package_version"])


def publish_catalog(
    connection, *, catalog_id: str, catalog_version: str, package_db_id: int,
    case_version_ids: list[int], usage_scope: str, published_by: int, decision_basis: str,
    idempotency_key: str, organization_id: int | None = None, dry_run: bool = False,
    runtime_rule_version_id: int | None = None, review_package: dict[str, Any] | None = None,
    scenario_ref: dict[str, Any] | None = None,
    publisher_release: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not str(decision_basis or "").strip():
        raise ValueError("M5_CATALOG_DECISION_BASIS_REQUIRED")
    if publisher_release is not None:
        require_release_publisher(connection, published_by)
    if not dry_run and case_version_ids:
        # Child-row edits and publication take the same locks before reading
        # the frozen content. The membership becomes visible before edits resume.
        connection.execute(
            "SELECT id FROM m5_case_versions WHERE id=ANY(%s) ORDER BY id FOR NO KEY UPDATE",
            (sorted({int(value) for value in case_version_ids}),),
        ).fetchall()
    plan = publication_plan(connection, package_db_id=package_db_id, case_version_ids=case_version_ids,
                            usage_scope=usage_scope, organization_id=organization_id,
                            runtime_rule_version_id=runtime_rule_version_id,
                            release_case_checksums=(publisher_release["case_checksums"]
                                                    if publisher_release is not None else None))
    from Api import m5_one_reply_catalog as written
    written_catalogs = {written.PACKAGE_VERSION: written.CATALOG_VERSION,
                        written.BACKGROUND_PACKAGE_VERSION: written.BACKGROUND_CATALOG_VERSION,
                        written.OPPORTUNITY_PACKAGE_VERSION: written.OPPORTUNITY_CATALOG_VERSION,
                        written.COMPLETENESS_PACKAGE_VERSION: written.COMPLETENESS_CATALOG_VERSION}
    if plan["package_id"] == written.PACKAGE_ID and plan["package_version"] in written_catalogs:
        if (catalog_id, catalog_version) != (written.CATALOG_ID, written_catalogs[plan["package_version"]]):
            raise ValueError("SPECIALIST_PUBLICATION_CATALOG_MISMATCH")
    elif catalog_id == written.CATALOG_ID and catalog_version in written_catalogs.values():
        raise ValueError("SPECIALIST_PUBLICATION_CATALOG_MISMATCH")
    if publisher_release is not None:
        if not scenario_ref or not review_package:
            raise ValueError("M5_PUBLISHER_RELEASE_SOURCES_REQUIRED")
        plan["publisher_release"] = publisher_release
    if plan.get("battery_pilot"):
        from Api.cycle_execution_manifest import (
            BATTERY_V04_SCENARIO_PACKAGE, BATTERY_V06_SCENARIO_PACKAGE,
            BATTERY_V07_REVIEW_PACKAGE, BATTERY_V07_SCENARIO_PACKAGE, M5_BATTERY_PILOT_REVIEW_PACKAGES,
            STUDENT_BATTERY_REVIEW_PACKAGE, STUDENT_BATTERY_SCENARIO_PACKAGE,
            battery_pilot_review_path, battery_scenario_path,
        )

        scenario = battery_scenario_path(plan["package_version"])
        student = scenario == STUDENT_BATTERY_SCENARIO_PACKAGE
        v07 = scenario == BATTERY_V07_SCENARIO_PACKAGE
        requires_v7_review = scenario in {BATTERY_V04_SCENARIO_PACKAGE, BATTERY_V06_SCENARIO_PACKAGE}
        path = battery_pilot_review_path(review_package) if review_package is not None else None
        if (student != (path == STUDENT_BATTERY_REVIEW_PACKAGE)
                or requires_v7_review != (path == M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"])
                or v07 != (path == BATTERY_V07_REVIEW_PACKAGE)):
            raise ValueError("M5_BATTERY_PILOT_REVIEW_PACKAGE_INVALID")
        if (student or v07 or scenario == BATTERY_V06_SCENARIO_PACKAGE) and scenario_ref is None:
            raise ValueError("M5_BATTERY_SCENARIO_REF_INVALID")
        if student:
            from Api.cycle_execution_manifest import ROOT
            from Api.m5_battery_contract import load_scenario
            from Api.m5_runtime_rules import resolve_preparation_binding

            members = connection.execute(
                "SELECT id,content_json,content_checksum FROM m5_case_versions WHERE id=ANY(%s) ORDER BY case_id",
                (plan["case_version_ids"],),
            ).fetchall()
            case_sources = {}
            for member in members:
                content = member["content_json"]
                load_scenario(content, ROOT / scenario, pilot=True)
                binding = resolve_preparation_binding(connection, {**member, "runtime_rule_version_id": runtime_rule_version_id})
                if binding["version"] != "1.11.1" or checksum(content) != member["content_checksum"]:
                    raise ValueError("M5_STUDENT_BATTERY_SOURCE_INVALID")
                case_sources[content["case_id"]] = {
                    "case_version": content["version"], "case_version_db_id": int(member["id"]),
                    "case_checksum": member["content_checksum"], "runtime_rule_ref": binding,
                }
            plan["case_sources"] = case_sources
        if review_package is not None:
            plan["review_package"] = review_package
    elif review_package is not None:
        raise ValueError("M5_BATTERY_PILOT_REVIEW_PACKAGE_INVALID")
    if scenario_ref is not None:
        from Api.cycle_execution_manifest import battery_scenario_path

        if not (plan.get("diagnostic_only") or plan.get("battery_pilot")):
            raise ValueError("M5_BATTERY_SCENARIO_REF_INVALID")
        battery_scenario_path(plan["package_version"], scenario_ref)
        plan["scenario_ref"] = scenario_ref
    request = {**plan, "catalog_id": catalog_id, "catalog_version": catalog_version,
               "published_by": published_by, "decision_basis": decision_basis.strip()}
    request_hash = checksum(request)
    if dry_run:
        _require_installable_package(plan)
        return {"dry_run": True, "request_hash": request_hash, **plan}
    if not plan["publishable"]:
        raise ValueError("M5_CATALOG_CASE_NOT_ADMITTED")
    existing = connection.execute(
        "SELECT * FROM m5_catalogs WHERE published_by=%s AND idempotency_key=%s FOR UPDATE",
        (published_by, idempotency_key),
    ).fetchone()
    if existing:
        if "case_type_catalog_ref" not in existing["manifest_json"]:
            # Catalogs published before the CaseType source was pinned used this request shape.
            request.pop("case_type_catalog_ref", None)
            request_hash = checksum(request)
        if existing["request_hash"] != request_hash:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        return {"dry_run": False, "idempotent": True, "catalog_db_id": int(existing["id"]),
                "manifest_checksum": existing["manifest_checksum"]}
    _require_installable_package(plan)
    manifest = {"schema_version": 1, "catalog_id": catalog_id, "catalog_version": catalog_version,
                "package_ref": {"id": plan["package_id"], "version": plan["package_version"],
                                "checksum": plan["package_checksum"]},
                "m2_checksum": plan["m2_checksum"],
                "organization_id": organization_id,
                "usage_scope": usage_scope, "case_version_ids": plan["case_version_ids"]}
    if "case_type_catalog_ref" in plan:
        manifest["case_type_catalog_ref"] = plan["case_type_catalog_ref"]
    if plan.get("diagnostic_only"):
        manifest["diagnostic_only"] = True
    if publisher_release is not None:
        manifest["publisher_release"] = {**publisher_release, "publisher_user_id": published_by}
    if scenario_ref is not None:
        manifest["scenario_ref"] = scenario_ref
    if plan.get("battery_pilot"):
        manifest["battery_pilot"] = True
        if review_package is not None:
            manifest["review_package"] = review_package
    if "case_sources" in plan:
        manifest["case_sources"] = plan["case_sources"]
    if runtime_rule_version_id is not None:
        runtime = connection.execute(
            "SELECT artifact_id,artifact_version,manifest_checksum,rules_checksum "
            "FROM m5_runtime_rule_versions WHERE id=%s", (runtime_rule_version_id,)
        ).fetchone()
        if runtime is None:
            raise ValueError("M5_RUNTIME_RULE_BINDING_UNAVAILABLE")
        manifest["runtime_rule_ref"] = dict(runtime)
    manifest_checksum = checksum(manifest)
    row = connection.execute(
        """INSERT INTO m5_catalogs
           (catalog_id,catalog_version,organization_id,usage_scope,package_db_id,manifest_json,
            manifest_checksum,status,published_by,decision_basis,idempotency_key,request_hash,published_at)
           VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,'published',%s,%s,%s,%s,NOW()) RETURNING id""",
        (catalog_id, catalog_version, organization_id, usage_scope, package_db_id,
         json.dumps(manifest, ensure_ascii=False), manifest_checksum, published_by,
         decision_basis.strip(), idempotency_key, request_hash),
    ).fetchone()
    for case_version_id in plan["case_version_ids"]:
        connection.execute(
            "INSERT INTO m5_catalog_case_versions (catalog_db_id,case_version_id,runtime_rule_version_id) VALUES (%s,%s,%s)",
            (row["id"], case_version_id, runtime_rule_version_id),
        )
    return {"dry_run": False, "idempotent": False, "catalog_db_id": int(row["id"]),
            "manifest_checksum": manifest_checksum}


def require_release_publisher(connection, user_id: int) -> None:
    from Api.platform_access import require_platform_permission

    row = connection.execute("SELECT id,email FROM users WHERE id=%s", (user_id,)).fetchone()
    require_platform_permission(connection, SimpleNamespace(**row) if row else None, "configuration.publish")


def catalog_readback(connection, catalog_db_id: int) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM m5_catalogs WHERE id=%s", (catalog_db_id,)).fetchone()
    if row is None:
        raise ValueError("M5_CATALOG_NOT_FOUND")
    manifest = dict(row["manifest_json"])
    if checksum(manifest) != row["manifest_checksum"]:
        raise ValueError("CHECKSUM_MISMATCH")
    case_ids = [int(item["case_version_id"]) for item in connection.execute(
        "SELECT case_version_id FROM m5_catalog_case_versions WHERE catalog_db_id=%s ORDER BY case_version_id",
        (catalog_db_id,),
    ).fetchall()]
    if case_ids != manifest["case_version_ids"]:
        raise ValueError("M5_CATALOG_CONTENT_MISMATCH")
    return {"id": int(row["id"]), "catalog_id": row["catalog_id"],
            "catalog_version": row["catalog_version"], "status": row["status"],
            "manifest": manifest, "manifest_checksum": row["manifest_checksum"]}
