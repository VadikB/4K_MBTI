"""Compare supplied passports with TEST and capture the product generator request offline."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from io import BytesIO
from os import environ
from pathlib import Path
from zipfile import ZipFile

from Api import m5_functional_generation_service as generation
from Api import m5_specialist_policy
from Api.cycle_execution_manifest import (
    DEFAULT_DEPENDENCIES, M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE,
    ROOT, battery_pilot_review_path, battery_scenario_path,
)
from Api.llm.provider_contract import load_provider_contract
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_profile import review
from Api.m5_case_runtime import checksum
from Api.m5_passport_v12 import SCENARIO_FIELDS
from tests.unit.test_m5_specialist_profile import Gateway, candidates, proof, sources


PROGRAMS = (("specialist_pilot", "2.2"), ("student_pilot", "1.0"))
PROVIDER = ROOT / DEFAULT_DEPENDENCIES["provider_contract"] / "manifest.json"
SCENARIO = "17 Сценарий Dialogue"
REPLAY_ENTRY = "examples/P4K_SPEC_STUD_replay.zip"


class RequestCaptured(Exception):
    """Stop at the boundary where a model provider would receive the request."""


class CaptureGateway:
    def chat_with_trace(self, messages, **options):
        self.messages = messages
        self.routing_key = options["routing_key"]
        raise RequestCaptured


class Spec09FixtureGateway:
    def chat(self, messages, *, routing_key, **_):
        code = "CASE.SPEC.09"
        if routing_key.startswith("m5-specialist-profile-evidence:"):
            evidence = {
                "work": {
                    "object": [proof("user_context/regular_tasks", "образцу заявки")],
                    "selection_contribution": [proof("user_context/regular_tasks", "проверяю работу кандидата")],
                    "contradiction": [],
                },
                "authority": {
                    "recommendation_authority": [proof("user_context/constraints_and_interactions", "рекомендую кандидата")],
                    "decision_owner": [proof("user_context/constraints_and_interactions", "Решение о найме принимает руководитель")],
                    "contradiction": [],
                },
            }
            return json.dumps({"cases": {code: evidence}}, ensure_ascii=False)
        if routing_key.startswith("m5-specialist-profile-verification:"):
            evidence = json.loads(messages[-1]["content"])["evidence"][code]
            return json.dumps({"cases": {code: {"same_example": True, "criteria": {
                key: {component: bool(proofs) for component, proofs in parts.items()}
                for key, parts in evidence.items()
            }}}})
        raise AssertionError(f"Unexpected SPEC.09 request {routing_key}")


def controlled_profile(case, design, policy, provider):
    if design.get("student"):
        return {"base_role": "student", "user_context": {}}, None
    case_id = case["case_id"]
    if case_id == "CASE.SPEC.02":
        profile, gateway = sources(), Gateway(candidates())
    elif case_id == "CASE.SPEC.09":
        profile = {"user_context": {
            "regular_tasks": "По образцу заявки проверяю работу кандидата и оцениваю её качество.",
            "constraints_and_interactions": "После проверки рекомендую кандидата. Решение о найме принимает руководитель.",
        }}
        gateway = Spec09FixtureGateway()
    else:
        return sources(), None
    receipt = review(profile, [design], gateway, operation_id=f"p4k03:{case_id}",
                     policy=policy, provider_ref=provider)[case_id]
    return profile, receipt


def capture(case, row, catalog, program, design, scenario_path):
    provider = load_provider_contract(PROVIDER)
    catalog_ref = {"id": catalog["catalog_id"], "version": catalog["catalog_version"],
                   "package_version": catalog["package_version"]}
    policy_ref = m5_specialist_policy.binding_ref(program, catalog_ref)
    policy = m5_specialist_policy.load(policy_ref) if policy_ref else None
    profile, fit = controlled_profile(case, design, policy, provider)
    review_path = battery_pilot_review_path(catalog["review_package"])
    snapshot = generation.build_passport_snapshot(
        case_version=case, profile=profile, operation_id=f"p4k03:{case['case_id']}", synthetic=True,
        case_version_checksum=row["content_checksum"], selected_base_role=row["base_role"],
        as_package=ROOT / review_path, review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE if policy else None,
        provider_contract=provider, battery_scenario_package=scenario_path, battery_pilot=True,
        battery_profile_fit=fit, specialist_policy=policy,
        package_ref={"id": catalog["package_id"], "version": catalog["package_version"]},
    )
    gateway = CaptureGateway()
    try:
        generation.generate(snapshot, gateway)
    except RequestCaptured:
        pass
    else:
        raise AssertionError(f"Generator request missing for {case['case_id']}")
    payload = json.loads(gateway.messages[-1]["content"])
    expected = {"CaseID": case["case_id"], "Version": row["case_version"], "Паспорт": case["passport"]}
    if payload["case"] != expected or payload["normative_indicator_targets"] != case["indicator_targets"]:
        raise ValueError(f"Generator changed the published passport or targets of {case['case_id']}")
    scenario = payload["scenario_contract"]
    if payload["requirements"]["base_role"] != row["base_role"] or any(
        scenario[key] != design[key] for key in ("start_ids", "roles", "events", "finish")
    ):
        raise ValueError(f"Generator changed the role or scenario of {case['case_id']}")
    fingerprint, _ = generation._message_fingerprint(gateway.messages)
    if not gateway.routing_key.endswith(f":generation:{fingerprint[:12]}"):
        raise ValueError(f"Generator request fingerprint mismatch for {case['case_id']}")
    return {
        "check": "captured_at_generator_boundary_controlled_profile",
        "request_sha256": fingerprint,
        "payload_sha256": checksum(payload),
        "case_version": payload["case"]["Version"],
        "base_role": payload["requirements"]["base_role"],
        "passport_sha256": checksum(payload["case"]["Паспорт"]),
        "field_23_present": "23" in fields(payload["case"]["Паспорт"]),
        "start_order": scenario["start_ids"],
        "runtime_roles": {role: value["public_label"] for role, value in scenario["roles"].items()},
        "reaction_ids": [event["id"] for event in scenario["events"]],
        "finish_source_id": scenario["finish"].get("ID"),
        "target_ids": [target["indicator_id"] for target in payload["normative_indicator_targets"]],
        "input_keys": sorted(payload),
        "specialist_preparation_policy": policy_ref,
        "provider_contract": {key: provider[key] for key in ("version", "checksum", "model")},
    }


def archive_passports(path):
    raw = path.read_bytes()
    archive = {"source": path.name, "sha256": sha256(raw).hexdigest()}
    with ZipFile(BytesIO(raw)) as supplied:
        if REPLAY_ENTRY in supplied.namelist():
            raw = supplied.read(REPLAY_ENTRY)
            archive.update(replay_entry=REPLAY_ENTRY, replay_sha256=sha256(raw).hexdigest())
    with ZipFile(BytesIO(raw)) as replay:
        passports = {}
        for name in sorted(replay.namelist()):
            if not name.startswith("pas/JSON/") or not name.endswith(".json"):
                continue
            data = replay.read(name)
            document = json.loads(data)
            case_id = document["CaseID"]
            if case_id in passports:
                raise ValueError(f"Duplicate working passport {case_id}")
            passports[case_id] = (document, {"file": name, "sha256": sha256(data).hexdigest(),
                                            "version": document["Version"], "status": document["Status"]})
    return archive, passports


def fields(passport):
    return {key.split(maxsplit=1)[0]: value for key, value in passport.items()}


def pointer(*parts):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def rule_entries(section, value):
    base = ("Паспорт", SCENARIO, section)
    if isinstance(value, list):
        for index, row in enumerate(value):
            yield {"source_id": row["ID"], "pointer": pointer(*base, index), "rule": row}
    else:
        yield {"source_id": value.get("ID"), "pointer": pointer(*base), "rule": value}


def compare_sections(working, published, design):
    execution_events = {event["id"]: event for event in design["events"]}
    result = {}
    for section in SCENARIO_FIELDS:
        number = section.split(maxsplit=1)[0]
        current = list(rule_entries(section, published[SCENARIO][section]))
        baseline = {entry["source_id"]: entry for entry in rule_entries(section, working[SCENARIO][section])}
        for entry in current:
            source_id = entry["source_id"]
            comparison = baseline.pop(source_id, None)
            entry["working_pointer"] = comparison["pointer"] if comparison is not None else None
            if comparison is not None and comparison["rule"] != entry["rule"]:
                entry["working_rule"] = comparison["rule"]
            if number == "17.3":
                overlay = execution_events.get(source_id)
                entry["execution_overlay"] = ({key: value for key, value in overlay.items() if key != "passport"}
                                              if overlay is not None else None)
        result[number] = {"published": current, "working_only": list(baseline.values())}
    result["17.1"]["execution_overlay"] = {"start_ids": design["start_ids"], "opening": design["opening"]}
    result["17.2"]["execution_overlay"] = {
        "material_ids": design["material_ids"], "fixed_facts": design["fact_ids"],
        "private_material_ids": design.get("private_material_ids", []),
        "role_materials": {role: {key: value[key] for key in (
            "known_material_ids", "partial_material_ids", "known_material_sections",
        ) if key in value} for role, value in design["roles"].items()},
    }
    result["17.4"]["execution_overlay"] = {
        "final_event_id": design["finish"].get("ID", "SCENARIO_COMPLETION"),
        "final_reply_rule_ids": [event["id"] for event in design["events"] if event.get("final_reply")],
        "final_acknowledgement": design.get("final_acknowledgement"),
    }
    return result


def build(readback, working):
    catalogs = {row["id"]: row for row in readback["catalogs"]}
    programs = {row["catalog_db_id"]: row for row in readback["programs"] if (row["code"], row["version"]) in PROGRAMS}
    traces = {(row["catalog_db_id"], row["case_id"], row["case_version"]): row for row in readback["inputs"]}
    results = []
    for row in sorted(readback["cases"], key=lambda value: value["case_id"]):
        catalog_id, case_id = row["catalog_db_id"], row["case_id"]
        if catalog_id not in programs:
            continue
        case = row["content_json"]
        catalog, program = catalogs[catalog_id], programs[catalog_id]
        base, work_ref = working[case_id]
        passport_path = ROOT / ("assessment_definitions/cases/competencies_4k/student-battery/0.2-student"
                                if row["base_role"] == "student" else
                                "assessment_definitions/cases/competencies_4k/functional-personalization/0.10")
        published_source = case["passport_source"]
        source_file = passport_path / published_source["file"]
        source_bytes = source_file.read_bytes()
        if sha256(source_bytes).hexdigest() != published_source["sha256"]:
            raise ValueError(f"Published source checksum mismatch for {case_id}")
        published, draft = fields(case["passport"]), fields(base["Паспорт"])
        scenario_path = ROOT / battery_scenario_path(catalog["package_version"], catalog["scenario_ref"])
        design = load_scenario(case, scenario_path, pilot=True)
        sections = compare_sections(base["Паспорт"], case["passport"], design)
        results.append({
            "case_id": case_id,
            "working_passport": work_ref,
            "published": {"program": program["code"], "program_version": program["version"],
                          "catalog": catalog["catalog_id"], "catalog_version": catalog["catalog_version"],
                          "case_version": row["case_version"], "case_checksum": row["content_checksum"],
                          "source": {**published_source, "file": str(source_file.relative_to(ROOT)),
                                     "version": json.loads(source_bytes)["Version"]},
                          "catalog_rule_version": row["rule_version"], "scenario": design["ref"]},
            "differences": {
                "source_bytes_match": work_ref["sha256"] == published_source["sha256"],
                "fields": {key: {"working": draft.get(key), "published": published.get(key)}
                           for key in sorted(draft.keys() | published.keys(), key=int)
                           if draft.get(key) != published.get(key)},
                "field_23": {"working_present": "23" in draft, "published_present": "23" in published},
                "base_roles_match": draft["6"] == published["6"],
                "participants_match": draft["11"] == published["11"],
                "targets_match": draft["22"] == published["22"],
                "section_matches": {section.split(maxsplit=1)[0]: draft["17"][section] == published["17"][section]
                                    for section in SCENARIO_FIELDS},
            },
            "rules": sections,
            "generator_input": capture(case, row, catalog, program, design, scenario_path),
            "test_generator_trace": traces.get((catalog_id, case_id, row["case_version"]),
                                               {"status": "NO_SAVED_AS_FOR_THIS_CASE_AND_CATALOG"}),
        })
    if Counter(row["case_id"] for row in results) != Counter(list(working)) or len(results) != 14:
        raise ValueError("Expected the same 14 distinct CaseIDs in the archive and selected TEST programs")
    return results


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("readback", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    archive, working = archive_passports(args.archive)
    readback = json.loads(args.readback.read_bytes())
    results = build(readback, working)
    args.output.mkdir(parents=True, exist_ok=True)
    receipt = {key: value for key, value in readback.items() if key != "cases"}
    receipt["cases"] = [{key: value for key, value in row.items() if key != "content_json"}
                        for row in readback["cases"]]
    write_json(args.output / "test-readback.json", receipt)
    write_json(args.output / "passport-rules.json", {"schema_version": 1, "archive": archive,
               "local_generator_capture": {"python_hash_seed": environ.get("PYTHONHASHSEED")},
               "test_release": {"sha": readback["sha"], "version": readback["release"]["version"]}, "cases": results})
    rule_count = sum(len(row["rules"]["17.3"]["published"]) for row in results)
    print(f"CaseIDs {len(results)}. Captured requests {len(results)}. Reaction IDs {rule_count}.")


if __name__ == "__main__":
    main()
