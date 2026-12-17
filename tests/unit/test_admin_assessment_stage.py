from Api.routes import (
    _project_admin_current_assessment, _project_member_scope_compatibility, _remember_newest_assessment_stage,
)


def row(**changes):
    return {
        "assignment_id": 41,
        "assessment_id": "11111111-1111-1111-1111-111111111111",
        "program_definition_id": 15,
        "program_version": "2.2",
        "status": "ready",
        "runtime_kind": "assessment",
        "progress": {"planned": 3, "presented": 0, "closed": 0, "completed": 0},
        "profile_id": 22,
        "needs_check": False,
        "outcome": None,
        "situation_state": "ready",
        "awaiting_first_presentation": False,
        "start_accepted": False,
        "can_cancel": True,
        **changes,
    }


def test_start_accepted_and_waiting_for_the_first_situation_are_separate_from_preparation():
    ready = _project_admin_current_assessment(row(), customer_access=True)
    assert ready["code"] == "ready_to_start" and ready["start_readiness"] == {"can_start": True}
    assert ready["can_cancel"] is True
    preparing = _project_admin_current_assessment(row(status="preparing"), customer_access=True)
    assert preparing["code"] == "preparing" and preparing["start_readiness"] == {"can_start": False}
    accepted = _project_admin_current_assessment(
        row(status="waiting", awaiting_first_presentation=True, start_accepted=True, can_cancel=False),
        customer_access=True,
    )
    assert accepted["code"] == "starting"
    assert accepted["start_readiness"] is None and accepted["can_cancel"] is False
    assert accepted["progress"] == ready["progress"]
    assert accepted["assessment_id"] == ready["assessment_id"]


def test_actual_preparation_failure_points_to_the_current_assessment():
    stage = _project_admin_current_assessment(row(status="preparing", needs_check=True), customer_access=True)
    assert stage["code"] == "preparation_failed" and stage["action"] == "check_preparation"
    assert stage["profile_readiness"] == {"personalized_profile_id": 22, "status": "ready"}


def test_flat_compatibility_fields_never_guess_between_assignments():
    first = _project_admin_current_assessment(row(), customer_access=True)
    second = _project_admin_current_assessment(row(assignment_id=42, status="preparing"), customer_access=True)
    assert _project_member_scope_compatibility({"A": first})["assessment_prepared"] is True
    for stages in ({}, {"A": first, "B": second}):
        projected = _project_member_scope_compatibility(stages)
        assert projected["assessment_preparation_operation_id"] is None
        assert projected["assessment_prepared"] is False
        assert projected["acquaintance_status"] == "unknown"


def test_newest_generation_is_not_replaced_by_older_revoked_assignment():
    stages = {}
    member_key = (7, 11)
    _remember_newest_assessment_stage(stages, member_key, "program-a", {"code": "report_ready"})
    _remember_newest_assessment_stage(stages, member_key, "program-a", {"code": "cancelled"})
    assert stages[member_key]["program-a"]["code"] == "report_ready"
