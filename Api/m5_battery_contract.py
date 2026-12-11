"""Frozen v1.2 scenario bindings for the isolated batteries."""

from __future__ import annotations

import json

import re

import unicodedata

from copy import deepcopy

from pathlib import Path

from Api.assessment_case_contracts import PreparedCaseV4

from Api.m5_package import digest

from Api.m5_passport import missing

from Api.m5_passport_v12 import SCENARIO_FIELDS, student_location_keys

from Api.m5_source_calculations import division_findings, quantity_basis_division_checks, window_duration_findings

from Api.m5_schedule_dependencies import handoff_finding

from scripts.build_m5_sales_package import _participant_presentation, _ref

RULE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.6.0"

FACILITATOR = "FACILITATOR"

PILOT_CASE_SUFFIX = "-pilot.1"

_URI_TOKEN = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|\bwww\.|\bm5-material:/|\b(?:about|blob|data|javascript|mailto|news|sms|tel|urn|view-source):)"
    r"[^\s<>\"'`«»“”‘’]+",
    re.IGNORECASE,
)

_MATERIAL_LINK = re.compile(r"(?<![\w+/=@.%-])m5-material://[^\s<>\"'`«»“”‘’(){}\[\]]+")

_PROSE_LINK_LABEL = re.compile(r"(?<![\w+/=:@.%-])[^\W\d_][\w-]*[ \t]*:\Z")

def uri_tokens(text: str) -> list[tuple[int, str]]:
    """Scan outer URI spans so a scheme nested inside one is never read separately."""
    return [(match.start(), match.group().rstrip(".,;:!?")) for match in _URI_TOKEN.finditer(text)]

def material_links(text: str) -> list[tuple[int, str]]:
    """Read complete internal link tokens, keeping suffixes inside the address."""
    return [(offset, match.group().rstrip(".,;:!?")) for offset, _ in uri_tokens(text)
            if (match := _MATERIAL_LINK.match(text, offset))
            and (offset == 0 or text[offset - 1] != ":" or _PROSE_LINK_LABEL.search(text, 0, offset))]

def source_case_version(version: str, *, pilot: bool) -> str:
    if pilot and not version.endswith(PILOT_CASE_SUFFIX):
        raise ValueError("M5_BATTERY_PILOT_CASE_VERSION_INVALID")
    return version.removesuffix(PILOT_CASE_SUFFIX) if pilot else version

def load_scenario(case: dict, directory: Path, *, pilot: bool = False) -> dict:
    manifest = json.loads((directory / "manifest.json").read_bytes())
    raw = (directory / "scenario-rules.json").read_bytes()
    checksum = digest(raw)
    package = json.loads(raw)
    artifacts = [{"name": "scenario-rules.json", "sha256": checksum}]
    revision = package.get("schema_version")
    review_content = None
    if revision == 2:
        review_raw = (directory / "case-content-contract.json").read_bytes()
        review_sha = digest(review_raw)
        if package.get("review_content_sha256") != review_sha:
            raise ValueError("M5_BATTERY_REVIEW_CONTENT_CHECKSUM_MISMATCH")
        artifacts.append({"name": "case-content-contract.json", "sha256": review_sha})
        review_content = {"contract": json.loads(review_raw), "checksum": review_sha}
    if (manifest["id"], manifest["version"], manifest["artifacts"]) != (
        package["id"], package["version"], artifacts,
    ) or revision not in {1, 2} or package["scope"] != "isolated_qa":
        raise ValueError("M5_BATTERY_SCENARIO_PACKAGE_INVALID")
    case_id, version = case["case_id"], case["version"]
    overlay = package["cases"].get(case_id)
    if not overlay or (overlay["case_version"], overlay["passport_sha256"]) != (
        source_case_version(version, pilot=pilot), case["passport_source"]["sha256"],
    ):
        raise missing(case_id, version, "17→scenario rule package")
    passport = case["passport"]
    student = package["id"] == "m5-student-battery-scenario"
    if student != (case["base_role"] == "student"):
        raise missing(case_id, version, "6→scenario base role")
    source = passport["17 Сценарий Dialogue"]
    start, materials, events, finish = (source[key] for key in SCENARIO_FIELDS)
    material_ids = {row["ID"] for row in materials}
    fact_ids = {item for item in material_ids if item.startswith("F")}
    event_by_id = {row["ID"]: row for row in events}
    roles = overlay["roles"]
    settings = overlay["events"]
    private_material_ids = set(overlay.get("private_material_ids", ()))
    if not private_material_ids <= material_ids - set(start["Последовательность предъявления"]) - fact_ids:
        raise missing(case_id, version, "17.2→private material availability")
    if (len(settings) != len(event_by_id) or {row["id"] for row in settings} != set(event_by_id)
            or {row["delivery_id"] for row in settings if row["delivery_id"]}
            != material_ids - set(start["Последовательность предъявления"]) - fact_ids - private_material_ids):
        raise missing(case_id, version, "17→scenario event and material coverage")
    speaker_ids = roles.keys() | ({FACILITATOR} if student or not roles else set())
    for row in settings:
        if (not row["speaker_ids"] or not set(row["speaker_ids"]) <= speaker_ids
                or not set(row["fact_ids"]) <= fact_ids
                or row["requires_material_id"] not in (material_ids | {None})
                or row["kind"] not in {"reply", "delivery", "transfer", "forward", "transfer_reply"}):
            raise missing(case_id, version, f"17.3/{row['id']}→scenario rule")
    material_by_id = {row["ID"]: row for row in materials}
    source_checks = {}
    for key in ("explicit_calculation_materials", "quantity_basis_calculation_materials", "explicit_window_duration_materials"):
        checked = overlay.get(key, [])
        if (not isinstance(checked, list) or any(not isinstance(item, str) for item in checked)
                or len(set(checked)) != len(checked) or not set(checked) <= material_ids - fact_ids):
            raise missing(case_id, version, f"17.2→{key}")
        if checked:
            source_checks[key] = checked
    handoff_materials = overlay.get("explicit_handoff_materials", {})
    if (not isinstance(handoff_materials, dict)
            or not handoff_materials.keys() <= material_ids.intersection(start["Последовательность предъявления"]) - fact_ids
            or any(not isinstance(role, str) or role not in roles for role in handoff_materials.values())):
        raise missing(case_id, version, "17.2→explicit_handoff_materials")
    if handoff_materials:
        source_checks["explicit_handoff_materials"] = handoff_materials
    material_sections = overlay.get("material_sections", {})
    for material_id, headings in material_sections.items():
        if (material_id not in material_ids - fact_ids or not isinstance(headings, list) or not headings
                or any(not isinstance(heading, str) or not heading.strip() or "\n" in heading for heading in headings)
                or len(set(headings)) != len(headings)):
            raise missing(case_id, version, f"17.2/{material_id}/sections")
    for key, role in roles.items():
        if not set(role["known_material_ids"] + role.get("partial_material_ids", [])) <= material_ids - fact_ids:
            raise missing(case_id, version, f"17.2/{key}/Кому известно до начала")
        for material_id, allowed in role.get("known_material_sections", {}).items():
            if (material_id not in role.get("partial_material_ids", ()) or material_id in role["known_material_ids"]
                    or not isinstance(allowed, list) or not allowed or len(allowed) != len(set(allowed))
                    or not set(allowed) < set(material_sections.get(material_id, ()))):
                raise missing(case_id, version, f"17.2/{material_id}/{key}/sections")
    material_source = overlay.get("material_source")
    generation_addendum = overlay.get("generation_addendum")
    numbered = overlay.get("number_initial_materials")
    if "number_initial_materials" in overlay and (
            numbered is not True or any(re.fullmatch(r"M\d{2}", item) is None
                                        for item in start["Последовательность предъявления"] if item != "P00")):
        raise missing(case_id, version, "17.1→participant material numbers")
    if material_source is not None:
        material_id, heading = material_source["material_id"], material_source["section"]
        readers = material_source["reader_ids"]
        opening_evidence = material_source.get("opening_reply_evidence")
        if (material_id not in start["Последовательность предъявления"]
                or heading not in material_sections.get(material_id, ())
                or material_source["link_section"] not in set(material_sections[material_id]) - {heading}
                or not material_source["version_label"].strip() or not material_source["opening_confirmation"].strip()
                or not isinstance(generation_addendum, str)
                or not generation_addendum.strip() or not readers or len(readers) != len(set(readers))
                or not any(row["id"] == material_source["event_id"] and row["kind"] == "transfer_reply"
                           and row.get("reply_confirmation") and set(readers) <= set(row["speaker_ids"]) for row in settings)
                or any(material_id in roles.get(reader, {}).get("known_material_ids", ())
                       or heading in roles.get(reader, {}).get("known_material_sections", {}).get(material_id, ())
                       for reader in readers)):
            raise missing(case_id, version, f"17.2/{material_id}/material_source")
        if "opening_reply_evidence" in material_source and (
                not isinstance(opening_evidence, str) or not opening_evidence.strip()
                or not material_source.get("opening_follow_up")):
            raise missing(case_id, version, "17.3/E01_RECEIPT/opening_reply_evidence")
        if "opening_plain_confirmation" in material_source and (
                material_source["opening_plain_confirmation"] is not True or not opening_evidence):
            raise missing(case_id, version, "17.3/E01_RECEIPT/opening_plain_confirmation")
        if identifier := material_source.get("version_identifier"):
            examples = ", ".join(identifier["examples"])
            generation_addendum += (f"\n{identifier['instruction']} Формат: {identifier['pattern']}. "
                                    f"Примеры идентификаторов: {examples}.")
    opening = overlay["opening"]
    if opening and (opening["speaker_id"] not in roles or opening["material_id"] not in start["Последовательность предъявления"]):
        raise missing(case_id, version, "17.1/Первая реплика")
    acknowledgement = overlay.get("final_acknowledgement")
    if acknowledgement and (not student or acknowledgement["speaker_id"] not in roles
                            or not acknowledgement["text"].strip()):
        raise missing(case_id, version, "17.4→scenario acknowledgement")
    locations = {}
    for target in case["indicator_targets"]:
        references = ([key for location in target["scenario_locations"] for key in student_location_keys(location)]
                      if student else [re.split(r"[/ ]", value.strip())[-1] for value in target["scenario_locations"]])
        references = list(dict.fromkeys(references))
        character_ids = [key for key in references if key in roles]
        locations[target["indicator_id"]] = {
            "material_refs": [key for key in references if key in material_ids - fact_ids],
            "event_refs": [key for key in references if key in event_by_id] + (
                [finish.get("ID", "SCENARIO_COMPLETION")] if "17.4" in references else []
            ),
            "character_refs": character_ids,
            "authority_refs": ["participant", *(f"character:{key}" for key in character_ids)],
        }
    conditional = {}
    for indicator, event_ids in overlay.get("conditional_indicators", {}).items():
        target = next((item for item in case["indicator_targets"] if item["indicator_id"] == indicator), None)
        if not student or not target or not event_ids or not set(event_ids) <= event_by_id.keys():
            raise missing(case_id, version, f"22/{indicator}→conditional scenario events")
        conditional[indicator] = {
            "event_ids": event_ids,
            "condition": target["observation_condition"],
            "source": target["source"],
        }
    role_sources = {}
    participants = passport["11 Участники и позиции"]
    for key, role in roles.items():
        if student:
            source_role = role["participant_quote"]
            label = role["public_label"]
            if participants.count(source_role) != 1 or not source_role.startswith(label + " —"):
                raise missing(case_id, version, f"11/{key}→scenario role")
        else:
            source_role = participants[role["participant_index"]]
            label = next((source_role[field] for field in ("Персонаж", "Обозначение", "Роль", "Функция")
                          if isinstance(source_role.get(field), str) and source_role[field].strip()), key)
        role_sources[key] = {
            **role, "source": source_role, "public_label": label,
            **({"passport_source": case["passport_sources"]["11"]} if student else {}),
            "knowledge_limits": {item: material_by_id[item]["Кому известно до начала"]
                                 for item in role.get("partial_material_ids", [])},
        }
    applicability = passport["18 Правила персонализации и ролевой адаптации"]
    if revision == 2 and not student and (not isinstance(applicability, dict) or not applicability or any(
        not isinstance(key, str) or not key.strip() or not value for key, value in applicability.items()
    )):
        raise missing(case_id, version, "18→adaptation sections")
    fit_criteria = overlay.get("profile_fit")
    if fit_criteria is not None:
        FIELDS=("regular_tasks","decision_situations","constraints_and_interactions")

        if (overlay["profile_capability"] is not None or not isinstance(fit_criteria, dict) or not fit_criteria
                or not isinstance(package.get("profile_fit_instruction"), str) or not package["profile_fit_instruction"].strip()
                or any(not isinstance(row, dict) or row.keys() != {
                    "source", "fields", "requirement", "question", "incompatibility"
                } or row["source"] not in applicability or not isinstance(row["fields"], list) or not row["fields"]
                    or not set(row["fields"]) <= set(FIELDS)
                    or not all(isinstance(row[key], str) and row[key].strip()
                               for key in ("requirement", "question", "incompatibility")) for row in fit_criteria.values())):
            raise missing(case_id, version, "18→profile fit")
    work_task = overlay.get("work_task")
    if "work_task" in overlay:
        if (not fit_criteria or not isinstance(work_task, dict)
                or work_task.keys() != {"source", "instruction", "question", "incompatibility"}
                or not all(isinstance(value, str) and value.strip() for value in work_task.values())
                or work_task["source"] not in applicability):
            raise missing(case_id, version, "18→work task selection")
        field_ref = case["passport_sources"]["18"]
        source_key = work_task["source"].replace("~", "~0").replace("/", "~1")
        work_task = {**work_task, "passport_ref": {**field_ref, "pointer": f"{field_ref['pointer']}/{source_key}"},
                     "requirement": applicability[work_task["source"]]}
    return {
        "ref": {"id": package["id"], "version": package["version"], "checksum": checksum},
        "start_ids": start["Последовательность предъявления"],
        "material_ids": [row["ID"] for row in materials] if student else sorted(material_ids - fact_ids),
        "fact_ids": sorted(fact_ids), "finish": finish, "opening": opening,
        "applicability": applicability,
        **({"work_task": work_task} if work_task else {}),
        **({"review_content": review_content} if review_content is not None else {}),
        **({"profile_fit": {"case_id": case_id, "criteria": fit_criteria,
                            "instruction": package["profile_fit_instruction"]}} if fit_criteria else {}),
        "profile_capability": overlay["profile_capability"], "control": package["control"],
        "instructions": package["instructions"],
        "observability_references": locations,
        "roles": role_sources,
        **({
            "student": True,
            "introduction": start["Начальное предъявление"],
            "introduction_source": case["passport_sources"]["17.1/Начальное предъявление"],
            "finish_source": case["passport_sources"]["17.4/Финальная подача"],
            "material_sources": {key: case["passport_sources"][f"17.2/{key}"] for key in material_ids},
            "private_material_ids": sorted(private_material_ids),
            "conditional_observability": conditional,
        } if student else {}),
        **({"material_sections": material_sections} if material_sections else {}),
        **({"material_source": material_source} if material_source else {}),
        **({"generation_addendum": generation_addendum} if generation_addendum else {}),
        **({"final_acknowledgement": {**acknowledgement, "source": case["passport_sources"]["17.4/Финальная подача"]}}
           if acknowledgement else {}),
        **({"number_initial_materials": True} if numbered else {}),
        **source_checks,
        "events": [
            {**row, "passport": event_by_id[row["id"]],
             "source": case["passport_sources"][f"17.3/{row['id']}"]}
            for row in settings
        ],
    }
