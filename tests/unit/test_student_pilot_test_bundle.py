from pathlib import Path

import pytest

from scripts import student_pilot_test_bundle


def test_student_release_assembles_assessment_with_m7_artifacts_unavailable(monkeypatch):
    legacy_package = student_pilot_test_bundle.ROOT / "assessment_definitions/planning/m7_cycle_plan"
    open_artifact = Path.open

    def open_without_m7(path, *args, **kwargs):
        if path.is_relative_to(legacy_package):
            raise FileNotFoundError("Legacy M7 package is absent")
        return open_artifact(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_without_m7)
    bundle = student_pilot_test_bundle.load_test_release()
    configuration = {"id": 1, "code": bundle.manifest["configuration_code"], "methodology_version_id": 2,
                     "scenario_version_id": 3, "prompt_bundle_checksum": "a" * 64}
    catalog = {"id": 4, "catalog_id": bundle.manifest["catalog_id"],
               "catalog_version": bundle.manifest["catalog_version"], "manifest_checksum": "b" * 64,
               "manifest": {"m2_checksum": bundle.bank_manifest["dependencies"]["m2"]}}
    role = {"id": 5, "code": "student", "version": 1, "checksum": bundle.manifest["student_role_checksum"]}
    publication = {**student_pilot_test_bundle.release_reference(bundle), "principal": "test", "publisher_user_id": 6}
    program = student_pilot_test_bundle.program_definition(
        bundle, configuration=configuration, catalog=catalog, role=role, publication=publication,
    )

    assert (program["code"], program["version"]) == ("student_pilot", "1.0")
    design = program["source_refs_json"]["pilot_plan_admission"]["review"]["payload"]
    assert design["role_refs"] == [role]
    assert design["timing_basis"] == {"time_budget_seconds": 3600, "calendar_window_seconds": 259200}
    assert [row["case_id"] for row in design["proposed_primary_route"]] == [f"CASE.STUD.{i:02}" for i in range(1, 6)]
    assert len(design["observation_occurrences"]) == 39
    assert len(design["proposed_target_ids"]) == 36
    assert {target["indicator_id"].split(".")[0]: target["m2_version"] for target in design["full_m2_matrix"]} == {
        "K1": "v1.1", "K2": "v1.0", "K3": "v1.1", "K4": "v1.0",
    }


def test_unapproved_timing_change_is_refused_before_source_loading(tmp_path, monkeypatch):
    original = student_pilot_test_bundle.TEST_MANIFEST.read_bytes()
    assert b'"calendar_window_seconds": 259200' in original
    modified = tmp_path / "manifest.json"
    modified.write_bytes(original.replace(b'259200', b'172800'))
    monkeypatch.setattr(student_pilot_test_bundle, "TEST_MANIFEST", modified)

    def unexpected_source_load(*args, **kwargs):
        pytest.fail("Changed approval must stop before resolving the accepted sources")

    monkeypatch.setattr(student_pilot_test_bundle, "release_inputs", unexpected_source_load)
    with pytest.raises(ValueError, match="^STUDENT_RELEASE_TEST_APPROVAL_CHECKSUM_MISMATCH$"):
        student_pilot_test_bundle.load_test_release()
