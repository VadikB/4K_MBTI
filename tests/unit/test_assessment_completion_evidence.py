import hashlib
import json
from uuid import uuid4

import pytest

from Api.platform_checks import CheckJournal, CheckRun
from scripts.platform_check_evidence import project_evidence
from scripts.platform_check_executor import save_result
from tests.assessment_completion_evidence import validate_completion


def write(path, value):
    path.write_text(json.dumps(value))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def evidence(tmp_path, *, bound=False):
    run_id = uuid4().hex
    cycle_id, as_id, second_as_id, session_id, c46_id, report_id, results_id = (str(uuid4()) for _ in range(7))
    run = {"run_id": run_id, "database": "product4k_pytest_" + run_id,
           "profile": "assessment-execution-contour/2", "code": {"sha": "a" * 40,
           "branch": "codex/exec-contour-fix-01", "files": {
               "tests/assessment_completion_evidence.py": "a" * 64,
               "tests/assessment_execution_export.py": "b" * 64}},
           "provider_transport": "controlled_fixture", "started_at": "2026-11-10T09:00:00Z"}
    first = {"cycle": {"cycle_id": cycle_id},
             "sessions": [{"session_id": session_id}],
             "assessment_situation": {"assessment_situation_id": as_id},
             "assessment_answers": 0}
    screenshot = tmp_path / "available-report.png"
    screenshot.write_bytes(b"synthetic png evidence")
    if bound:
        first["run_id"] = run_id
    first_hash = write(tmp_path / "first-case-receipt.json", first)
    if bound:
        run["first_case_receipt"] = {"file": "first-case-receipt.json", "sha256": first_hash, "cycle_id": cycle_id}
    export = {"run_id": run_id, "cycle_id": cycle_id, "owner_user_id": 1,
              "collection_status": "calculated", "close_reason": "route_completed",
              "collection_closed_at": "2026-11-10T10:00:00Z", "c46": {"id": c46_id},
              "situations": [{"assessment_situation_id": as_id, "session_id": session_id, "status": "closed",
                              "final_handoff_id": "handoff-1", "assessee_turns": 1,
                              "finalization_status": "queued", "interim_handoffs": 1, "c54_receipts": 1}],
              "pipeline": {"status": "ready", "latest_report_id": report_id,
                           "latest_results_revision_id": results_id},
              "results": {"id": results_id, "c46_revision_id": c46_id},
              "report": {"id": report_id, "status": "ready", "audience": "assessee",
                         "revision_no": 1, "created_by": 1, "result_revision_id": results_id}}
    export["situations"].append({**export["situations"][0], "assessment_situation_id": second_as_id})
    export_hash = write(tmp_path / "terminal-execution-export.json", export)
    receipt = {
        "contract": "assessment-execution-contour/2", "run_id": run_id,
        "cycle_id": cycle_id, "initial_assessment_situation_id": as_id,
        "report_id": report_id, "results_revision_id": results_id, "report_opened": True,
        "situation_count": 2,
        "first_case_receipt": {"file": "first-case-receipt.json", "sha256": first_hash,
                               "assessment_answers": 0},
        "terminal_export": {"file": "terminal-execution-export.json", "sha256": export_hash},
        "stages": [
            {"stage": "first_case_started", "status": "milestone", "cycle_id": cycle_id,
             "assessment_situation_id": as_id},
            {"stage": "assessment_situation_closed", "status": "completed", "position": 1,
             "cycle_id": cycle_id, "session_id": session_id, "assessment_situation_id": as_id, "close_status": "closed",
             "final_handoff_id": "handoff-1", "finalization_status": "queued",
             "assessee_turns_before": 0, "assessee_turns": 1,
             "interim_handoffs": 1, "c54_receipts": 1},
            {"stage": "collection_closed", "status": "completed", "cycle_id": cycle_id,
             "close_reason": "route_completed", "closed_at": "2026-11-10T10:00:00Z",
             "c46_revision_id": c46_id},
            {"stage": "report_opened", "status": "completed", "cycle_id": cycle_id,
             "report_id": report_id, "results_revision_id": results_id, "report_revision_no": 1,
             "owner_user_id": 1, "screenshot": screenshot.name,
             "screenshot_sha256": hashlib.sha256(screenshot.read_bytes()).hexdigest()},
        ],
    }
    receipt["stages"].insert(2, {**receipt["stages"][1], "position": 2, "assessment_situation_id": second_as_id})
    digest = write(tmp_path / "execution-contour-receipt.json", receipt)
    completion = {"run_id": run_id, "status": "completed", "exit_code": 0,
                  "receipt_file": "execution-contour-receipt.json", "receipt_sha256": digest}
    cleanup = {"run_id": run_id, "database": run["database"], "owner_verified": True,
               "database_absent": True, "state_absent": True}
    return run, first, completion, cleanup, receipt


def test_completion_evidence_accepts_terminal_chain(tmp_path):
    run, first, completion, cleanup, _ = evidence(tmp_path)
    assert validate_completion(tmp_path, run=run, first_case=first,
                               completion=completion, cleanup=cleanup, process_exit=0) == []


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("checkpoint", [
    "matching", "foreign_run", "foreign_cycle", "foreign_situation", "foreign_session", "foreign_export", "missing_export",
])
def test_import_without_cleanup_keeps_only_owned_checkpoints(tmp_path, bound, checkpoint):
    run, first, completion, cleanup, receipt = evidence(tmp_path, bound=bound)
    run_id, cycle_id = run["run_id"], first["cycle"]["cycle_id"]
    for name, value in (("run", run), ("completion", completion), ("cleanup", cleanup),
                        ("process-result", {"run_id": run_id, "exit_code": 0})):
        write(tmp_path / f"{name}.json", value)
    progress = {"run_id": run_id, "stages": receipt["stages"]}
    if checkpoint == "foreign_run":
        progress["run_id"] = uuid4().hex
    elif checkpoint == "foreign_cycle":
        foreign_cycle = str(uuid4())
        for stage in progress["stages"]:
            stage["cycle_id"] = foreign_cycle
    elif checkpoint in ("foreign_situation", "foreign_session"):
        field = "assessment_situation_id" if checkpoint == "foreign_situation" else "session_id"
        progress["stages"][2][field] = str(uuid4())
    write(tmp_path / "execution-progress.json", progress)

    journal = CheckJournal(tmp_path / "journal")
    confirmed = project_evidence(journal, tmp_path)
    assert confirmed.status == "succeeded"
    assert confirmed.stages[-1].stage == "report_opened"

    (tmp_path / "cleanup.json").unlink()
    export_path = tmp_path / "terminal-execution-export.json"
    if checkpoint == "foreign_export":
        export = json.loads(export_path.read_text())
        export["cycle_id"] = str(uuid4())
        write(export_path, export)
    elif checkpoint == "missing_export":
        export_path.unlink()
    partial = project_evidence(journal, tmp_path)
    assert partial.status == "incomplete"
    assert partial.cleanup == "needs_review"
    assert {str(stage.cycle_id) for stage in partial.stages} <= {cycle_id}
    expected = ["first_case_started", "assessment_situation_closed", "assessment_situation_closed"]
    if checkpoint == "matching":
        expected.append("collection_closed")
    if checkpoint.startswith("foreign"):
        expected = []
    assert [stage.stage for stage in partial.stages] == expected


@pytest.mark.parametrize('bound', [False, True])
@pytest.mark.parametrize('mutation', ['live', 'completion_hash', 'terminal_hash', 'foreign_first_receipt'])
def test_neutral_progress_requires_a_bound_first_case(tmp_path, bound, mutation):
    run, first, completion, _, receipt = evidence(tmp_path, bound=bound)
    write(tmp_path / 'run.json', run)
    write(tmp_path / 'execution-progress.json', {'run_id': run['run_id'], 'stages': receipt['stages']})
    if mutation == 'live':
        (tmp_path / 'execution-contour-receipt.json').unlink()
        (tmp_path / 'terminal-execution-export.json').unlink()
    else:
        if mutation == 'completion_hash':
            completion['receipt_sha256'] = '0' * 64
        elif mutation == 'terminal_hash':
            receipt['first_case_receipt']['sha256'] = '0' * 64
            completion['receipt_sha256'] = write(tmp_path / 'execution-contour-receipt.json', receipt)
        elif mutation == 'foreign_first_receipt':
            first['run_id'] = uuid4().hex
            receipt['first_case_receipt']['sha256'] = write(tmp_path / 'first-case-receipt.json', first)
            completion['receipt_sha256'] = write(tmp_path / 'execution-contour-receipt.json', receipt)
        write(tmp_path / 'completion.json', completion)
    projected = project_evidence(CheckJournal(tmp_path / 'journal'), tmp_path)
    assert projected.status == 'incomplete'
    assert [stage.stage for stage in projected.stages] == (
        ['first_case_started', 'assessment_situation_closed', 'assessment_situation_closed']
        if bound and mutation == 'live' else [])


def test_executor_replaces_live_progress_if_final_binding_is_invalid(tmp_path):
    run, _, completion, _, receipt = evidence(tmp_path, bound=True)
    write(tmp_path / 'run.json', run)
    write(tmp_path / 'execution-progress.json', {'run_id': run['run_id'], 'stages': receipt['stages']})
    journal = CheckJournal(tmp_path / 'journal')
    journal.initialize()
    projected = project_evidence(journal, tmp_path)
    assert projected.stages
    queued = CheckRun(run_id=run['run_id'], profile='assessment', status='running', stages=projected.stages)
    journal.put(queued)
    completion['run_id'] = uuid4().hex
    write(tmp_path / 'completion.json', completion)

    save_result(journal, queued, tmp_path, {'returncode': 0})

    saved = journal.get(run['run_id'])
    assert saved.status == 'incomplete'
    assert saved.stages == []


@pytest.mark.parametrize("mutation,expected", [
    ("foreign_run", "COMPOSITE_RUN_MISMATCH"),
    ("foreign_cycle", "COMPOSITE_CONTEXT_MISMATCH"),
    ("missing_stage", "COMPOSITE_STAGE_CHAIN_INVALID"),
    ("report_not_opened", "REPORT_OPEN_NOT_PROVEN"),
    ("cleanup_failed", "CLEANUP_NOT_VERIFIED"),
    ("process_failed", "PROCESS_EXIT_NOT_ZERO"),
    ("report_before_close", "COMPOSITE_STAGE_CHAIN_INVALID"),
    ("failed_close", "AS_CLOSE_STAGE_INVALID"),
    ("foreign_as", "TERMINAL_AS_READBACK_MISMATCH"),
    ("missing_as", "AS_CLOSE_STAGE_INVALID"),
    ("wrong_first_case_hash", "FIRST_CASE_LINK_INVALID"),
    ("zero_situations", "COMPOSITE_STAGE_CHAIN_INVALID"),
    ("foreign_export", "TERMINAL_COLLECTION_MISMATCH"),
    ("non_object_stage", "COMPOSITE_STAGE_CHAIN_INVALID"),
])
def test_completion_evidence_fails_closed(tmp_path, mutation, expected):
    run, first, completion, cleanup, receipt = evidence(tmp_path)
    process_exit = 0
    if mutation == "foreign_run": receipt["run_id"] = "other"
    elif mutation == "foreign_cycle": receipt["cycle_id"] = "other"
    elif mutation == "missing_stage": receipt["stages"] = receipt["stages"][:1]
    elif mutation == "report_not_opened": receipt["report_opened"] = False
    elif mutation == "cleanup_failed": cleanup["database_absent"] = False
    elif mutation == "process_failed": process_exit = 1
    elif mutation == "report_before_close": receipt["stages"][1], receipt["stages"][-1] = receipt["stages"][-1], receipt["stages"][1]
    elif mutation == "failed_close": receipt["stages"][1]["status"] = "failed"
    elif mutation == "foreign_as": receipt["stages"][1]["assessment_situation_id"] = "foreign-as"
    elif mutation == "missing_as": receipt["stages"][1].pop("assessment_situation_id")
    elif mutation == "wrong_first_case_hash": receipt["first_case_receipt"]["sha256"] = "0" * 64
    elif mutation == "zero_situations": receipt["situation_count"] = 0
    elif mutation == "foreign_export":
        exported = json.loads((tmp_path / "terminal-execution-export.json").read_text())
        exported["cycle_id"] = "foreign-cycle"
        receipt["terminal_export"]["sha256"] = write(tmp_path / "terminal-execution-export.json", exported)
    elif mutation == "non_object_stage": receipt["stages"][0] = "first_case_started"
    if mutation not in {"cleanup_failed", "process_failed"}:
        completion["receipt_sha256"] = write(tmp_path / "execution-contour-receipt.json", receipt)
    errors = validate_completion(tmp_path, run=run, first_case=first,
                                 completion=completion, cleanup=cleanup, process_exit=process_exit)
    assert expected in errors


def test_completion_evidence_rejects_tampered_receipt_and_failure_artifact(tmp_path):
    run, first, completion, cleanup, receipt = evidence(tmp_path)
    receipt["report_id"] = "tampered"
    write(tmp_path / "execution-contour-receipt.json", receipt)
    (tmp_path / "cleanup-deferred.json").write_text("{}")
    errors = validate_completion(tmp_path, run=run, first_case=first,
                                 completion=completion, cleanup=cleanup, process_exit=0)
    assert "COMPLETION_RECEIPT_INVALID" not in errors
    assert "COMPOSITE_COMPLETION_INVALID" in errors
    assert "FAILURE_ARTIFACT:cleanup-deferred" in errors
