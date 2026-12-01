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
        checks = outcome["validation_errors"]
        if is_first and first and not {
            "FIRST_CASE_EVIDENCE_INVALID", "PRESENTATION_SCREENSHOT_MISSING", "PUBLISHED_RELEASE_EVIDENCE_INVALID",
        }.intersection(checks):
            run.stages = [first_stage(first)]
            run.assessment_answers = 0
        if outcome["result"] not in ("PASS", "PASS TECH"):
            return run
    if not is_first:
        errors = validate_completion(directory, run=raw, first_case=first, completion=saved,
                                     cleanup=read_receipt(directory, "cleanup"), process_exit=exit_code)
        if errors:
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
