"""Student scenario and reviewer inputs through the ordinary PM-03 service."""

from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from Api.cycle_execution_manifest import (
    BATTERY_V06_CASE_PACKAGE,
    BATTERY_V06_SCENARIO_PACKAGE,
    M5_BATTERY_PILOT_REVIEW_PACKAGES,
    M5_REVIEW_RESPONSE_PACKAGE,
    ROOT,
    STUDENT_BATTERY_BANK_VERSION,
    STUDENT_BATTERY_CASE_PACKAGE,
    STUDENT_BATTERY_REVIEW_PACKAGE,
    STUDENT_BATTERY_RUNTIME_PACKAGE,
    STUDENT_BATTERY_SCENARIO_PACKAGE,
    battery_scenario_ref,
    build_manifest,
    resolve_dependency,
)
from Api.m5_passport_generation import load_bank_case, read_as_package


ORDERS = [
    ["M01", "M02", "M03"], ["M01", "M02", "M03"], ["M01", "M02", "M07", "M03", "M04"],
    ["M01", "M02"], ["M01", "M02", "M03"],
]








def test_student_cycle_fixes_distinct_paths_alongside_specialist_cycle():
    specs = [
        ("sale", "0.9-pilot.1", M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"], BATTERY_V06_CASE_PACKAGE,
         BATTERY_V06_SCENARIO_PACKAGE),
        ("student", STUDENT_BATTERY_BANK_VERSION + "-pilot.1", STUDENT_BATTERY_REVIEW_PACKAGE,
         STUDENT_BATTERY_CASE_PACKAGE, STUDENT_BATTERY_SCENARIO_PACKAGE),
    ]
    manifests = []
    for role, version, review, bank, scenario in specs:
        manifest, checksum = build_manifest(
            profile_ref={"id": role, "version": "1", "checksum": role}, selected_role_ref={"code": role},
            target_set_checksum=role, parameter_sources={}, catalog_ref={
                "battery_pilot": True, "package_version": version,
                "review_package": read_as_package(ROOT / review)[2]["protocol_package"] | {"path": review},
                "scenario_ref": battery_scenario_ref(scenario),
            }, dependencies={},
        )
        manifests.append((manifest, checksum))
        assert resolve_dependency(manifest, checksum, "m5_functional_package") == ROOT / bank
        assert resolve_dependency(manifest, checksum, "m5_battery_scenario") == ROOT / scenario
        assert resolve_dependency(manifest, checksum, "m5_functional_as") == ROOT / review
    old, new = manifests
    assert resolve_dependency(*old, "m5_battery_scenario") == ROOT / BATTERY_V06_SCENARIO_PACKAGE
    assert resolve_dependency(*new, "m5_functional_runtime") == ROOT / STUDENT_BATTERY_RUNTIME_PACKAGE
    assert "m5_participant_grounding" in old[0]["dependencies"]
    assert "m5_participant_grounding" not in new[0]["dependencies"]
