"""Confirm the S24 publication, coexistence and retirement tests in the existing CI lane."""
from pathlib import Path
import sys
from xml.etree import ElementTree

from tests.ui05_06_ci import verify_cases


SCENARIOS = {
    "test_one_reply_test_release_db": (
        "test_shared_publication_atomic_readback_and_read_only_replay",
    ),
    "test_one_reply_shared_journey_db": (
        "test_superadmin_choice_self_confirmation_and_eight_replies",
    ),
    "test_assessment_program_assignment_http_db": (
        "test_educational_and_written_specialist_keep_exact_assignment_choices[educational]",
        "test_educational_and_early_written_specialist_reject_stale_forms_without_final_release[educational]",
    ),
    "test_s24_program_retirement_db": (
        "test_preview_apply_and_replay_preserve_history",
        "test_no_apply_with_stale_dependencies_or_without_permission",
        "test_apply_waits_for_new_assignment_and_rolls_back_middle_failure",
        "test_education_edition_cannot_be_replaced_or_retired_by_a_reviewed_plan",
        "test_changed_education_dependency_blocks_retirement_and_audit_replay",
        "test_approved_student_cannot_be_swapped_with_an_earlier_assignable_release",
        "test_education_edition_cannot_use_another_version_with_the_same_ids[2.2.1]",
        "test_unpinned_assignments_defer_only_possible_retirement_targets",
    ),
    "test_s3_students": (
        "test_stale_student_form_after_switch[True-student]",
        "test_stale_student_form_after_switch[False-student]",
    ),
    "test_s24_published_scope": (
        "test_nonassignable_published_specialist_requires_an_explicit_decision[educational]",
    ),
    "test_s24_early_written_history_db": (
        "test_24_draft_and_report_across_retirement",
    ),
}


def main(path):
    report = ElementTree.parse(path)
    required = [(module, name) for module, names in SCENARIOS.items() for name in names]
    verify_cases(report, required)
    print(f"### S24 Release · PostgreSQL, {len(required)}/{len(required)} PASS\n")
    for module, name in required:
        print(f"- `tests/integration/{module}.py::{name}` PASS")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
