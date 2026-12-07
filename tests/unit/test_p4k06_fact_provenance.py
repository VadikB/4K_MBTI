"""Provenance controls reconstructed from independent review of bc60a2e1."""

import pytest

from Api import m5_specialist_supplements as supplements
from tests.unit.test_m5_specialist_supplements import (
    candidate, row, snapshot, strict_candidate, strict_snapshot,  # noqa: F401
)


@pytest.mark.parametrize(("statement", "allowed"), [
    ("Мне запрещено сверять расходы по двум журналам перед передачей отчёта.", False),
    ("Сверять расходы по двум журналам перед передачей отчёта мне запрещено.", False),
    ("Сверять расходы по двум журналам перед передачей отчёта мне категорически не разрешено.", False),
    ("Сверяю расходы по двум журналам не позже 10:00.", True),
    ("Сверяю расходы по двум журналам не позднее 10:00.", True),
    ("Сверяю расходы по двум журналам не ранее 10:00.", True),
    ("Сверяю расходы по двум журналам, но подписывать отчёт мне запрещено.", True),
])
def test_positive_work_proof_keeps_the_polarity_of_its_clause(strict_snapshot, strict_candidate, statement, allowed):
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = statement
    material = "Сверьте расходы по двум журналам перед передачей отчёта."
    strict_candidate["Материалы"][0]["Текст"] = material
    item = {**row({"kind": "participant_answer", "path": "/user_context/regular_tasks",
                   "quote": "расходы по двум журналам"}), "quote": material}
    if allowed:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
    else:
        with pytest.raises(supplements.SupplementReceiptError, match="SOURCE_QUOTE_NOT_VERBATIM"):
            supplements.bind_sources(strict_snapshot, strict_candidate, [item])


@pytest.mark.parametrize(("label", "selected", "other", "priority"), [
    ("проекта", "«Север»", "«Восток»", False),
    ("проекта", "Север", "Восток", False),
    ("договора", "A-201", "A-202", False),
    ("заказа", "«Прайм»", "«Прайм»", True),
])
def test_named_object_links_both_source_binding_and_participant_priority(strict_snapshot, strict_candidate,
                                                                      label, selected, other, priority):
    def description(name):
        return f"Для {label} {name} контрольный срок поставки составляет 12 месяцев со дня заключения договора."

    statement = description(selected)
    strict_candidate["Материалы"][0]["Текст"] = statement
    context = strict_snapshot["profile"]["organization_context"]
    profile = strict_snapshot["profile"]["user_context"]
    context["business_processes"] = description(other)
    profile["regular_tasks"] = description(other)
    fact = "12 месяцев со дня заключения договора"
    organization = {**row({"kind": "organization_context", "path": "/organization_context/business_processes",
                           "quote": fact}), "quote": statement}
    participant = {**organization, "source": {"kind": "participant_answer", "path": "/user_context/regular_tasks",
                                              "quote": fact}}
    if priority:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [participant]) == [participant]
        with pytest.raises(supplements.SupplementReceiptError, match="CONFIRMED_PARTICIPANT_SOURCE_REQUIRED"):
            supplements.bind_sources(strict_snapshot, strict_candidate, [organization])
    else:
        for item in (organization, participant):
            with pytest.raises(supplements.SupplementReceiptError, match="SOURCE_QUOTE_NOT_VERBATIM"):
                supplements.bind_sources(strict_snapshot, strict_candidate, [item])
        context["business_processes"] = statement
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [organization]) == [organization]


@pytest.mark.parametrize(("statement", "grants_authority"), [
    ("Решение о найме принимаете вы.", True),
    ("Окончательное решение по результатам оценки утверждает участник.", True),
    ("Руководитель принимает решение о найме по вашей рекомендации.", False),
    ("Участник даёт рекомендацию руководителю, который принимает решение.", False),
    ("Право утверждения заявки принадлежит участнику.", True),
    ("Участнику разрешено подписывать договор.", True),
    ("Принятие решения закреплено за вами.", True),
    ("Вы готовите рекомендацию, а руководитель утверждает решение.", False),
])
def test_training_does_not_assign_the_decision_to_the_recommender(strict_snapshot, strict_candidate,
                                                                  statement, grants_authority):
    strict_candidate["Материалы"][0]["Текст"] = "Учебное условие: " + statement
    item = {**row({"kind": "training_condition"}), "quote": statement}
    if grants_authority:
        with pytest.raises(supplements.SupplementReceiptError, match="SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY"):
            supplements.bind_sources(strict_snapshot, strict_candidate, [item])
    else:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
