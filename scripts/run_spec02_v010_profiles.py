"""Verify synthetic HR and sales SPEC.02 v0.10 packages with the real provider."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

from tests.spec02_v010_profiles import PROFILES

CASE_ID = "CASE.SPEC.02"
PROVIDER_KEYS = ("DEEPSEEK_API_KEYS", "DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_2", "DEEPSEEK_API_KEY_3",
                 "DEEPSEEK_MAX_CONCURRENCY")


def _failure(exc: Exception) -> dict:
    code = str(exc).split(":", 1)[0].strip()
    return {"type": type(exc).__name__, **({"code": code} if re.fullmatch(r"[A-Z0-9_]{3,100}", code) else {})}


def _review_summary(report: dict) -> dict:
    return {
        "status": report["aggregation"]["status"],
        "reviews": {
            role: {
                "status_counts": dict(Counter(row["status"] for row in rows)),
                "issues": [
                    {key: row[key] for key in ("check_id", "status", "reason", "findings", "source_ref", "protocol_errors")
                     if key in row}
                    for row in rows if row["status"] != "PASS"
                ],
            }
            for role, rows in report.get("independent_checks", {}).items()
        },
    }


def _load_release():
    from Api.m5_battery_contract import load_scenario
    from Api.m5_case_runtime import checksum
    from Api.m5_runtime_rules import load_runtime_rule_package
    from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE, BATTERY_V07_RUNTIME, build_release_artifacts
    from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, ROOT

    package = json.loads((BATTERY_V07_PACKAGE / "case-package.json").read_bytes())
    rules = load_runtime_rule_package(BATTERY_V07_RUNTIME, package["cases"],
                                      expected_case_package_version=package["version"])
    for row in package["cases"]:
        row["status"] = "FROZEN"
    bank, _ = build_release_artifacts(package, rules, usage_scope="assessment", package_dir=BATTERY_V07_PACKAGE)
    case = next(row for row in package["cases"] if row["case_id"] == CASE_ID)
    scenario = ROOT / BATTERY_V07_SCENARIO_PACKAGE
    return case, {"id": bank["id"], "version": bank["version"]}, scenario, load_scenario(case, scenario, pilot=True), checksum(case)


def _prepare(label: str, *, release: tuple, provider: dict, gateway) -> dict:
    from Api.assessment_start_readiness import functional_gate
    from Api.cycle_execution_manifest import (
        M5_BATTERY_PILOT_REVIEW_PACKAGES, M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE, ROOT,
    )
    from Api.m5_battery_profile import review
    from Api.m5_functional_generation_service import build_passport_snapshot, build_persistence_trace, prepare

    case, bank, scenario, design, case_checksum = release
    operation = f"spec02-v010:{label}:{uuid4()}"
    result = {"profile": label, "operation_id": operation, "stage": "profile_fit_and_work_task"}
    try:
        fit = review(PROFILES[label], [design], gateway, operation_id=operation)[CASE_ID]
        result["profile_fit"] = fit
        result["stage"] = "work_task"
        snapshot = build_passport_snapshot(
            case_version=case, profile=PROFILES[label], operation_id=operation, synthetic=True,
            case_version_checksum=case_checksum, selected_base_role="specialist_expert",
            as_package=ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES["9.0.0"],
            review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
            participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
            battery_scenario_package=scenario, battery_pilot=True, battery_profile_fit=fit,
            package_ref=bank, provider_contract=provider,
        )
        result.update(work_task=snapshot["work_task"], stage="prepare")
        prepared = prepare(snapshot, gateway)
        candidate = prepared.get("candidate_as")
        candidate = candidate if isinstance(candidate, dict) else {}
        result.update(
            assessment_situation_id=candidate.get("AssessmentSituationID"),
            candidate_checksum=prepared.get("candidate_checksum"),
            deterministic=prepared["deterministic_validation"],
            final_review=_review_summary(prepared["tester"]),
            materials={row["MaterialID"]: {"title": row["Название"], "excerpt": row["Текст"][:760]}
                       for row in candidate.get("Материалы", [])},
        )
        if repair := prepared.get("repair"):
            result["repair"] = {"outcome": repair["outcome"], "original_review": _review_summary(repair["original_tester"])}
        if not prepared["admitted_for_participant"]:
            return {**result, "status": "REJECTED"}
        result["stage"] = "admission_replay"
        functional_gate(build_persistence_trace(snapshot, prepared), operation_id=operation)
        return {**result, "status": "PASS"}
    except Exception as exc:
        return {**result, "status": "ERROR", "error": _failure(exc)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help="Protected TEST provider environment file")
    parser.add_argument("--output", type=Path, required=True, help="Local JSON receipt for synthetic inputs")
    parser.add_argument("--profile", action="append", choices=tuple(PROFILES), help="Defaults to both profiles")
    parser.add_argument("--preflight", action="store_true", help="Resolve versioned inputs without model calls")
    args = parser.parse_args()
    os.environ["DB_POOL_MIN_SIZE"] = "0"
    if args.env_file:
        from dotenv import dotenv_values

        values = dotenv_values(args.env_file)
        os.environ.update({key: str(values[key]) for key in PROVIDER_KEYS if values.get(key)})

    from Api.llm.deepseek_gateway import DeepSeekGateway
    from Api.llm.provider_contract import load_provider_contract

    class EvidenceGateway(DeepSeekGateway):
        work_task_responses = {}

        def chat_with_trace(self, messages, **kwargs):
            route = kwargs["routing_key"]
            print(f"START {route}", file=sys.stderr, flush=True)
            response = super().chat_with_trace(messages, **kwargs)
            if route.startswith("m5-work-task:"):
                self.work_task_responses[route.removeprefix("m5-work-task:")] = response.content
            print(f"DONE {route}", file=sys.stderr, flush=True)
            return response

    provider = load_provider_contract()
    release = _load_release()
    gateway = EvidenceGateway(base_url=provider["endpoint"].removesuffix("/chat/completions"), model=provider["model"])
    case, bank, _, design, case_checksum = release
    receipt = {"provider": {key: provider[key] for key in ("provider", "model", "version", "checksum")},
               "case_id": CASE_ID, "case_version": case["version"], "case_checksum": case_checksum,
               "passport": case["passport_source"], "bank": bank, "scenario": design["ref"], "runs": [], "status": "RUNNING"}
    if args.preflight:
        receipt["status"] = "PREFLIGHT_ONLY"
    elif not gateway.enabled:
        receipt["status"] = "PROVIDER_UNAVAILABLE"
    else:
        for label in args.profile or PROFILES:
            run = _prepare(label, release=release, provider=provider, gateway=gateway)
            if run.get("error", {}).get("code", "").startswith("M5_BATTERY_WORK_TASK_"):
                run["work_task_response"] = gateway.work_task_responses.get(run["operation_id"])
            receipt["runs"].append(run)
            args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        receipt["status"] = "PASS" if all(run["status"] == "PASS" for run in receipt["runs"]) else "INCOMPLETE"
    args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if receipt["status"] in {"PASS", "PREFLIGHT_ONLY"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
