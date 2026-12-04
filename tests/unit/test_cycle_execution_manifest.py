import hashlib
import json
from pathlib import Path

import pytest

from Api.cycle_execution_manifest import (
    CHECKSUM_KIND,
    build_manifest,
    resolve_dependency,
    validate_manifest,
)


def _root(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "9.8.7"\n', encoding="utf-8")
    return tmp_path


def _build(root: Path, relative_path: str):
    return build_manifest(
        profile_ref={"id": "profile:1", "version": "1", "checksum": "p"},
        selected_role_ref={"id": "role:1", "version": "1", "checksum": "r"},
        target_set_checksum="targets",
        parameter_sources={"time_budget": {"version": "1"}},
        catalog_ref={"id": "catalog", "version": "1", "checksum": "c"},
        root=root,
        dependencies={"package": relative_path},
    )


def test_manifest_separates_application_version_and_resolves_frozen_content(tmp_path: Path):
    root = _root(tmp_path)
    v1 = root / "packages/v1"
    v2 = root / "packages/v2"
    v1.mkdir(parents=True)
    v2.mkdir(parents=True)
    (v1 / "manifest.json").write_text('{"version":"1"}\n', encoding="utf-8")
    (v2 / "manifest.json").write_text('{"version":"2"}\n', encoding="utf-8")

    manifest_v1, checksum_v1 = _build(root, "packages/v1")
    manifest_v2, checksum_v2 = _build(root, "packages/v2")

    assert manifest_v1["application_version"] == "9.8.7"
    assert manifest_v1["application_version_role"] == "deployment_trace_only"
    assert manifest_v1["canonicalization"] == CHECKSUM_KIND
    assert checksum_v1 != checksum_v2
    assert resolve_dependency(manifest_v1, checksum_v1, "package", root=root) == v1
    assert resolve_dependency(manifest_v2, checksum_v2, "package", root=root) == v2


def test_same_ref_cannot_change_after_cycle_snapshot(tmp_path: Path):
    root = _root(tmp_path)
    package = root / "packages/v1"
    package.mkdir(parents=True)
    artifact = package / "rules.json"
    artifact.write_text('{"threshold":1}\n', encoding="utf-8")
    manifest, manifest_checksum = _build(root, "packages/v1")

    artifact.write_text('{"threshold":2}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="CYCLE_DEPENDENCY_CHECKSUM_MISMATCH:package"):
        resolve_dependency(manifest, manifest_checksum, "package", root=root)


def test_deleted_publication_and_unknown_dependency_are_explicit(tmp_path: Path):
    root = _root(tmp_path)
    package = root / "packages/v1"
    package.mkdir(parents=True)
    (package / "rules.json").write_text("{}\n", encoding="utf-8")
    manifest, manifest_checksum = _build(root, "packages/v1")

    (package / "rules.json").unlink()
    package.rmdir()

    with pytest.raises(ValueError, match="CYCLE_DEPENDENCY_UNAVAILABLE:package"):
        resolve_dependency(manifest, manifest_checksum, "package", root=root)
    with pytest.raises(ValueError, match="CYCLE_DEPENDENCY_NOT_FROZEN:other"):
        resolve_dependency(manifest, manifest_checksum, "other", root=root)


def test_manifest_checksum_rejects_runtime_ref_mutation(tmp_path: Path):
    root = _root(tmp_path)
    package = root / "packages/v1"
    package.mkdir(parents=True)
    (package / "rules.json").write_text("{}\n", encoding="utf-8")
    manifest, manifest_checksum = _build(root, "packages/v1")
    manifest["runtime_refs"]["target_set_checksum"] = "changed"

    with pytest.raises(ValueError, match="CYCLE_EXECUTION_MANIFEST_CHECKSUM_MISMATCH"):
        validate_manifest(manifest, manifest_checksum)


def test_specialist_v07_freezes_its_sources_and_keeps_v06_facts_separate():
    from Api import cycle_execution_manifest as manifest
    from Api.m5_passport_generation import read_as_package

    def build(*, bank, catalog, program, scenario, reviewer):
        _, _, refs = read_as_package(manifest.ROOT / reviewer)
        return build_manifest(
            profile_ref={"id": "synthetic"}, selected_role_ref={"code": "specialist_expert"},
            target_set_checksum="synthetic", parameter_sources={},
            catalog_ref={"id": "specialist-pilot", "version": catalog, "package_version": bank,
                         "battery_pilot": True, "review_package": refs["protocol_package"],
                         "scenario_ref": manifest.battery_scenario_ref(scenario)},
            program_ref={"code": "specialist_pilot", "version": program}, dependencies={},
        )

    old = build(bank="0.9-pilot.1", catalog="1.4.5", program="2.1", scenario=manifest.BATTERY_V06_SCENARIO_PACKAGE,
                reviewer=manifest.M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"])
    new = build(bank="0.10-pilot.1", catalog="1.4.6", program="2.2", scenario=manifest.BATTERY_V07_SCENARIO_PACKAGE,
                reviewer=manifest.BATTERY_V07_REVIEW_PACKAGE)
    assert resolve_dependency(*old, "m5_functional_package") == manifest.ROOT / manifest.BATTERY_V06_CASE_PACKAGE
    assert resolve_dependency(*old, manifest.M5_SPEC02_MATERIAL_RULES_DEPENDENCY) == manifest.ROOT / manifest.M5_SPEC02_FACT_RULES
    assert resolve_dependency(*new, "m5_functional_package") == manifest.ROOT / manifest.BATTERY_V07_CASE_PACKAGE
    assert resolve_dependency(*new, "m5_functional_runtime") == manifest.ROOT / manifest.BATTERY_V07_RULE_PACKAGE
    assert resolve_dependency(*new, "m5_functional_as") == manifest.ROOT / manifest.BATTERY_V07_REVIEW_PACKAGE
    assert resolve_dependency(*new, "m5_battery_scenario") == manifest.ROOT / manifest.BATTERY_V07_SCENARIO_PACKAGE
    assert manifest.M5_SPEC02_MATERIAL_RULES_DEPENDENCY not in new[0]["dependencies"]


def test_specialist_cycle_resolves_its_pinned_preparation_policy_edition():
    from Api import cycle_execution_manifest as manifest, m5_specialist_policy as policy

    program = {"code": "specialist_pilot", "version": "2.2"}
    catalog = {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"}
    archived = policy.binding_ref(program, catalog, version="1.0")
    current = policy.binding_ref(program, catalog)
    assert archived["checksum"] == "cb69ba087c7841b60333a5f0369ce7e3c6eff74ccc5c806e88778509b370b754"
    assert current["version"] == "1.1"

    for pinned in (archived, current):
        value, checksum = build_manifest(
            profile_ref={"id": "synthetic"}, selected_role_ref={"code": "specialist_expert"},
            target_set_checksum="synthetic", parameter_sources={}, catalog_ref=catalog,
            program_ref=program, specialist_policy_ref=pinned, dependencies={},
        )
        cycle = {"execution_manifest_json": value, "execution_manifest_checksum": checksum}
        assert manifest.resolve_specialist_preparation_policy(cycle)["ref"] == pinned
        assert resolve_dependency(value, checksum, policy.DEPENDENCY) == manifest.ROOT / pinned["path"]


@pytest.mark.parametrize(("directory", "version"), [("v1", "1.0.0"), ("v2", "2.0.0")])
def test_functional_protocol_prompt_package_is_complete(directory, version):
    package = Path(__file__).resolve().parents[2] / f"assessment_definitions/prompts/m5_functional_protocol/{directory}"
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    assert (manifest["id"], manifest["version"], manifest["owner"]) == (
        "m5_functional_protocol", version, "PM-03",
    )
    assert manifest["artifacts"] == [
        {"name": name, "sha256": hashlib.sha256((package / name).read_bytes()).hexdigest()}
        for name in ("challenger.md", "json-retry.md", "tester-addendum.md")
    ]
