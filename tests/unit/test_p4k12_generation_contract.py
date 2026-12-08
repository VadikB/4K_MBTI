"""Exercise the candidate wire format and the bounded technical correction in standard."""

import json
from copy import deepcopy

import pytest

from Api import m5_specialist_policy as policy
from Api import m5_specialist_supplements as supplements
from Api.m5_situation_review_policy import rule
from tests import p4k06_fixture as fixture
from tests.unit.test_p4k06_generation_retry import BudgetGateway, FIRST_CONDITION, set_material


pytestmark = pytest.mark.unit
SERVICE = fixture.generation


def _wire_contract(messages):
    return next(json.loads(message["content"]) for message in messages
                if message["role"] == "system" and message["content"].startswith("{"))


def _with_other_row(candidate):
    set_material(candidate, "M01", lambda text: f"{text}\n{FIRST_CONDITION['quote']}")
    return deepcopy(FIRST_CONDITION)


@pytest.mark.parametrize("variant,reason,final_path", [
    ("same", "SUPPLEMENT_FIELDS", "/supplements/0"),
    ("m02", "TECHNICAL_CORRECTION_CHANGED_AS", "/candidate_as"),
    ("valid-row", "TECHNICAL_CORRECTION_CHANGED_VALID_ROW", "/supplements/1"),
    ("source-kind", "TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND", "/supplements/0/source/kind"),
    ("permitted", None, None),
])
def test_flat_source_correction_preserves_the_as_and_its_other_receipts(variant, reason, final_path):
    def malformed(candidate):
        row = fixture.supplement(8)
        source = row["source"]
        row.update(kind=source["kind"], path="/profile" + source["path"], source=source["quote"])
        return fixture.package_reply(candidate, row, _with_other_row(candidate))

    def corrected(candidate):
        other = _with_other_row(candidate)
        row = fixture.supplement(8)
        if variant == "m02":
            set_material(candidate, "M02", lambda text: text + ".")
        elif variant == "valid-row":
            other["label"] += "."
        elif variant == "source-kind":
            row["source"] = {"kind": "training_condition"}
        return fixture.package_reply(candidate, row, other)

    gateway = BudgetGateway(8, malformed, malformed if variant == "same" else corrected)
    snapshot = fixture.snapshot(8, gateway, version=policy.POLICY_VERSION)
    if reason:
        with pytest.raises(supplements.SupplementReceiptError) as error:
            SERVICE.prepare(snapshot, gateway, admission_rule=rule("standard"))
        assert (error.value.reason, error.value.path) == (reason, final_path)
        assert not gateway.calls
    else:
        result = SERVICE.prepare(snapshot, gateway, admission_rule=rule("standard"))
        assert result["admitted_for_participant"]
        assert result["tester"]["review_statuses"] == {"tester": "PASS", "challenger": "PASS"}
        assert result["situation_supplements"] == [fixture.supplement(8), FIRST_CONDITION]

    first, second = gateway.generation_calls
    assert first[0] + ":json-retry" == second[0]
    assert gateway.dispatched_budgets[0] is gateway.dispatched_budgets[1]
    first_schema, correction_schema = _wire_contract(first[1]), _wire_contract(second[1])
    assert first_schema == correction_schema
    requirements = first[2]["requirements"]
    assert first_schema["required_top_level_fields_exact"] == ["candidate_as", "supplements"]
    assert list(first_schema["candidate_as"]["fields"]) == requirements["required_candidate_as_fields_exact"]
    assert len(set(requirements["required_candidate_as_fields_exact"])) == len(snapshot["as_contract"]["fields"])
    items = first_schema["supplements"]["items"]
    assert set(items["required_fields_exact"]) == supplements.ROW_FIELDS
    assert set(items["source"]["required_fields_exact_by_kind"]["participant_answer"]) == supplements.SOURCE_FIELDS
    expected_paths = ["/user_context/regular_tasks/0", "/user_context/regular_tasks/1",
                      "/user_context/decision_situations", "/user_context/constraints_and_interactions"]
    for request in (first[2], second[2]):
        assert request["supplement_source_paths"]["participant_answer"] == expected_paths
    initial = malformed(deepcopy(gateway.raw_candidate))
    correction = second[2]["technical_correction"]
    assert (correction["reason"], correction["path"]) == ("SUPPLEMENT_FIELDS", "/supplements/0")
    assert "объект source" in correction["expected_form"]
    assert correction["candidate_as"] == initial["candidate_as"]
    assert correction["candidate_as_checksum"] == SERVICE.checksum(initial["candidate_as"])
    assert correction["supplements"] == initial["supplements"]
    assert fixture.FACT_08 in correction["bound_material"]["Текст"]


@pytest.mark.parametrize("path,source_quote,reason", [
    ("/profile/user_context/regular_tasks/0", fixture.FACT_08, "SOURCE_PATH_INVALID"),
    ("/user_context/regular_tasks", fixture.FACT_08, "SOURCE_PATH_NOT_IN_PROFILE"),
    ("/user_context/regular_tasks/0", "Фраза отсутствует в источнике.", "SOURCE_QUOTE_NOT_VERBATIM"),
])
def test_correction_distinguishes_the_locator_and_source_quote(path, source_quote, reason):
    def invalid(candidate):
        return fixture.package_reply(candidate, fixture.supplement(8, source_quote=source_quote, path=path))

    gateway = BudgetGateway(8, invalid, fixture.correct_reply(8))
    snapshot = fixture.snapshot(8, gateway, version=policy.POLICY_VERSION)
    result = SERVICE.prepare(snapshot, gateway, admission_rule=rule("standard"))
    assert result["admitted_for_participant"]
    assert result["situation_supplements"] == [fixture.supplement(8)]
    attempt = gateway.generation_calls[1][2]["technical_correction"]
    assert attempt["reason"] == reason
    assert attempt["path"].endswith("/quote" if reason.endswith("VERBATIM") else "/path")
    assert attempt["expected_form"] == supplements.rules_for(snapshot)["technical_correction_hints"][reason]


def test_misnested_source_retains_its_independently_verifiable_basis():
    def malformed(candidate):
        row = fixture.supplement(8)
        source = row["source"]
        row.update(kind=source["kind"], path=source["path"], source=source["quote"],
                   quote="Сводка заказов подготовлена из журнала.")
        return fixture.package_reply(candidate, row)

    gateway = BudgetGateway(8, malformed, fixture.correct_reply(8))
    snapshot = fixture.snapshot(8, gateway, version=policy.POLICY_VERSION)
    result = SERVICE.prepare(snapshot, gateway, admission_rule=rule("standard"))
    assert result["admitted_for_participant"]
    assert result["situation_supplements"] == [fixture.supplement(8)]
    assert len(gateway.generation_calls) == 2
