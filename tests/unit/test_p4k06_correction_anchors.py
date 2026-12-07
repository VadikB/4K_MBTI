"""Reconstruct the outstanding correction failures from the review of bc60a2e1."""

import json
from copy import deepcopy

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.m5_specialist_supplements import SupplementReceiptError
from tests import p4k06_fixture as fixture
from tests.unit.test_p4k06_generation_retry import BudgetGateway, set_material, training


pytestmark = pytest.mark.unit
SERVICE = fixture.generation


def run(first, second, *, reason=None, path=None, number=1):
    gateway = BudgetGateway(number, first, second)
    snapshot = fixture.snapshot(number, gateway, version="1.3")
    if reason is None:
        prepared = SERVICE.prepare(snapshot, gateway)
        assert prepared["admitted_for_participant"]
        assert {call[2]["review_dispatch"]["reviewer"] for call in gateway.calls if "review_dispatch" in call[2]} == {
            "tester", "challenger",
        }
        trace = SERVICE.build_persistence_trace(snapshot, prepared)
        functional_gate(trace, operation_id=snapshot["operation_id"],
                        evidence_scope=snapshot["refs"].get("profile_evidence_scope"))
    else:
        with pytest.raises(SupplementReceiptError) as error:
            SERVICE.prepare(snapshot, gateway)
        assert (error.value.reason, error.value.path) == (reason, path)
        assert not gateway.calls
        prepared = None
    assert len(gateway.generation_calls) == 2
    assert gateway.dispatched_budgets[0] is gateway.dispatched_budgets[1]
    return gateway.generation_calls[1][2]["technical_correction"], prepared


SAMPLE = {**training("sample_limit", "Учебное условие: объём выборки составляет пять записей."),
          "material_id": "M05", "label": "Объём выборки"}
OTHER = training("period", "Учебное условие: период проверки составляет одну неделю.")


@pytest.mark.parametrize("substitute", [False, True])
@pytest.mark.parametrize("broken_id", ["m05", "M02"])
def test_correction_of_a_locator_preserves_the_literal_claim(substitute, broken_id):
    def response(candidate, row):
        for item in (SAMPLE, OTHER):
            set_material(candidate, item["material_id"], lambda text: f"{text}\n{item['quote']}")
        return fixture.package_reply(candidate, OTHER, row)

    first = {**SAMPLE, "material_id": broken_id}
    second = {**SAMPLE, "material_id": "M01", "quote": OTHER["quote"]} if substitute else SAMPLE
    correction, prepared = run(lambda candidate: response(candidate, first), lambda candidate: response(candidate, second),
                               reason="TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD" if substitute else None,
                               path="/supplements/1/quote", number=2)
    assert correction["bound_material"]["MaterialID"] == "M05"
    if prepared is not None:
        assert prepared["situation_supplements"] == [OTHER, SAMPLE]


@pytest.mark.parametrize("prior_id,target_id,reason", [
    ("m05", "M05", None),
    ("m05", "M01", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD"),
    ("unknown", "M05", "TECHNICAL_CORRECTION_AMBIGUOUS_MATERIAL"),
])
def test_same_literal_in_multiple_documents_does_not_make_addresses_interchangeable(prior_id, target_id, reason):
    def response(candidate, material_id):
        for identifier in ("M01", "M05"):
            set_material(candidate, identifier, lambda text: f"{text}\n{SAMPLE['quote']}")
        return fixture.package_reply(candidate, {**SAMPLE, "material_id": material_id})

    run(lambda candidate: response(candidate, prior_id), lambda candidate: response(candidate, target_id),
        reason=reason, path="/supplements/0/material_id", number=2)


@pytest.mark.parametrize("shorten", [False, True])
@pytest.mark.parametrize("broken_kind", ["participant-typo", "organization_context"])
def test_invalid_source_kind_does_not_unfreeze_usable_original_quote(shorten, broken_kind):
    exact_quote = "расходы по двум журналам перед передачей отчёта."

    def response(candidate, kind, evidence):
        row = fixture.supplement(1, source_quote=evidence, material_quote=fixture.SECOND_PERSON_01)
        row["source"]["kind"] = kind
        return fixture.package_reply(candidate, row)

    run(lambda candidate: response(candidate, broken_kind, exact_quote),
        lambda candidate: response(candidate, "participant_answer", fixture.FACT_01 if shorten else exact_quote),
        reason="TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD" if shorten else None,
        path="/supplements/0/source/quote")


@pytest.mark.parametrize("move", [False, True])
def test_valid_locator_keeps_its_orthographic_match_when_another_document_matches_literally(move):
    variant = {**SAMPLE, "quote": SAMPLE["quote"].replace("ё", "е\u0308")}

    def response(candidate, row):
        set_material(candidate, "M01", lambda text: f"{text}\n{SAMPLE['quote']}")
        set_material(candidate, "M05", lambda text: f"{text}\n{variant['quote']}")
        return fixture.package_reply(candidate, row)

    changed = {**SAMPLE, "material_id": "M01"} if move else variant
    correction, prepared = run(lambda candidate: response(candidate, {**SAMPLE, "material_id": "m05"}),
                               lambda candidate: response(candidate, changed), number=2,
                               reason="TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD" if move else None,
                               path="/supplements/0/material_id")
    assert correction["bound_material"]["MaterialID"] == "M05"
    if prepared is not None:
        assert prepared["situation_supplements"] == [variant]


def test_unanchorable_training_quote_cannot_be_replaced_with_another_fact_in_the_same_document():
    def response(candidate, quote):
        set_material(candidate, "M05", lambda text: f"{text}\n{SAMPLE['quote']}")
        return fixture.package_reply(candidate, {**SAMPLE, "quote": quote})

    run(lambda candidate: response(candidate, "Учебное условие: смета открыта только наблюдателям."),
        lambda candidate: response(candidate, SAMPLE["quote"]), number=2,
        reason="TECHNICAL_CORRECTION_UNIDENTIFIED_FACT", path="/supplements/0/quote")


@pytest.mark.parametrize("wrapper", ["candidate-list", "outer-list", "fenced-json"])
@pytest.mark.parametrize("rewrite", [False, True])
def test_unambiguous_candidate_in_an_invalid_wrapper_remains_unchangeable(wrapper, rewrite):
    correct = fixture.correct_reply(1)

    def first(candidate):
        envelope = correct(candidate)
        if wrapper == "candidate-list":
            return {**envelope, "candidate_as": [candidate]}
        if wrapper == "outer-list":
            return [envelope]
        return "```json\n" + json.dumps(envelope, ensure_ascii=False) + "\n```"

    def second(candidate):
        if rewrite:
            set_material(candidate, "P00", lambda text: text + " Отдельно сверьте журнал обращений.")
        return correct(candidate)

    correction, _ = run(first, second, reason="TECHNICAL_CORRECTION_CHANGED_AS" if rewrite else None, path="/candidate_as")
    assert correction["candidate_as"]["Материалы"]
    assert correction["supplements"] == correct(correction["candidate_as"])["supplements"]


@pytest.mark.parametrize("wrapper", ["array", "duplicate-key"])
def test_two_conflicting_candidates_do_not_authorize_choosing_one_in_correction(wrapper):
    def first(candidate):
        other = deepcopy(candidate)
        set_material(other, "P00", lambda text: text + " Отдельно сверьте журнал обращений.")
        if wrapper == "array":
            return {**fixture.correct_reply(1)(candidate), "candidate_as": [candidate, other]}
        answer = json.dumps(fixture.correct_reply(1)(candidate), ensure_ascii=False)
        return answer[:-1] + ', "candidate_as": ' + json.dumps(other, ensure_ascii=False) + '}'

    run(first, fixture.correct_reply(1), reason="TECHNICAL_CORRECTION_AMBIGUOUS_AS", path="/candidate_as")
