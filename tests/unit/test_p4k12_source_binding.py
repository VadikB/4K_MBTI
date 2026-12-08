"""Verify that the indexed answer actually supports the claim in the material."""

import pytest

from Api import m5_specialist_policy as policy
from Api import m5_specialist_supplements as supplements
from Api.assessment_start_readiness import functional_gate
from tests import p4k06_fixture as fixture
from tests.unit.test_m5_specialist_supplements import (
    candidate, row, snapshot, strict_candidate, strict_snapshot,  # noqa: F401
)


RETURN_SUMMARY = "Сводка возвратов берётся из рабочего журнала."


@pytest.mark.parametrize(("claim", "other_claim", "evidence"), [
    pytest.param(fixture.FACT_08, RETURN_SUMMARY, "из рабочего журнала", id="orders-and-returns"),
    pytest.param("Для проекта «Север» срок поставки составляет 12 месяцев.",
                 "Для проекта «Восток» срок поставки составляет 12 месяцев.",
                 "срок поставки составляет 12 месяцев", id="named-projects"),
    pytest.param("Температуру образца A фиксируют по протоколу калибровки.",
                 "Температуру образца B фиксируют по протоколу калибровки.",
                 "по протоколу калибровки", id="lab-samples"),
    pytest.param("По данным лабораторного журнала сверяется вес семян.",
                 "По данным лабораторного журнала сверяется вес песка.",
                 "По данным лабораторного журнала", id="objects-after-citation"),
])
@pytest.mark.parametrize("correct_index", [0, 1])
def test_current_source_binding_keeps_the_object_at_the_selected_index(monkeypatch, claim, other_claim, evidence,
                                                                     correct_index):
    profile = fixture.profile_for(8)
    tasks = [other_claim, other_claim]
    tasks[correct_index] = claim
    profile["user_context"]["regular_tasks"] = tasks
    monkeypatch.setattr(fixture, "profile_for", lambda number: profile)

    def response_at(index):
        def response(candidate):
            p00 = next(item for item in candidate["Материалы"] if item["MaterialID"] == "P00")
            p00["Текст"] = p00["Текст"].replace(fixture.FACT_08, claim)
            row = fixture.supplement(8, source_quote=evidence, material_quote=claim,
                                     path=f"/user_context/regular_tasks/{index}")
            return fixture.package_reply(candidate, row)
        return response

    wrong_index = 1 - correct_index
    rejected = fixture.MatrixGateway(8, response_at(wrong_index), response_at(wrong_index))
    snapshot = fixture.snapshot(8, rejected, version=policy.POLICY_VERSION)
    with pytest.raises(supplements.SupplementReceiptError) as fault:
        fixture.generation.prepare(snapshot, rejected)
    assert (fault.value.path, fault.value.reason) == ("/supplements/0/source/quote", "SOURCE_FACT_MISMATCH")
    assert len(rejected.generation_calls) == 2 and not rejected.calls

    accepted = fixture.MatrixGateway(8, response_at(wrong_index), response_at(correct_index))
    result = fixture.generation.prepare(snapshot, accepted)
    trace = fixture.generation.build_persistence_trace(snapshot, result)
    functional_gate(trace, operation_id=snapshot["operation_id"])
    assert result["admitted_for_participant"] and len(accepted.generation_calls) == 2
    assert {call[2]["review_dispatch"]["reviewer"] for call in accepted.calls} == {"tester", "challenger"}
    assert trace["situation_supplements"][0]["source"] == {
        "kind": "participant_answer", "path": f"/user_context/regular_tasks/{correct_index}", "quote": evidence,
    }


def test_policy_1_3_replays_its_original_source_binding(monkeypatch):
    profile = fixture.profile_for(8)
    profile["user_context"]["regular_tasks"][1] = RETURN_SUMMARY
    monkeypatch.setattr(fixture, "profile_for", lambda number: profile)

    def respond(candidate):
        row = fixture.supplement(8, source_quote="из рабочего журнала", path="/user_context/regular_tasks/1")
        return fixture.package_reply(candidate, row)

    gateway = fixture.MatrixGateway(8, respond)
    snapshot = fixture.snapshot(8, gateway, version="1.3")
    prepared = fixture.generation.prepare(snapshot, gateway)
    trace = fixture.generation.build_persistence_trace(snapshot, prepared)
    functional_gate(trace, operation_id=snapshot["operation_id"])
    assert len(gateway.generation_calls) == 1


@pytest.mark.parametrize(("subject", "allowed"), [
    pytest.param("", False, id="unspecified-calculation"),
    pytest.param(" трудозатрат", False, id="different-calculation"),
    pytest.param(" затрат", True, id="same-calculation"),
])
def test_source_scope_identifies_the_calculation_behind_the_horizon(strict_snapshot, strict_candidate, subject, allowed):
    evidence = "горизонт 12 месяцев"
    strict_snapshot["profile"]["user_context"]["decision_situations"] = f"Для расчёта{subject} беру {evidence}."
    strict_candidate["Материалы"][0]["Текст"] = f"Для расчёта затрат принят {evidence}."
    item = row({"kind": "participant_answer", "path": "/user_context/decision_situations", "quote": evidence})
    if allowed:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
    else:
        with pytest.raises(supplements.SupplementReceiptError) as fault:
            supplements.bind_sources(strict_snapshot, strict_candidate, [item])
        assert (fault.value.path, fault.value.reason) == ("/supplements/0/source/quote", "SOURCE_FACT_MISMATCH")


def _bind_material_excerpt(snapshot, candidate, statement, excerpt, path):
    candidate["Материалы"][0]["Текст"] = statement
    item = {**row({"kind": "participant_answer", "path": path, "quote": excerpt}), "quote": statement}
    return supplements.bind_sources(snapshot, candidate, [item])


@pytest.mark.parametrize(("first", "second", "excerpt"), [
    pytest.param("Образец из секции А в секцию Б доставляют через передаточный модуль.",
                 "Образец в секцию А из секции Б доставляют через передаточный модуль.",
                 "через передаточный модуль", id="transfer-direction"),
    pytest.param("Диспетчеру архив передал ведомость через защищённый канал.",
                 "Диспетчер архиву передал ведомость через защищённый канал.",
                 "через защищённый канал", id="dative-recipient"),
    pytest.param("Для спасательных работ подбирают трос или стропу по ведомости снабжения.",
                 "Для спасательных работ подбирают трос и стропу по ведомости снабжения.",
                 "по ведомости снабжения", id="alternative-vs-combination"),
])
@pytest.mark.parametrize("correct_index", (0, 1))
def test_source_scope_keeps_relations_between_objects(strict_snapshot, strict_candidate, first, second, excerpt,
                                                      correct_index):
    for correct, wrong in ((first, second), (second, first)):
        answers = [wrong, wrong]
        answers[correct_index] = correct
        strict_snapshot["profile"]["user_context"]["regular_tasks"] = answers
        prefix = "/user_context/regular_tasks/"
        assert _bind_material_excerpt(strict_snapshot, strict_candidate, correct, excerpt, prefix + str(correct_index))
        with pytest.raises(supplements.SupplementReceiptError, match="/source/quote:SOURCE_FACT_MISMATCH"):
            _bind_material_excerpt(strict_snapshot, strict_candidate, correct, excerpt, prefix + str(1 - correct_index))


@pytest.mark.parametrize(("source_tail", "material_tail", "allowed"), [
    pytest.param("", " после взвешивания образца", True, id="ordinary-sequencing"),
    pytest.param("", " после взвешивания, и по описи", False, id="coordinated-second-source"),
    pytest.param("", " после взвешивания достали", False, id="second-action"),
    pytest.param("", " не позднее 10:00", False, id="unsupported-deadline"),
    pytest.param("", " до 10:00", False, id="unsupported-date"),
    pytest.param(" не позже 10:00", " не позднее 10:00", True, id="equivalent-deadline"),
    pytest.param(" не позже 10:00", "", True, id="source-only-qualifier"),
    pytest.param(" не позже 10:00", " не позднее 11:00", False, id="changed-deadline"),
])
def test_source_scope_keeps_material_conditions(strict_snapshot, strict_candidate, source_tail, material_tail, allowed):
    excerpt = "маркировку по ведомости"
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = f"Я сверяю {excerpt}{source_tail}."
    args = (strict_snapshot, strict_candidate, f"Сверьте {excerpt}{material_tail}.", excerpt,
            "/user_context/regular_tasks")
    if allowed:
        assert _bind_material_excerpt(*args)
    else:
        with pytest.raises(supplements.SupplementReceiptError, match="/source/quote:SOURCE_FACT_MISMATCH"):
            _bind_material_excerpt(*args)


@pytest.mark.parametrize("participant_confirms_deadline", (False, True))
def test_participant_priority_requires_support_for_claimed_deadline(strict_snapshot, strict_candidate,
                                                                     participant_confirms_deadline):
    excerpt = "по ведомости учёта"
    action = f"Маркировку сверяют {excerpt}"
    material = action + " не позднее 10:00."
    strict_candidate["Материалы"][0]["Текст"] = material
    strict_snapshot["profile"]["organization_context"]["business_processes"] = material
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = (
        action + " не позже 10:00." if participant_confirms_deadline else action + "."
    )
    item = {**row({"kind": "organization_context", "path": "/organization_context/business_processes",
                   "quote": excerpt}), "quote": material}
    if participant_confirms_deadline:
        with pytest.raises(supplements.SupplementReceiptError, match="CONFIRMED_PARTICIPANT_SOURCE_REQUIRED"):
            supplements.bind_sources(strict_snapshot, strict_candidate, [item])
    else:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [item]) == [item]


@pytest.mark.parametrize(("source_condition", "material_condition", "allowed"), [
    pytest.param(" после согласования руководителя", "", False, id="omitted-approval"),
    pytest.param(" после согласования руководителя", " до согласования руководителя", False,
                 id="reversed-approval"),
    pytest.param(" после согласования руководителя", " после согласования руководителя", True,
                 id="retained-approval"),
    pytest.param(" не раньше 10:00", "", False, id="omitted-time-bound"),
    pytest.param(" не раньше 10:00", " не ранее 10:00", True, id="retained-time-bound"),
])
def test_authority_keeps_its_conditions(strict_snapshot, strict_candidate, source_condition, material_condition, allowed):
    evidence = "заявку на обслуживание"
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = f"Могу утверждать {evidence}{source_condition}."
    material = f"Вы утверждаете {evidence}{material_condition}."
    strict_candidate["Материалы"][0]["Текст"] = material
    item = {**row({"kind": "participant_answer", "path": "/user_context/regular_tasks", "quote": evidence}),
            "quote": material}
    if allowed:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
    else:
        with pytest.raises(supplements.SupplementReceiptError) as fault:
            supplements.bind_sources(strict_snapshot, strict_candidate, [item])
        assert fault.value.path == "/supplements/0/source/quote"
        assert fault.value.reason in {"SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY", "SOURCE_FACT_MISMATCH"}
