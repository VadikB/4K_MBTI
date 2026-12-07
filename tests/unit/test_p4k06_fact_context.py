"""Independent controls for contextual identity and the decision-holder boundary."""

import pytest

from Api import m5_specialist_fact_context as context
from Api import m5_specialist_supplements as supplements
from tests.unit.test_m5_specialist_supplements import (
    candidate, row, snapshot, strict_candidate, strict_snapshot,  # noqa: F401
)


@pytest.mark.parametrize(("statement", "assigns"), [
    ("Вы сравниваете меры и руководитель принимает решение.", False),
    ("Решение руководитель предлагает, а утверждаете вы.", True),
    ("Вы решаете учебную задачу.", False),
    ("Окончательное решение принимает куратор смены.", True),
    ("Решение принимает руководитель по рекомендации куратора смены.", False),
    ("Участник знакомится с условиями и самостоятельно утверждает расходы.", True),
    ("Участник проверяет расчёт и после согласования утверждает бюджет.", True),
    ("Участник оценивает меры и решение утверждает.", True),
    ("В учебном примере поручено вам принять решение.", True),
    ("Подписание договора поручено участнику.", True),
    ("Вы имеете право принятия окончательного решения.", True),
    ("Участник уполномочен на утверждение бюджета.", True),
    ("На утверждение бюджета участник уполномочен.", True),
    ("Вы имеете право дать рекомендацию.", False),
    ("Вы имеете право подготовки рекомендации по решению руководителя.", False),
])
def test_decision_is_attributed_to_its_subject(statement, assigns):
    assert context.assigns_participant_authority(statement, position="Куратор смены") is assigns


def test_named_referents_from_adjacent_claims_do_not_change_the_owner_of_a_fact():
    source = "Для проекта «Север» срок поставки составляет 6 месяцев, а для проекта «Восток» срок поставки составляет 12 месяцев."
    material = "Для проекта «Восток» срок поставки составляет 6 месяцев, а для проекта «Север» срок поставки составляет 12 месяцев."
    quote = "срок поставки составляет 12 месяцев"
    assert not context.compatible_fact_scopes(context.fact_scopes(source, quote), context.fact_scopes(material, quote))


@pytest.mark.parametrize(("other", "same"), [("не позже 10:00", True), ("не раньше 10:00", False), ("не позднее 11:00", False)])
def test_explicit_bounds_normalize_synonyms_and_keep_distinct_limits(other, same):
    quote = "копирование отчёта"
    before = context.fact_scopes(f"Завершаю {quote} не позднее 10:00.", quote)
    after = context.fact_scopes(f"Завершаю {quote} {other}.", quote)
    assert context.compatible_fact_scopes(before, after) is same


def test_lost_named_referent_is_unproven_for_binding_and_can_be_ambiguous_for_continuity():
    quote = "пересмотр плана поставки"
    source = context.fact_scopes(f"Проект «Север» требует {quote}.", quote)
    material = context.fact_scopes(f"Требует {quote}.", quote)
    assert not context.compatible_fact_scopes(source, material)
    assert context.compatible_fact_scopes(source, material, allow_unmarked_referent=True)


def test_orthography_is_ignored_only_when_examining_continuity():
    quote = "Объём выборки составляет пять записей."
    unaccented = "Объем выборки составляет пять записей!"
    decomposed = "Объе\u0308м  выборки составляет пять записей."
    for changed in (unaccented, decomposed):
        assert not context.fact_scopes(changed, quote)
        assert context.compatible_fact_scopes(context.fact_scopes(quote, quote, orthographic=True),
                                               context.fact_scopes(changed, quote, orthographic=True))
    assert context.fact_tokens("Величина −3,5 %") != context.fact_tokens("Величина 3,5 %")


@pytest.mark.parametrize(("participant_answer", "allowed"), [
    ("Руководитель утверждает бюджет по итогам сверки.", False),
    ("Я могу рекомендовать руководителю утверждать бюджет по итогам сверки.", False),
    ("Я утверждаю бюджет по итогам сверки.", True),
    ("Могу самостоятельно утверждать бюджет по итогам сверки.", True),
    ("Мне поручено утверждать бюджет по итогам сверки.", True),
])
def test_participant_source_must_attest_own_authority(strict_snapshot, strict_candidate, participant_answer, allowed):
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = participant_answer
    material = "Вы утверждаете бюджет по итогам сверки."
    strict_candidate["Материалы"][0]["Текст"] = material
    item = {**row({"kind": "participant_answer", "path": "/user_context/regular_tasks",
                   "quote": "бюджет по итогам сверки"}), "quote": material}
    if allowed:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [item]) == [item]
    else:
        with pytest.raises(supplements.SupplementReceiptError, match="/source/quote:SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY"):
            supplements.bind_sources(strict_snapshot, strict_candidate, [item])
