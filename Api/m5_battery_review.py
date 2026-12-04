"""Applicability for the v1.2 passport, resolved before any provider call."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

from Api.m5_battery_contract import source_case_version
from Api.cycle_execution_manifest import (
    M5_SPEC02_FACT_RULE_PATHS, M5_SPEC02_MATERIAL_RULES, M5_SPEC02_MATERIAL_RULES_V3, M5_SPEC02_MATERIAL_RULES_V4,
    M5_SPEC02_MATERIAL_RULES_V5, M5_SPEC02_MATERIAL_RULES_V6, M5_SPEC02_MATERIAL_RULES_V7,
)
from Api.m5_functional_tester import STUDENT_BATTERY_REVIEW_PROTOCOL, STUDENT_BATTERY_REVIEW_SCOPE, checksum
from Api.m5_participant_grounding import CASE_AUTHORITY, CHECK_IDS
from Api.m5_passport_v12 import INVARIANT_LINKS, REFERENCE_ID, student_location_keys
from Api.m5_spec02_advantage import I02
from Api.m5_spec02_facts import P00_CHECK


def _source_field(label: str) -> str:
    return re.sub(r"^(\d+(?:\.\d+)?)\s+", r"\1/", label.strip())


def build_plan(snapshot: dict, protocol: dict, contract_path: Path, m2: dict, *,
               material_rules: dict | None = None) -> dict:
    case, design = snapshot["case_version"], snapshot["battery_scenario"]
    student = design.get("student")
    if student:
        raw = contract_path.read_bytes()
        contract, contract_checksum = json.loads(raw), checksum(raw)
        expected_scope = STUDENT_BATTERY_REVIEW_SCOPE
        expected_versions = {"2.2.0"}
        if protocol.get("version") != STUDENT_BATTERY_REVIEW_PROTOCOL:
            raise ValueError("M5_BATTERY_REVIEW_PROTOCOL_MISMATCH")
    elif review_content := design.get("review_content"):
        contract = review_content["contract"]
        contract_checksum = review_content["checksum"]
        expected_scope = "battery_v0.6"
        scenario_version = design["ref"]["version"]
        expected_versions = {"1.10.0": {"2.1.0"}, "1.10.1": {"2.1.1"}, "1.10.2": {"2.1.2"},
                             "1.10.3": {"2.1.3"}, "1.10.4": {"2.1.4"}, "1.11.1": {"2.1.5"}}.get(scenario_version, ())
        if protocol.get("version") != ("3.5.0" if scenario_version == "1.11.1" else "3.3.0"):
            raise ValueError("M5_BATTERY_REVIEW_PROTOCOL_MISMATCH")
    else:
        raw = contract_path.read_bytes()
        contract, contract_checksum = json.loads(raw), checksum(raw)
        expected_scope = protocol.get("scope")
        expected_versions = {"battery_v0.3_qa": {"2.0.0", "2.0.1"}, "battery_v0.4_qa": {"2.0.2"}}.get(
            expected_scope, set()
        )
    passport, pointers = case["passport"], case["passport_sources"]
    case_id, version = case["case_id"], case["version"]
    source = case["passport_source"]
    overlay = contract.get("cases", {}).get(case_id, {})
    if contract.get("version") not in expected_versions or (
        contract.get("id"), contract.get("schema_version"), contract.get("scope"),
            overlay.get("case_version"), overlay.get("passport_sha256")) != (
        "m5-functional-passport-content", 2, expected_scope,
        source_case_version(version, pilot=snapshot.get("battery_pilot", False)), source["sha256"],
    ):
        raise ValueError("M5_BATTERY_REVIEW_CASE_VERSION_MISMATCH")
    contract_ref = {key: contract[key] for key in ("id", "version", "sources")}
    contract_ref["checksum"] = contract_checksum
    case_ref = {
        "case_id": case_id, "case_version": version,
        "checksum": snapshot["refs"]["case"]["case_version_checksum"],
        "passport": source, "passport_version": case["passport_version"],
    }

    def reference(label):
        return pointers[_source_field(label)]

    def value(label):
        node = {"Паспорт": passport}
        for segment in reference(label)["pointer"].split("/")[1:]:
            key = segment.replace("~1", "/").replace("~0", "~")
            node = node[int(key)] if isinstance(node, list) else node[key]
        return node

    def definition(base, labels, sections, requirement, **extra):
        return {
            **base,
            "mandatory": True,
            "requirement": requirement,
            "finding_evidence_sections": list(dict.fromkeys(sections)),
            "source_ref": {**case_ref, "locations": [reference(label) for label in dict.fromkeys(labels)], **extra},
        }

    checks = []
    for item in protocol["common_checks"]:
        check = deepcopy(item)
        labels = check.pop("source_fields")
        sections = check.pop("finding_evidence_sections")
        checks.append(definition(check, labels, sections, item["requirement"]))

    all_content = protocol["common_checks"][0]["finding_evidence_sections"]
    invariants = passport["16 Инвариантное ядро"]
    if student:
        checks.append(definition(
            {"check_id": "invariant:16", "category": "invariant", "protected": True},
            ["16", *student_location_keys(invariants)], all_content, invariants,
        ))
    for row in invariants if not student else ():
        label = row["InvariantID"]
        linked = []
        for key in INVARIANT_LINKS:
            links = row.get(key, [])
            for link in links if isinstance(links, list) else [links]:
                if _source_field(link) in pointers:
                    linked.append(link)
                else:
                    linked.extend(REFERENCE_ID.findall(link))
        checks.append(definition(
            {"check_id": "invariant:" + label, "category": "invariant", "protected": True},
            [label, *linked], all_content, row,
        ))

    indicator_refs = {}
    event_ids = {event["id"] for event in design["events"]}
    for target in case["indicator_targets"]:
        indicator = target["indicator_id"]
        indicator_refs[indicator] = m2[indicator]["descriptor"]
        field = f"22/{indicator}"
        row = value(field)
        locations = (list(dict.fromkeys(key for location in target["scenario_locations"]
                                       for key in student_location_keys(location)))
                     if student else target["scenario_locations"])
        sections = [f"candidate_as/IndicatorObservability/{indicator}"]
        for location in locations:
            location_id = _source_field(location).rsplit("/", 1)[-1]
            if location_id in design["material_ids"]:
                sections.append(f"candidate_as/Материалы/{location_id}")
            elif location_id in design["fact_ids"]:
                sections.append(f"candidate_as/Закрытые фиксированные факты/{location_id}")
            elif location_id in design["roles"]:
                sections.append(f"candidate_as/Активные персонажи/{location_id}")
            elif location_id in event_ids:
                sections.extend((f"candidate_as/События/{location_id}", f"candidate_as/RuntimeBindings/{location_id}"))
        authored_locations = ([f"{field}/Место в сценарии/{index}" for index in range(len(row["Место в сценарии"]))]
                              if student else [])
        checks.append(definition(
            {"check_id": "indicator:" + indicator, "category": "indicator_observability", "protected": True},
            [field, *authored_locations, *locations], sections,
            {"functional_conditions": row.get("Функциональные условия", []),
             "designed_condition": row.get("Проектное условие", []),
             "materials": row.get("Материалы и факты по функции", []),
             "opportunity": row["Условие возникновения"], "locations": row["Место в сценарии"],
             "observable_form": row["Доступная форма проявления"], "validity_risk": row["Риск потери"]},
            m2=target["normative_source"], indicator_id=indicator, skill_id=target["skill_id"],
        ))

    by_id = {item["check_id"]: item for item in checks}
    if len(by_id) != len(checks):
        raise ValueError("M5_FUNCTIONAL_TESTER_CHECK_ID_CONFLICT")
    for check_id, extra in overlay["requirements"].items():
        item = by_id[check_id]
        item["requirement"] = {"passport_or_protocol": item["requirement"], "case_content": extra["requirement"]}
        item["source_ref"]["case_content"] = contract_ref
        item["source_ref"]["supplemental_locations"] = [reference(label) for label in extra["source_fields"]]
        if "work_task" in design and check_id == I02:
            item["finding_evidence_sections"] = extra["finding_evidence_sections"]
        else:
            item["finding_evidence_sections"] = list(dict.fromkeys(
                [*item["finding_evidence_sections"], *extra["finding_evidence_sections"]]
            ))

    if "work_task" in design:
        for check_id in CHECK_IDS:
            by_id[check_id]["work_task_finding"] = True
            by_id[check_id]["source_ref"]["work_task"] = design["work_task"]["passport_ref"]

    if material_rules:
        for check_id in (P00_CHECK, I02):
            item = by_id[check_id]
            item["requirement"]["spec02_materials"] = material_rules["review"]
            item["source_ref"]["spec02_material_rules"] = snapshot["refs"]["spec02_material_rules"]
        for field in ("p00_review_sources", "p00_profile_evidence"):
            if field in material_rules:
                by_id[P00_CHECK]["requirement"][field] = material_rules[field]
        if "i02_basis" in material_rules:
            by_id[I02]["i02_basis_required"] = True
            by_id[I02]["requirement"]["i02_basis"] = material_rules["i02_basis"]
            version = {
                M5_SPEC02_MATERIAL_RULES_V3: 3, M5_SPEC02_MATERIAL_RULES_V4: 4,
                M5_SPEC02_MATERIAL_RULES_V5: 5, M5_SPEC02_MATERIAL_RULES_V6: 6,
                M5_SPEC02_MATERIAL_RULES_V7: 7, M5_SPEC02_MATERIAL_RULES: 8,
                **dict.fromkeys(M5_SPEC02_FACT_RULE_PATHS, 9),
            }.get(snapshot["refs"]["spec02_material_rules"]["path"])
            if version:
                by_id[I02]["i02_basis_version"] = version

    if basis := snapshot.get("participant_grounding"):
        source_paths = sorted({CASE_AUTHORITY, *(path for paths in basis["sources"].values() for path in paths)})
        for check_id in CHECK_IDS:
            item = by_id[check_id]
            item["participant_basis_paths"] = source_paths
            item["finding_evidence_sections"] = list(dict.fromkeys(
                [*item["finding_evidence_sections"], "candidate_as/RuntimeBindings", "candidate_as/Название"],
            ))

    return {
        "protocol": {key: protocol[key] for key in ("id", "version", "checksum", "scope")},
        "content_contract": contract_ref, "case_ref": case_ref,
        "required_checks": checks, "not_applicable_checks": [],
        "indicator_descriptors": indicator_refs,
        "risk_context": {"source_ref": reference("21"), "risks": value("21")},
    }
