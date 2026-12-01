"""Optional local executor for the two controlled, owned assessment profiles."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import psycopg

from Api.platform_checks import (
    ASSESSMENT_LIMITS, FIRST_LIMITS, CheckJournal, CheckRun, Executor, Stage, now, save_file,
)
from scripts.assessment_first_case import ROOT, browser_environment, code_identity, preflight
from scripts.owned_process import OwnedProcess, run_bounded
from scripts.platform_check_evidence import cleanup_status, project_evidence, read_receipt, register_source
from scripts.test_stand import admin_params
from tests.path_start_release_source import load_release_receipt

EXECUTION_TEST = "EXEC-CONTOUR technical profile continues one owned Cycle to an opened Report"
LIMIT_STOPS = {"RUN_DEADLINE_EXCEEDED", "RUN_NO_PROGRESS_EXCEEDED", "PATH_BUDGET_EXCEEDED",
               "DRIVER_RUN_STEP_LIMIT", "DRIVER_AS_STEP_LIMIT"}


def claim(journal: CheckJournal) -> CheckRun | None:
    with journal.lock():
        queued = next((run for run in reversed(journal.list()) if run.status == "queued"), None)
        if queued:
            queued.status, queued.started_at = "running", now()
            journal.put(queued)
        return queued


def check_progress(directory: Path, run_id: str) -> list[Stage]:
    progress = read_receipt(directory, "execution-progress")
    if progress.get("run_id") != run_id or not isinstance(progress.get("stages"), list):
        return []
    try:
        stages = [Stage.model_validate(item) for item in progress["stages"]]
    except ValueError:
        return []
    if not stages or stages[0].stage != "first_case_started" or len({stage.cycle_id for stage in stages}) != 1:
        return []
    # A saved checkpoint can confirm up to collection closure. A Report claim
    # needs the validated terminal receipt, export and browser screenshot.
    return [stage for stage in stages if stage.stage in
            {"first_case_started", "assessment_situation_closed", "collection_closed"}]


def settle_stop(directory, run, env):
    """Verify absence even when the process stopped before writing cleanup.json."""
    state = directory / "state.json"
    if run.profile == "assessment" and state.exists() and not (directory / "start-attempt.json").exists():
        # This marker is persisted before the first start attempt. The standard
        # destroy command independently checks the owned DB and uses no FORCE.
        with (directory / "stop-cleanup.log").open("wb") as log:
            subprocess.run([sys.executable, "scripts/test_stand.py", "destroy", "--state", str(state)],
                           cwd=ROOT, env=env, stdout=log, stderr=log, timeout=15, check=False)
    if state.exists() or cleanup_status(directory, run.run_id) == "verified":
        return "needs_review" if state.exists() else "verified"
    with psycopg.connect(**admin_params(env.get("STAND_ADMIN_URL")), autocommit=True) as connection:
        exists = connection.execute("SELECT 1 FROM pg_database WHERE datname=%s",
                                    ("product4k_pytest_" + run.run_id,)).fetchone()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    save_file(directory / "stop-cleanup.json", json.dumps({
        "run_id": run.run_id, "database_absent": exists is None, "state_absent": True,
    }).encode())
    return "needs_review" if exists else "absent"


def save_result(journal, run, directory, outcome):
    try:
        projected = project_evidence(journal, directory)
    except (OSError, KeyError, TypeError, ValueError, StopIteration):
        projected = None
    cleaned = outcome.get("cleanup") or cleanup_status(directory, run.run_id)
    if outcome.get("not_started"):
        cleaned = "not_needed"
    reason = outcome.get("reason")
    budget = read_receipt(directory, "path-action-budget")
    if not reason and budget.get("run_id") == run.run_id and budget.get("status") == "exceeded":
        reason = "PATH_BUDGET_EXCEEDED"
    driver = read_receipt(directory, "driver-stop")
    if not reason and driver.get("run_id") == run.run_id and driver.get("reason") in LIMIT_STOPS:
        reason = driver["reason"]
    with journal.lock():
        current = journal.get(run.run_id)
        current.finished_at = now()
        current.cleanup = cleaned
        if projected and (projected.run_id, projected.profile, projected.release) == (
                current.run_id, current.profile, current.release):
            if projected.stages:
                current.stages = projected.stages
            current.assessment_answers = projected.assessment_answers
            current.path_budget = projected.path_budget
            current.execution_contract = projected.execution_contract
            current.code_sha = projected.code_sha
            current.finished_at = projected.finished_at or current.finished_at
            if not outcome.get("cleanup"):
                current.cleanup = projected.cleanup
            if projected.status == "succeeded":
                current.status, current.reason = "succeeded", None
                journal.put(current)
                return
        if reason in LIMIT_STOPS or reason == "OPERATOR_STOP":
            current.status, current.reason = "stopped", reason
        elif outcome.get("returncode") and not reason:
            current.status, current.reason = "failed", "RUN_FAILED"
        else:
            current.status, current.reason = "incomplete", reason or "RECEIPT_INCOMPLETE"
        journal.put(current)


def execute(journal, work, port, first_release, run, heartbeat, shutting_down):
    job = work / run.run_id
    raw = job / "evidence"
    evidence = raw / run.run_id if run.profile == "first" else raw
    job.mkdir(mode=0o700)
    if run.profile == "first" and (run.release != first_release or not first_release
                                   or not journal.source_verified(first_release)):
        save_result(journal, run, evidence, {"reason": "SOURCE_RECEIPT_UNVERIFIED", "not_started": True})
        return
    raw.mkdir(mode=0o700)
    env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR", "SYSTEMROOT", "STAND_ADMIN_URL")
           if key in os.environ}
    env.update(DB_POOL_MIN_SIZE="0", PYTHON_DOTENV_DISABLED="1", BROWSER_PYTHON=sys.executable,
               P4K_PORT=str(port), P4K_PLATFORM_CHECK_RUN_ID=run.run_id)
    identity = code_identity()
    playwright = str(ROOT / "node_modules/.bin/playwright")
    limits = FIRST_LIMITS if run.profile == "first" else ASSESSMENT_LIMITS
    if run.profile == "first":
        source = journal.sources / f"{first_release.source_sha256}.json"
        _, reference = load_release_receipt(path=source, sha256=first_release.source_sha256,
                                            version=first_release.version)
        env.update(P4K_PROGRAM_SOURCE="published-pilot", P4K_PUBLISHED_RELEASE_REF=json.dumps(reference))
        env = browser_environment(env, python_path=sys.executable, directory=raw, port=port,
                                  identity=identity, controlled=True, bounded=True,
                                  actions=limits["actions"], visuals=limits["visuals"])
        command = [playwright, "test", "tests/browser/path29-participant.spec.mjs"]
    else:
        env["P4K_PLATFORM_CHECK_EVIDENCE"] = str(raw)
        command = [playwright, "test", "tests/browser/runtime.spec.mjs", "-g", EXECUTION_TEST]
    command += ["--workers=1", "--reporter=line", "--output", str(job / "browser-output")]
    last_check = 0.0
    with journal.lock():
        current = journal.get(run.run_id)
        current.code_sha = identity["sha"]
        current.execution_contract = ("assessment-first-case/1.1" if run.profile == "first"
                                      else "assessment-execution-contour/2")
        journal.put(current)

    def observe():
        nonlocal last_check
        if shutting_down.is_set():
            return "EXECUTOR_INTERRUPTED"
        tick = time.monotonic()
        if tick - last_check < 0.25:
            return None
        last_check = tick
        heartbeat()
        with journal.lock():
            current = journal.get(run.run_id)
            if current.status == "stopping":
                return "OPERATOR_STOP"
            stages = check_progress(evidence, run.run_id)
            if len(stages) > len(current.stages):
                current.stages = stages
                journal.put(current)
        return None

    reason = observe()
    if reason:
        save_result(journal, run, evidence, {"reason": reason, "not_started": True})
        return
    with (job / "runner.log").open("wb") as log:
        outcome = run_bounded(
            command, registry=job / "process-owner.json", deadline_seconds=limits["deadline_seconds"],
            no_progress_seconds=limits["no_progress_seconds"], progress_file=evidence / "driver-progress.json",
            observe=observe, cwd=ROOT, env=env, stdout=log, stderr=log,
        )
    if evidence.is_dir():
        save_file(evidence / "process-result.json",
                  json.dumps({"run_id": run.run_id, "exit_code": outcome["returncode"]}).encode())
    if outcome["reason"] == "OPERATOR_STOP":
        try:
            outcome["cleanup"] = settle_stop(evidence, run, env)
        except (OSError, ValueError, psycopg.Error, subprocess.SubprocessError):
            outcome["cleanup"] = "needs_review"
    save_result(journal, run, evidence, outcome)


def serve(journal, work, port, first_release):
    shutdown = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: shutdown.set())
    with journal.lock("executor", nonblocking=True):
        for run in journal.list():
            if run.status in {"running", "stopping"}:
                job = work / run.run_id
                OwnedProcess(job / "process-owner.json").recover()
                rendered = job / "evidence"
                if run.profile == "first":
                    rendered /= run.run_id
                save_result(journal, run, rendered, {"reason": "EXECUTOR_INTERRUPTED"})
        if preflight(port, sys.executable, verify_machine=True, controlled_provider=True)["status"] != "READY":
            raise RuntimeError("CHECK_EXECUTOR_PREFLIGHT_BLOCKED")
        last_heartbeat = 0.0

        def heartbeat():
            nonlocal last_heartbeat
            current = time.monotonic()
            if current - last_heartbeat >= 2:
                active = Executor(checked_at=now(), assessment=True, first_release=first_release)
                save_file(journal.root / "executor.json", active.model_dump_json().encode())
                last_heartbeat = current

        try:
            while not shutdown.is_set():
                heartbeat()
                run = claim(journal)
                if run:
                    try:
                        execute(journal, work, port, first_release, run, heartbeat, shutdown)
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        job = work / run.run_id
                        OwnedProcess(job / "process-owner.json").recover()
                        directory = job / "evidence"
                        if run.profile == "first":
                            directory /= run.run_id
                        save_result(journal, run, directory, {"reason": "EXECUTOR_INTERRUPTED"})
                        print("CHECK_EXECUTOR_RUN_ERROR", run.run_id, type(error).__name__, file=sys.stderr, flush=True)
                else:
                    shutdown.wait(0.25)
        finally:
            (journal.root / "executor.json").unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18861)
    parser.add_argument("--program-receipt", type=Path)
    parser.add_argument("--program-receipt-sha256")
    parser.add_argument("--program-version")
    args = parser.parse_args()
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["DB_POOL_MIN_SIZE"] = "0"
    os.umask(0o077)
    journal, work = CheckJournal(args.journal.resolve()), args.work_dir.resolve()
    if work.is_relative_to(journal.root) or journal.root.is_relative_to(work):
        parser.error("CHECK_WORK_DIR_MUST_BE_SEPARATE_FROM_JOURNAL")
    journal.initialize()
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    selectors = (args.program_receipt, args.program_receipt_sha256, args.program_version)
    if any(selectors) and not all(selectors):
        parser.error("CHECK_FIRST_SOURCE_REQUIRES_PATH_HASH_AND_VERSION")
    first_release = register_source(journal, *selectors) if all(selectors) else None
    serve(journal, work, args.port, first_release)


if __name__ == "__main__":
    main()
