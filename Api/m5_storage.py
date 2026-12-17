"""Транзакционное хранение и чтение пакетов M5."""
from __future__ import annotations

import json
from pathlib import Path

from Api.m5_case_runtime import checksum
from Api.m5_package import validate_package_cases


class M5ImportConflict(ValueError):
    pass


def import_package(connection, *, package: dict, manifest: dict, execution_rules: dict | None = None) -> dict:
    if package.get("runtime_enabled") is not False or package.get("source_status") != "WORKING":
        raise ValueError("M5 candidate import expects WORKING/runtime_disabled package")
    cases = validate_package_cases(package)
    package_checksum = checksum({"package": package, "manifest": manifest})
    package_key = (manifest["id"], manifest["version"])
    rules = execution_rules or {}
    row = connection.execute("""
        INSERT INTO m5_packages (package_id, package_version, schema_version, status, source_checksum,
            package_checksum, manifest_json, package_json, runtime_rules_json)
        VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb)
        ON CONFLICT DO NOTHING RETURNING id
    """, (*package_key, package["schema_version"], package["status"],
          next(x["sha256"] for x in manifest["artifacts"] if x["name"].startswith("sources/")),
          package_checksum, json.dumps(manifest, ensure_ascii=False), json.dumps(package, ensure_ascii=False),
          json.dumps(rules, ensure_ascii=False))).fetchone()
    if row is None:
        existing = connection.execute(
            "SELECT id,package_checksum,runtime_rules_json FROM m5_packages "
            "WHERE package_id=%s AND package_version=%s FOR UPDATE",
            package_key,
        ).fetchone()
        if (existing is None or existing["package_checksum"] != package_checksum
                or checksum(existing["runtime_rules_json"]) != checksum(rules)):
            raise M5ImportConflict("M5_PACKAGE_VERSION_CONTENT_CONFLICT")
        return {"package_db_id": int(existing["id"]), "created": False, "case_count": len(cases)}
    package_db_id = int(row["id"])
    for case in cases:
        content = case.model_dump(exclude_unset=True)
        content_checksum = checksum(content)
        case_row = connection.execute("""
            INSERT INTO m5_case_versions (package_id, case_id, case_version, status, base_role, content_json, content_checksum)
            VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING id
        """, (package_db_id, case.case_id, case.version, case.status, case.base_role,
              json.dumps(content, ensure_ascii=False), content_checksum)).fetchone()
        case_db_id = int(case_row["id"])
        for position, target in enumerate(case.indicator_targets, 1):
            connection.execute("""
                INSERT INTO m5_case_targets (case_version_id, indicator_id, m2_version, skill_id, component_id, target_json, display_order)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s)
            """, (case_db_id, target.indicator_id, target.m2_version, target.skill_id, target.component_id,
                  json.dumps(target.model_dump(exclude_unset=True), ensure_ascii=False), position))
        for table, key, values in (
            ("m5_case_characters", "character_id", case.characters),
            ("m5_case_materials", "material_id", case.materials),
            ("m5_case_scenario_steps", "step_id", case.scenario),
        ):
            for position, value in enumerate(values, 1):
                payload = value.model_dump()
                connection.execute(
                    f"INSERT INTO {table} (case_version_id,{key},content_json,display_order) VALUES (%s,%s,%s::jsonb,%s)",
                    (case_db_id, payload[key], json.dumps(payload, ensure_ascii=False), position),
                )
    return {"package_db_id": package_db_id, "created": True, "case_count": len(cases)}


def import_package_directory(connection, directory: Path) -> dict:
    return import_package(
        connection,
        package=json.loads((directory / "case-package.json").read_text()),
        manifest=json.loads((directory / "manifest.json").read_text()),
        execution_rules=json.loads((directory / "execution-rules.json").read_text()),
    )


def package_readback(connection, package_db_id: int) -> dict:
    package = dict(connection.execute("SELECT * FROM m5_packages WHERE id=%s", (package_db_id,)).fetchone())
    cases = [dict(x) for x in connection.execute("""
        SELECT cv.id, cv.case_id, cv.case_version, cv.status, cv.base_role, cv.content_checksum,
               count(DISTINCT t.indicator_id) AS target_count,
               count(DISTINCT m.material_id) AS material_count,
               count(DISTINCT s.step_id) AS scenario_step_count
        FROM m5_case_versions cv
        LEFT JOIN m5_case_targets t ON t.case_version_id=cv.id
        LEFT JOIN m5_case_materials m ON m.case_version_id=cv.id
        LEFT JOIN m5_case_scenario_steps s ON s.case_version_id=cv.id
        WHERE cv.package_id=%s GROUP BY cv.id ORDER BY cv.case_id
    """, (package_db_id,)).fetchall()]
    return {"package": package, "cases": cases}


def qa_lab_catalog(connection, package: dict) -> dict:
    profiles = [dict(x) for x in connection.execute("""
        SELECT p.id, p.user_id, p.checksum, p.content_json, u.full_name
        FROM assessment_personalized_profiles p JOIN users u ON u.id=p.user_id
        WHERE p.status='ready' ORDER BY p.id DESC LIMIT 200
    """).fetchall()]
    return {
        "source_status": package["source_status"], "qa_scope": True,
        "profiles": [{"id": x["id"], "user_id": x["user_id"], "full_name": x["full_name"],
                      "checksum": x["checksum"],
                      "base_role": (x["content_json"].get("base_role") or x["content_json"].get("base_role_code")
                                    or (x["content_json"].get("role_profile") or {}).get("code"))} for x in profiles],
        "cases": [{"case_id": x["case_id"], "case_version": x["version"], "title": x["title"],
                   "base_role": x["base_role"], "indicator_ids": [y["indicator_id"] for y in x["indicator_targets"]],
                   "admitted_for_assessment": False} for x in package["cases"]],
    }
