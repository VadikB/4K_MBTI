"""Publish an allowlisted journal entry from an existing owned browser run."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from Api.platform_checks import CheckError, CheckJournal, CheckRun, PathBudget, Release, Stage, save_file
from scripts.assessment_first_case import summarize_runs
from tests.assessment_completion_evidence import validate_completion
from tests.path_start_release_source import load_release_receipt


def read_receipt(directory: Path, name: str) -> dict:
    path = directory / (name + ".json")
    try:
        if path.is_symlink() or path.stat().st_size > 2_000_000:
            return {}
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def register_source(journal: CheckJournal, path: Path, digest: str, version: str) -> Release:
    _, checked = load_release_receipt(path=path, sha256=digest, version=version)
    release = Release(**checked["program"], source_sha256=digest)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != release.source_sha256:
        raise ValueError("RELEASE_RECEIPT_SHA256_MISMATCH")
    save_file(journal.sources / f"{digest}.json", data)
    save_file(journal.sources / f"{digest}.ref.json", release.model_dump_json().encode())
    return release


def cleanup_status(directory: Path, run_id: str) -> str:
    saved = read_receipt(directory, "cleanup")
    if (saved.get("run_id") == run_id and saved.get("database") == "product4k_pytest_" + run_id
            and all(saved.get(key) is True for key in ("owner_verified", "database_absent", "state_absent"))
            and not (directory / "cleanup-error.json").exists()):
        return "verified"
    if directory.exists():
        return "needs_review"
    return "unknown"


def browser_process_exit(directory: Path, report: Path | None, run_id: str) -> int | None:
    if report is None:
        value = read_receipt(directory, "process-result")
        code = value.get("exit_code")
        return code if value.get("run_id") == run_id and type(code) is int else None
    content = json.loads(report.read_bytes())
    if content.get("stats", {}).get("unexpected") != 0:
        return None
    receipt = read_receipt(directory, "execution-contour-receipt")
    if not receipt or receipt.get("run_id") != run_id:
        return None

    def passed(suites):
        for suite in suites:
            for spec in suite.get("specs", []):
                for test in spec.get("tests", []):
                    for result in test.get("results", []):
                        if result.get("status") != "passed":
                            continue
                        for artifact in result.get("attachments", []):
                            if artifact.get("name") == "execution-contour-receipt" and artifact.get("body"):
                                if json.loads(base64.b64decode(artifact["body"])) == receipt:
                                    return True
            if passed(suite.get("suites", [])):
                return True
        return False

    return 0 if passed(content.get("suites", [])) else None


def first_stage(receipt: dict) -> Stage:
    return Stage(stage="first_case_started", cycle_id=receipt["cycle"]["cycle_id"],
                 assessment_situation_id=receipt["assessment_situation"]["assessment_situation_id"],
                 session_id=receipt["sessions"][0]["session_id"])


def check_progress(directory: Path, run_id: str) -> list[Stage]:
    run = read_receipt(directory, "run")
    progress = read_receipt(directory, "execution-progress")
    records = progress.get("stages")
    if (run.get("run_id") != run_id or run.get("profile") != "assessment-execution-contour/2"
            or progress.get("run_id") != run_id or not isinstance(records, list)
            or not 1 <= len(records) <= 32):
        return []
    initial = read_receipt(directory, "first-case-receipt")
    try:
        stages = [Stage.model_validate(item) for item in records]
        cycle_id = initial["cycle"]["cycle_id"]
        initial_as = initial["assessment_situation"]["assessment_situation_id"]
    except (ValueError, KeyError, TypeError):
        return []
    if (type(initial.get("assessment_answers")) is not int or initial["assessment_answers"] != 0
            or any(str(stage.cycle_id) != cycle_id for stage in stages)
            or stages[0].stage != "first_case_started" or records[0].get("status") != "milestone"
            or stages[0].assessment_situation_id is None or str(stages[0].assessment_situation_id) != initial_as):
        return []
    receipt = read_receipt(directory, "execution-contour-receipt")
    export = read_receipt(directory, "terminal-execution-export")
    if any(item and (item.get("run_id") != run_id or item.get("cycle_id") != cycle_id)
           for item in (receipt, export)):
        return []

    # A checkpoint can prove execution up to collection closure. The terminal
    # validator separately verifies Results and opening the personal Report.
    if stages[-1].stage == "report_opened":
        stages.pop()
    collection_close = stages.pop() if stages[-1].stage == "collection_closed" else None
    closed_situations = stages[1:]
    situation_ids = [stage.assessment_situation_id for stage in closed_situations]
    if (len(set(situation_ids)) != len(situation_ids)
            or (situation_ids and situation_ids[0] != stages[0].assessment_situation_id)
            or any(stage.stage != "assessment_situation_closed" or not stage.assessment_situation_id
                   or not stage.session_id or record.get("status") != "completed"
                   or type(record.get("position")) is not int or record["position"] != position
                   or record.get("close_status") not in ("closed", "terminated")
                   for position, (stage, record) in enumerate(zip(closed_situations, records[1:]), 1))):
        return []
    if export:
        situations = export.get("situations")
        if not isinstance(situations, list):
            return []
        by_id = {item["assessment_situation_id"]: item for item in situations if isinstance(item, dict)
                 and isinstance(item.get("assessment_situation_id"), str)}
        for stage, record in zip(closed_situations, records[1:]):
            readback = by_id.get(str(stage.assessment_situation_id), {})
            if (readback.get("session_id") != str(stage.session_id)
                    or readback.get("status") != record["close_status"]):
                return []
    if collection_close and closed_situations:
        record = records[len(stages)]
        export_c46 = export.get("c46")
        if (record.get("status") == "completed" and collection_close.c46_revision_id
                and isinstance(export_c46, dict) and export_c46.get("id") == str(collection_close.c46_revision_id)
                and export.get("collection_status") in ("collection_closed", "calculation_pending", "calculated")
                and record.get("close_reason") and export.get("close_reason") == record["close_reason"]
                and record.get("closed_at") and export.get("collection_closed_at") == record["closed_at"]):
            stages.append(collection_close)
    return stages


def project_evidence(journal: CheckJournal, directory: Path, *, playwright_report=None) -> CheckRun:
    raw = read_receipt(directory, "run")
    run_id = raw["run_id"]
    contract = raw["profile"]
    if contract not in ("assessment-first-case/1.1", "assessment-execution-contour/2"):
        raise ValueError("CHECK_RUN_PROFILE_UNSUPPORTED")
    is_first = contract == "assessment-first-case/1.1"
    controlled = raw.get("provider_transport") == "controlled_fixture"
    if not controlled and not (raw.get("provider_transport") == "deepseek"
                               or raw.get("provider_mode") == "real"):
        raise ValueError("CHECK_RUN_PROVIDER_UNKNOWN")
    first = read_receipt(directory, "first-case-receipt")
    run = CheckRun(
        run_id=run_id, profile="first" if is_first else "assessment", status="incomplete",
        execution_contract=contract, mode="controlled" if controlled else "real-provider",
        code_sha=(raw.get("code") or {}).get("sha"),
        started_at=raw.get("started_at") or (first.get("cycle") or {}).get("started_at"),
        cleanup=cleanup_status(directory, run_id),
        reason="RECEIPT_INCOMPLETE",
    )
    saved = read_receipt(directory, "completion")
    if saved.get("run_id") == run_id:
        run.finished_at = datetime.fromtimestamp((directory / "completion.json").stat().st_mtime, timezone.utc)
    budget = read_receipt(directory, "path-action-budget")
    if budget.get("run_id") == run_id and budget.get("contract") == "path-action-budget/1":
        try:
            run.path_budget = PathBudget(actions_used=budget["used"]["actions"], actions_limit=budget["limits"]["actions"],
                                         visuals_used=budget["used"]["visuals"], visuals_limit=budget["limits"]["visuals"])
        except (ValueError, KeyError, TypeError):
            pass
    exit_code = browser_process_exit(directory, playwright_report, run_id)
    publication = raw.get("published_release_ref")
    if publication:
        try:
            run.release = register_source(journal, directory / "published-release-source.json",
                                          publication["sha256"], publication["program"]["version"])
            if not run.release.matches(publication["program"]):
                raise ValueError("CHECK_RELEASE_REFERENCE_MISMATCH")
        except (ValueError, KeyError, TypeError):
            run.reason = "SOURCE_RECEIPT_UNVERIFIED"
            return run
    if is_first or publication:
        # This is the existing PATH29 validator, including admission, browser DOM,
        # saved start, zero answers, budgets and source-to-runtime provenance.
        summary = summarize_runs(directory.parent, exit_code, controlled_provider=controlled)
        outcome = next(item for item in summary["runs"] if item["evidence_directory"] == str(directory))
        if is_first:
            answers = first.get("assessment_answers")
            if outcome.get("first_case_verified") is not True or type(answers) is not int or answers != 0:
                return run
            try:
                run.stages = [first_stage(first)]
            except (ValueError, KeyError, TypeError, IndexError):
                return run
            run.assessment_answers = answers
        if outcome["result"] not in ("PASS", "PASS TECH"):
            return run
    if not is_first:
        errors = validate_completion(directory, run=raw, first_case=first, completion=saved,
                                     cleanup=read_receipt(directory, "cleanup"), process_exit=exit_code)
        if errors:
            if not publication:
                run.stages = check_progress(directory, run_id)
            return run
        execution = read_receipt(directory, "execution-contour-receipt")
        run.stages = [Stage.model_validate(stage) for stage in execution["stages"]]
        final = run.stages[-1]
        run.stages.insert(-1, Stage(stage="results_ready", cycle_id=final.cycle_id,
                                    results_revision_id=final.results_revision_id))
    if exit_code == 0 and run.cleanup == "verified" and run.finished_at:
        run.status, run.reason = "succeeded", None
    return CheckRun.model_validate(run.model_dump(mode="json"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--playwright-report", type=Path)
    args = parser.parse_args()
    journal = CheckJournal(args.journal.resolve())
    journal.initialize()
    run = project_evidence(journal, args.evidence.resolve(), playwright_report=args.playwright_report)
    with journal.lock():
        try:
            previous = journal.get(run.run_id)
        except CheckError as error:
            if error.status != 404:
                raise
        else:
            if previous != run:
                parser.error("CHECK_RUN_ALREADY_EXISTS")
        journal.put(run)
    print(run.model_dump_json())


if __name__ == "__main__":
    main()
