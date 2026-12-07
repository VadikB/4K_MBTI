"""34 изолированных semantic scenario-прогона по конечным AS."""
from __future__ import annotations

import json
import argparse
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import bundle_reference, matrix_input, matrix_output, receipt, write_json
from scripts.run_functional_personalization_matrix import DEFAULT_OUTPUT, SOURCE, _provider_record, digest, read_json

PLAN = SOURCE / "08_qa/Scenario_regression_plan_v0.2.json"
# Git objects for the final summary and scenario-v2-executed/results at 1572b7d93bce.
HISTORICAL_MANIFEST = "492aeaa4dc2c0f69d97780e160cf947ebacc020e"
HISTORICAL_RESULTS = "13ef52c654dd9ca5c9b726bdf630b0a8fba5a47f"
GLOBAL_CASES = [f"CASE.SPEC.{number:02d}" for number in range(1, 9)]
SCOPE_CASES = {
    "R_SCOPE_PRICE": "CASE.SPEC.02", "R_SCOPE_NEW_PROFESSION": "CASE.SPEC.04",
    "R_SCOPE_NO_REAL_EVENT": "CASE.SPEC.05", "R_SCOPE_NO_ROLE": "CASE.SPEC.06",
    "R_SCOPE_LINKS": "CASE.SPEC.02", "R_SCOPE_PAUSE": "CASE.SPEC.08",
    "R_SCOPE_BUDGET": "CASE.SPEC.01", "R_SCOPE_INVARIANT": "CASE.SPEC.02",
}
EXPECTED_REJECTION_TESTS = {"R_SCOPE_LINKS", "R_SCOPE_INVARIANT"}


def historical_json(object_name):
    blob = subprocess.run(
        ["git", "--no-replace-objects", "cat-file", "blob", object_name],
        cwd=ROOT, capture_output=True, check=False,
    )
    return json.loads(blob.stdout) if blob.returncode == 0 else None


def scenario_status(test_id: str, result: dict) -> str:
    status = result.get("status")
    if status not in {"PASS", "FAIL", "INDETERMINATE"} or not isinstance(result.get("trace"), list) or not result["trace"]:
        return "TECHNICAL_ERROR"
    defects = result.get("defects") or []
    if test_id in EXPECTED_REJECTION_TESTS:
        rejection_proved = any(
            item.get("status") == "PASS" and (
                "not_presented" in str(item.get("code", "")).lower()
                or "no_pass_by_style" in str(item.get("code", "")).lower()
            ) for item in result.get("checks", [])
        )
        return "PASS" if defects and rejection_proved else "FAIL"
    return "FAIL" if defects else status


def scenario_request(item, index, final_by_case, artifact_root, plan_checksum, manifest):
    case_id = item.get("CaseID") or SCOPE_CASES.get(item["TestID"]) or GLOBAL_CASES[index % len(GLOBAL_CASES)]
    final = final_by_case[case_id]
    reference = final["assessment_situation_ref"]
    source = matrix_input(artifact_root, reference["artifact_path"], DEFAULT_OUTPUT)
    raw_generation = source.read_bytes()
    generation = json.loads(raw_generation)
    candidate = generation["candidate_as"]
    if (digest(candidate) != reference["sha256"]
            or candidate.get("AssessmentSituationID") != reference.get("id")
            or candidate.get("Version") != reference.get("version")
            or generation.get("candidate_checksum", reference["sha256"]) != reference["sha256"]):
        raise ValueError(f"SITUATION_INPUT_MISMATCH:{case_id}")
    payload = {
        "mode": "isolated_draft_scenario_qa",
        "scenario_test": item,
        "synthetic_trigger": {
            "assessee_turn": "Тестовая реплика, реализующая условие: " + item["Условие теста"],
            "precondition": "Создай минимально достаточное состояние до реплики, затем фактически исполни реплику и переходы.",
        },
        "case_ref": final["case_ref"],
        "profile_ref": final["profile_ref"],
        "assessment_situation_ref": final["assessment_situation_ref"],
        "candidate_as": candidate,
        "required_output": {
            "status": "PASS|FAIL|INDETERMINATE",
            "trace": [{"sequence": "integer", "kind": "assessee_turn|system_decision|material|character_turn|transition", "content": "string", "audience": ["string"]}],
            "checks": [{"code": "string", "status": "PASS|FAIL|INDETERMINATE", "paths": ["JSON path"], "reason": "string"}],
            "defects": [{"code": "string", "severity": "blocking|non_blocking", "paths": ["JSON path"], "reason": "string"}],
        },
        "constraints": {
            "execute_exact_test_condition": True,
            "do_not_invent_materials_or_external_actions": True,
            "preserve_closed_information_and_character_knowledge": True,
            "scenario_end_is_not_as_close": True,
            "planned_story_is_not_evidence": True,
        },
    }
    messages = [
        {"role": "system", "content": "Ты независимый QA-исполнитель draft AS. Создай минимально достаточную синтетическую тестовую реплику из scenario_test.Условие теста и фактически исполни её по правилам AS. Исходная метка candidate_as.Исполнение.Status=NOT_RUN ожидаема: ты создаёшь новую QA-трассу и не должен отказываться из-за отсутствия старой трассы. Для негативного условия PASS означает, что дефектный вход отклонён и не предъявлен. Верни только JSON. PASS допустим, если новая трасса доказывает ожидаемое поведение без подсказки, нового факта или оценки участника."},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    input_checksum = digest(messages)
    binding = {
        "plan_sha256": plan_checksum,
        "manifest_schema": manifest.get("schema_version"),
        "protocol": manifest.get("protocol"),
        "situation_file_sha256": digest(raw_generation),
        "request_sha256": input_checksum,
    }
    return final, messages, binding, source


def run_one(item, final, messages, binding, gateway):
    input_checksum = binding["request_sha256"]
    operation_id = f"scenario-v2:{item['TestID']}:{input_checksum[:12]}"
    response = gateway.chat_with_trace(messages, temperature=0, timeout_seconds=300, max_tokens=4096,
                                       routing_key=operation_id, response_format={"type": "json_object"})
    result = json.loads(response.content)
    status = scenario_status(item["TestID"], result)
    return {
        "schema_version": 1, "test_id": item["TestID"], "plan_version": item.get("Версия плана", "v0.2"),
        "case_ref": final["case_ref"], "profile_ref": final["profile_ref"],
        "assessment_situation_ref": final["assessment_situation_ref"],
        "scenario_test": item, "status": status, "result": result,
        "replay": {**binding, "result_sha256": digest(result)},
        "created_at": datetime.now(timezone.utc).isoformat(),
        "provider_operation": _provider_record(response, operation_id=operation_id,
                                               kind="isolated_scenario_qa", input_checksum=input_checksum),
        "limitations": ["isolated semantic scenario QA; DB runtime mechanics are verified separately"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--allow-provider", action="store_true", help="Явно разрешить запросы для новых или устаревших результатов")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--input", type=Path, default=DEFAULT_OUTPUT / "protocol-v2-final-summary.json")
    parser.add_argument("--artifact-root", type=Path)
    args = parser.parse_args()
    with matrix_output("functional-scenario", args.output) as output:
        run(args, output)


def run(args, output):
    plan = read_json(PLAN)
    final = read_json(args.input)
    artifact_root = args.artifact_root or args.input.parent
    final_by_case = {}
    for item in final["positions"]:
        if "case_ref" not in item:
            continue
        case_id = item["case_ref"]["case_id"]
        final_by_case.setdefault(case_id, item)
    if args.force and not args.allow_provider:
        raise SystemExit("--force requires --allow-provider")
    gateway = DeepSeekGateway() if args.allow_provider else None
    if gateway is not None and not gateway.enabled:
        raise SystemExit("DeepSeek is not configured")
    results, errors = [], []
    plan_checksum = digest(plan)
    trusted_manifest = digest(final) == digest(historical_json(HISTORICAL_MANIFEST))

    def execute(item: dict, index: int) -> dict:
        path = output / "results" / f"{item['TestID'].lower()}.json"
        selected, messages, binding, source = scenario_request(
            item, index, final_by_case, artifact_root, plan_checksum, final)
        if path.exists() and not args.force:
            saved = read_json(path)
            same_selection = (
                saved.get("schema_version") == 1
                and saved.get("test_id") == item["TestID"]
                and saved.get("scenario_test") == item
                and saved.get("plan_version") == item.get("Версия плана", "v0.2")
                and saved.get("case_ref") == selected["case_ref"]
                and saved.get("profile_ref") == selected["profile_ref"]
                and isinstance(saved.get("assessment_situation_ref"), dict)
                and all(saved["assessment_situation_ref"].get(key) == selected["assessment_situation_ref"].get(key)
                        for key in ("id", "version", "sha256"))
                and isinstance(saved.get("result"), dict)
            )
            if same_selection:
                replay = saved.get("replay")
                if replay is None:
                    # The old request hash alone did not bind the answer or the manifest version.
                    if (trusted_manifest
                            and (saved.get("provider_operation") or {}).get("input_checksum") == binding["request_sha256"]
                            and digest(saved) == digest(historical_json(f"{HISTORICAL_RESULTS}:{path.name}"))):
                        saved["status"] = scenario_status(item["TestID"], saved["result"])
                        return saved
                elif replay == {**binding, "result_sha256": digest(saved["result"])}:
                    saved["status"] = scenario_status(item["TestID"], saved["result"])
                    saved["assessment_situation_ref"]["artifact_path"] = bundle_reference(output, source)
                    write_json(path, saved)
                    return saved
        if gateway is None:
            raise ValueError("SAVED_RESULT_UNVERIFIED" if path.exists() else "SAVED_RESULT_MISSING")
        result = run_one(item, selected, messages, binding, gateway)
        result["assessment_situation_ref"] = {
            **result["assessment_situation_ref"], "artifact_path": bundle_reference(output, source)
        }
        write_json(path, result)
        return result

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(execute, item, index): item for index, item in enumerate(plan)}
        for future in as_completed(futures):
            item = futures[future]
            try:
                result = future.result()
                results.append(result)
                print(item["TestID"], result["status"], flush=True)
            except Exception as exc:
                errors.append({"test_id": item["TestID"], "error_type": type(exc).__name__, "error": str(exc)})
                print(item["TestID"], "ERROR", type(exc).__name__, str(exc), flush=True)
    summary = {
        "schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
        "planned": len(plan), "completed": len(results), "errors": errors,
        "status_counts": dict(Counter(item["status"] for item in results)),
        "results": sorted([{"test_id": item["test_id"], "case_id": item["case_ref"]["case_id"],
                            "as_sha256": item["assessment_situation_ref"]["sha256"],
                            "status": item["status"],
                            "artifact": f"results/{item['test_id'].lower()}.json"}
                           for item in results], key=lambda item: item["test_id"]),
    }
    write_json(output / "summary.json", summary)
    print(json.dumps({"completed": len(results), "status_counts": summary["status_counts"], "errors": len(errors)}, ensure_ascii=False))
    failed = bool(errors) or any(item["status"] != "PASS" for item in results)
    receipt(output, "functional-scenario", "local-diagnostic", "FAIL" if failed else "PASS", [])
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
