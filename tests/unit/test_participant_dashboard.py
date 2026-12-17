import pytest

from Api.assessment.results import cabinet_outcome
from Api.routes import _assessment_card


def closed_card(outcome_state, *, report_status=None, outcomes=(), failure_stage=None):
    published = outcome_state == "ready"
    outcome = cabinet_outcome({
        "outcome_state": outcome_state, "report_status": report_status, "outcomes": outcomes,
        "failure_stage": failure_stage, "partial_result": None,
        "report_id": "report-1" if published else None, "report_revision": 1 if published else None,
        "report_created_at": None, "result_revision_id": "revision-1" if published else None,
        "result_revision_no": 1 if published else None, "latest_results_revision_id": None,
        "latest_results_revision_no": None, "processing_error": None,
    })
    return _assessment_card({
        "status": "collection_closed", "outcome": outcome, "assessment_id": "assessment-1",
        "assignment_id": 1, "program_definition_id": 1, "program_version": "test",
        "title": "Синтетическая программа", "organization_name": "Синтетическая организация",
        "progress": {"planned": 9, "completed": 2, "closed": 2, "presented": 2},
        "position": 2, "last_completed": 2, "plan_checksum": "frozen-plan",
        "awaiting_first_presentation": False, "needs_check": False,
        "close_reason": "participant_finished", "closed_at": None,
    }, {})


def test_closed_assessment_waits_for_an_eligible_report() -> None:
    card = closed_card("preparing")
    assert (card.status, card.status_label, card.action, card.button_label) == (
        "processing", "Готовим результат", "open_processing", "Открыть обработку",
    )
    assert card.report_id is None and card.results_revision_id is None


def test_processing_failure_without_a_report_offers_read_only_state() -> None:
    card = closed_card("failed", failure_stage="calculation")
    assert card.status == "failed" and card.report_id is None
    assert card.failure_stage == "calculation" and card.action == "open_processing"


@pytest.mark.parametrize(("outcome", "report_status", "summary", "button"), [
    ("full_score", "ready", "full", "Открыть отчёт"),
    ("partial_score", "limited", "partial", "Открыть отчёт"),
    ("result_without_score", "limited", "without_score", "Открыть пояснение"),
    ("no_result", "no_result", "insufficient", "Открыть пояснение"),
])
def test_report_uses_the_bound_revision_and_explicit_outcome(outcome, report_status, summary, button) -> None:
    card = closed_card("ready", outcomes=[outcome], report_status=report_status, failure_stage="report")
    assert card.action == "open_report" and card.button_label == button
    assert card.result_summary["kind"] == summary
    assert card.report_id == "report-1" and card.results_revision_id == "revision-1"
    assert card.failure_stage is None and card.completed_cases == 2 and card.total_cases == 9


def test_progress_counts_confirmed_positions_for_saved_plan(monkeypatch) -> None:
    from Api import participant_dashboard

    cycle = {"id": 1, "cycle_id": "saved-cycle", "profile_ref_json": {"revision": 1}}
    reference = {"case_id": "case", "case_version": "v1"}
    saved = {"cycle_db_id": 1, "profile_ref_json": cycle["profile_ref_json"], "revision_id": "saved-plan",
             "content_json": {"route": [reference] * 8, "calendar_window_seconds": 259200}}
    monkeypatch.setattr(participant_dashboard.m7_planning_repository, "read_plan", lambda *_: saved)

    started = {**reference, "started_at": "fixture", "plan_revision_id": "saved-plan"}
    positions = [
        {**started, "position_no": 1, "state": "completed", "as_status": "closed"},
        {**started, "position_no": 3, "state": "in_progress", "as_status": "active"},
    ]

    class Connection:
        def execute(self, *_args):
            return self

        def fetchall(self):
            return positions

    progress = participant_dashboard.cycle_progress(Connection(), cycle)
    assert (progress["completed_positions"], progress["current_position_no"], progress["planned_total"]) == (1, 3, 8)
    assert progress["rules"] == {"calendar_window_seconds": 259200}
    positions[0].update(state="in_progress", scenario_ended_at="fixture")
    current = positions.pop()
    between = participant_dashboard.cycle_progress(Connection(), cycle)
    assert between["completed_positions"] == 1
    assert between["last_completed_position_no"] == 1
    assert between["between_situations"] is True
    positions[0]["state"] = "completed"
    positions.append(current)
    positions[0]["plan_revision_id"] = "unverified-plan"
    assert participant_dashboard.cycle_progress(Connection(), cycle)["completed_positions"] is None
    saved["content_json"].pop("route")
    unknown = participant_dashboard.cycle_progress(Connection(), cycle)
    assert unknown["completed_positions"] is None and unknown["planned_total"] is None
