"""Preserve the evidenced source when a technical correction fixes nesting."""

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.m5_situation_review_policy import rule
from Api.m5_specialist_supplements import SupplementReceiptError
from tests import p4k06_fixture as fixture
from tests.unit.test_p4k06_generation_retry import BudgetGateway, set_material


pytestmark = pytest.mark.unit
CLAIM = "В учебном примере сводка заказов берётся из рабочего журнала."
OTHER = "В учебном примере сводка возвратов берётся из рабочего журнала."
EXCERPT = "из рабочего журнала"
ORGANIZATION = {"kind": "organization_context", "path": "/organization_context/activity_description", "quote": CLAIM}
PARTICIPANT = {"kind": "participant_answer", "path": "/user_context/regular_tasks/0", "quote": EXCERPT}
SECOND_PARTICIPANT = {**PARTICIPANT, "path": "/user_context/regular_tasks/1"}


def _unpack(source):
    return {"kind": source["kind"], "path": source["path"], "source": {"quote": source["quote"]}}


def _prepare(monkeypatch, original, corrected, *, tasks=(OTHER,), organization=False, version="1.4", rejected=None):
    profile = fixture.profile_for(8)
    profile["user_context"]["regular_tasks"] = list(tasks)
    if organization:
        profile["organization_context"] = {"activity_description": CLAIM}
    monkeypatch.setattr(fixture, "profile_for", lambda number: profile)

    def reply(fields):
        def answer(candidate):
            set_material(candidate, "P00", lambda text: text.replace(fixture.FACT_08, CLAIM, 1))
            row = fixture.supplement(8, material_quote=CLAIM)
            return fixture.package_reply(candidate, {**row, **fields})
        return answer

    gateway = BudgetGateway(8, reply(original), reply(corrected))
    snapshot = fixture.snapshot(8, gateway, version=version)
    if rejected:
        with pytest.raises(SupplementReceiptError) as error:
            fixture.generation.prepare(snapshot, gateway, admission_rule=rule("standard"))
        assert (error.value.reason, error.value.path) == rejected
        assert not gateway.calls
    else:
        prepared = fixture.generation.prepare(snapshot, gateway, admission_rule=rule("standard"))
        assert prepared["admitted_for_participant"]
        assert prepared["tester"]["review_statuses"] == {"tester": "PASS", "challenger": "PASS"}
        trace = fixture.generation.build_persistence_trace(snapshot, prepared)
        functional_gate(trace, operation_id=snapshot["operation_id"],
                        evidence_scope=snapshot["refs"].get("profile_evidence_scope"))
        assert trace["situation_supplements"][0]["source"] == corrected["source"]
    assert len(gateway.generation_calls) == 2
    assert gateway.dispatched_budgets[0] is gateway.dispatched_budgets[1]
    initial = gateway.generation_calls[1][2]["technical_correction"]
    assert (initial["reason"], initial["path"]) == ("SUPPLEMENT_FIELDS", "/supplements/0")


@pytest.mark.parametrize("original", [
    pytest.param(_unpack(ORGANIZATION), id="split"),
    pytest.param({"kind": ORGANIZATION["kind"], "source": {"path": ORGANIZATION["path"], "quote": CLAIM}},
                 id="inner-locator"),
    pytest.param({"kind": ORGANIZATION["kind"], "path": ORGANIZATION["path"], "source": dict(ORGANIZATION)},
                 id="matching-duplicates"),
])
def test_source_survives_corrected_nesting(monkeypatch, original):
    _prepare(monkeypatch, original, {"source": ORGANIZATION}, organization=True)


def test_correcting_nesting_does_not_authorize_another_kind(monkeypatch):
    _prepare(monkeypatch, _unpack(ORGANIZATION), {"source": {"kind": "training_condition"}}, organization=True,
             rejected=("TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND", "/supplements/0/source/kind"))


@pytest.mark.parametrize(("version", "rejected"), [
    ("1.4", ("TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD", "/supplements/0/source/path")),
    ("1.3", None),
])
def test_existing_valid_locator_is_pinned_only_by_the_draft_rule(monkeypatch, version, rejected):
    _prepare(monkeypatch, _unpack(PARTICIPANT), {"source": SECOND_PARTICIPANT}, tasks=(CLAIM, CLAIM),
             version=version, rejected=rejected)


def test_invalid_original_locator_can_be_corrected_to_the_proven_fact(monkeypatch):
    _prepare(monkeypatch, _unpack(PARTICIPANT), {"source": SECOND_PARTICIPANT}, tasks=(OTHER, CLAIM))


def test_confirmed_participant_priority_survives_source_recovery(monkeypatch):
    source = {**PARTICIPANT, "quote": CLAIM}
    _prepare(monkeypatch, _unpack(ORGANIZATION), {"source": source}, tasks=(CLAIM,), organization=True)


@pytest.mark.parametrize(("original", "field", "reason"), [
    ({"kind": "training_condition", "source": ORGANIZATION}, "kind", "AMBIGUOUS"),
    ({"kind": "participant_answer", "path": PARTICIPANT["path"], "source": SECOND_PARTICIPANT}, "path", "AMBIGUOUS"),
    ({"kind": "participant_answer", "source": {"quote": EXCERPT}}, "path", "UNIDENTIFIED"),
])
def test_ambiguous_or_incomplete_previous_source_cannot_be_chosen_by_correction(monkeypatch, original, field, reason):
    _prepare(monkeypatch, original, {"source": PARTICIPANT}, tasks=(CLAIM, CLAIM), organization=True,
             rejected=(f"TECHNICAL_CORRECTION_{reason}_SOURCE", f"/supplements/0/source/{field}"))


def test_declared_kind_does_not_override_a_contradictory_locator(monkeypatch):
    original = {"kind": "training_condition", "path": ORGANIZATION["path"], "source": {"quote": CLAIM}}
    _prepare(monkeypatch, original, {"source": {"kind": "training_condition"}}, organization=True,
             rejected=("TECHNICAL_CORRECTION_AMBIGUOUS_SOURCE", "/supplements/0/source/kind"))


def test_repeated_misnesting_exhausts_correction_without_reviews(monkeypatch):
    original = _unpack(ORGANIZATION)
    _prepare(monkeypatch, original, original, organization=True, rejected=("SUPPLEMENT_FIELDS", "/supplements/0"))
