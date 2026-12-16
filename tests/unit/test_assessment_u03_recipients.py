"""Frozen recipient rights for the published Specialist and Student passports."""

import pytest

from Api.assessment import addressing, compiled_as
from Api.cycle_execution_manifest import ROOT, battery_scenario_path
from Api.m5_battery_contract import load_scenario
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from scripts.student_pilot_test_bundle import load_test_release


ROLES = {
    "CASE.SPEC.01": (["customer"], ["customer"]),
    "CASE.SPEC.02": (["facilitator"], ["facilitator"]),
    "CASE.SPEC.03": (["C1", "C2", "C3"], ["C1", "C2", "C3"]),
    "CASE.SPEC.04": (["customer"], ["customer"]),
    "CASE.SPEC.05": (["C1"], ["C1"]),
    "CASE.SPEC.06": (["C1", "C2", "C3"], ["C1", "C2", "C3"]),
    "CASE.SPEC.07": (["facilitator"], ["facilitator"]),
    "CASE.SPEC.08": (["R_AUTHOR", "R_RECIPIENT"], ["R_AUTHOR", "R_RECIPIENT"]),
    "CASE.SPEC.09": (["R_MANAGER"], ["R_MANAGER"]),
    "CASE.STUD.01": (["FACILITATOR", "NINA", "TIMUR"], ["NINA", "TIMUR"]),
    "CASE.STUD.02": (["FACILITATOR"], ["FACILITATOR"]),
    "CASE.STUD.03": (["ARTEM", "DASHA", "FACILITATOR"], ["ARTEM", "DASHA"]),
    "CASE.STUD.04": (["FACILITATOR", "KOSTYA", "NIKA", "OLEG"], ["KOSTYA", "NIKA", "OLEG"]),
    "CASE.STUD.05": (["DANIIL", "FACILITATOR", "MARINA"], ["DANIIL", "MARINA"]),
}


@pytest.fixture(scope="module")
def structures():
    variants = {case_id: compiled_as.freeze(case, None)
                for (case_id, _), case in load_catalog(ROOT / CATALOG_PATH)["cases"].items()}
    student = load_test_release()
    directory = ROOT / battery_scenario_path(student.package["version"], student.execution["scenario_ref"])
    for case in student.package["cases"]:
        variants[case["case_id"]] = compiled_as.freeze(case, load_scenario(case, directory, pilot=True))
    assert set(variants) == set(ROLES)
    return variants


@pytest.mark.parametrize("case_id", ROLES)
def test_frozen_recipient_options_of_every_passport(structures, case_id):
    structure = structures[case_id]
    roles, defaults = ROLES[case_id]
    assert set(structure["roles"]) == set(roles)
    assert structure["default"] == defaults
    for event in structure["events"].values():
        assert set(event["actors"]) <= {*roles, "participant", "system"}
    for opening in structure["openings"]:
        assert opening["actor"] in roles

    # Mutable legacy prose and its projected default cannot grant a frozen role.
    body = {"actors": [{"id": member, "active": True} for member in (*roles, "legacy_actor")],
            "default_recipients": ["legacy_actor"]}
    options = addressing.recipient_options({"as_structure": structure}, body)
    assert set(options) == {"turn", "submit"}
    for kind in ("turn", "submit"):
        assert set(options[kind]) == {"allowed", "default"}
        assert sorted(options[kind]["allowed"]) == sorted([*roles, "participant"])
        assert options[kind]["default"] == defaults
