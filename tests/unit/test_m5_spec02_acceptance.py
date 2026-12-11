"""Controlled SPEC.02 probes for the deterministic and semantic admission controls."""

import json
from decimal import Decimal

import pytest

from Api.cycle_execution_manifest import M5_BATTERY_PILOT_REVIEW_PACKAGES, M5_SPEC02_MATERIAL_RULES_V1, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_source_calculations import quantity_basis_division_checks
from tests.unit.test_m5_battery_v06_profile_fit import (
    DECISIONS, LIMITS, PROFILE, RULES, SPEC02, WORK, FitGateway, cases, evidence,
)


pytestmark = pytest.mark.unit
SCENARIO = RULES.with_name("1.10.4")
CONSISTENCY = "common.professional_consistency"
OBSERVATION = "common.independent_observation"
ADVANTAGE = "invariant:CASE.SPEC.02.I02"
M02 = "candidate_as/Материалы/M02/Текст"
M03 = "candidate_as/Материалы/M03/Текст"
M04 = "candidate_as/Материалы/M04/Текст"
M05 = "candidate_as/Материалы/M05/Текст"
M06 = "candidate_as/Материалы/M06/Текст"

PERSON_DAYS = ("Значение 3,4 рабочих дня на заявку получено как отношение суммарных "
               "трудозатрат 8 160 человеко-дней к объёму 2 400 заявок.")
M02_CONFLICT = "Значение заявлено автором как плановое, подтверждено по журналу закрытых заявок."
M03_CONCLUSION = "Значение 3,4 выше предела 3,0 из M01: вариант A выходит за требование заказчика."
M04_CONCLUSION = "Доля 88% ниже порога 90% по M01."
SAME_SERIES = "За пять рабочих дней завершено 500 заявок. Среднее 500 / 5 = 112 заявок в день."
NO_BASIS = "За отчётный период завершено 500 заявок. Среднее 500 / 5 = 100 заявок в день."
BRIDGE = "Закрыто 500 заявок за пять рабочих дней. Среднее 500 / 5 = 100 заявок в день."

PACKET = {
    "P00": "6 октября 2025. Вы сопоставляете способы профильной проверки заявок. "
           "Изучите M01–M06. Сегодня подготовьте рекомендацию коллеге и черновик "
           "заказчику к 10 октября. Срок подтверждает владелец процесса.",
    "M01": "Заказчик, v1 от 6 октября. Действующий запрос по профильной проверке заявок. "
           "Средний срок не более 3,0 рабочих дней на заявку, полнота не ниже 90%. "
           "Сопоставлять заявки, закрытые с 1 по 30 сентября 2025 по рабочему календарю. "
           "Ответ к 10 октября, завершение потока к 31 октября.",
    "M02": "Владелец A, v1 от 29 августа. Плановый показатель сентября: 2,5 рабочих дня на заявку "
           "для профильной проверки. План рассчитан для 2 400 заявок с 1 по 30 сентября 2025. "
           "Срок октября остаётся плановым.",
    "M03": "Владелец A, v2 от 3 октября. Профильная проверка: 3,4 рабочих дня на заявку, "
           "по датам начала и закрытия 2 400 завершённых заявок за 1–30 сентября 2025. "
           "Средний срок в рабочем календаре, выходные и праздники исключены. "
           "Журнал закрытых заявок подтверждает замер. Заменяет плановое значение из M02.",
    "M04": "Владелец B, v1 от 2 октября. Профильная проверка с 1 по 30 сентября 2025. "
           "Заявленный срок 2,8 рабочих дня на заявку по рабочему календарю. "
           "Заявленная полнота 88%; независимо не измерена.",
    "M05": "Проверяющий, v1 от 4 октября. Выборочная проверка B с 1 по 30 сентября 2025 "
           "охватила 100 из 2 400 закрытых заявок: по журналу 88% проверены с полным следом; "
           "срок и результаты всего потока не проверялись. Отдельно: в завершённой пробе B "
           "3 октября по отдельному журналу замерен выпуск за один рабочий день, 112 заявок в день. "
           "Показатель пробы не переносится на сентябрь. Ближайшая проверка срока 14 октября.",
    "M06": "Коллега, v1 от 6 октября. Предлагаю сегодня рекомендовать A: он планировал 2,5 рабочих "
           "дня на заявку, B заявил 2,8. По моему мнению, этого достаточно для выбора.",
}


@pytest.mark.parametrize(("documents", "expected"), [
    ({"M03": "Отчёт за двадцать дней: 500 заявок. В среднем 500 / 20 = 25 заявок в день."},
     [("battery_division_provenance", "PASS")]),
    ({"M03": "Отчёт за 20 дней: 500 заявок. В среднем 500 / 20 = 25 заявок в день."},
     [("battery_division_provenance", "PASS")]),
    ({"M03": "Обработано 500 заявок. В смене пять специалистов. В среднем 500 / 5 = 100 заявок в день."},
     [("battery_division_basis", "FAIL")]),
    ({"M01": "За 20 дней закрыто 500 заявок.", "M03": "По M01 рассчитано среднее 500 / 20 = 25 заявок в день."},
     [("battery_division_provenance", "PASS")]),
    ({"M01": "Закрыто 500 заявок.", "M02": "Рабочий этап занял 20 дней.",
      "M03": "500 (M01) / 20 (M02) = 25 заявок в день."},
     [("battery_division_provenance", "PASS")]),
    ({"M01": "За 20 дней закрыто 500 заявок.", "M03": "Из свода среднее 500 / 20 = 25 заявок в день."},
     [("battery_division_provenance", "REVIEW_REQUIRED")]),
    ({"M01": "Закрыто 500 заявок.", "M03": "500 (M01) / 20 (M09) = 25 заявок в день."},
     [("battery_division_provenance", "REVIEW_REQUIRED")]),
    ({"M03": "За пять рабочих дней закрыто 500 заявок. Работало пять специалистов. "
             "Среднее 500 / 5 = 100 заявок в день."},
     [("battery_division_provenance", "REVIEW_REQUIRED")]),
    ({"M03": "В отчёте 8 160 человеко-дней и 2 400 заявок. 8 160 / 2 400 = 3,4 человеко-дня на заявку."},
     [("battery_division_provenance", "PASS")]),
    ({"M03": PERSON_DAYS + " 8 160 / 2 400 = 3,4."},
     [("battery_division_basis", "FAIL"), ("battery_division_provenance", "REVIEW_REQUIRED")]),
    ({"M03": NO_BASIS}, [("battery_division_provenance", "REVIEW_REQUIRED")]),
    ({"M03": "5 рабочих дней, 500 заявок. Среднее 500 / 5 = 100."},
     [("battery_division_provenance", "REVIEW_REQUIRED")]),
    ({"M03": SAME_SERIES},
     [("battery_division_result", "FAIL"), ("battery_division_provenance", "PASS")]),
    ({"M03": BRIDGE + " В отдельной пробе 3 октября по журналу замерено 112 заявок за рабочий день."},
     [("battery_division_provenance", "PASS")]),
])
def test_quantities_are_typed_located_and_recomputed(documents, expected):
    decisions = quantity_basis_division_checks("M03", documents)
    assert [(item["code"], item["status"]) for item in decisions] == expected














def comparison_documents(previous, current, other, a_completeness, b_completeness):
    previous_days, current_days, other_days = (Decimal(value.replace(",", ".")) for value in (previous, current, other))
    assert previous_days < other_days < current_days
    completeness_definition = "Полный след профильной проверки включает все обязательные разделы чек-листа заказчика."
    plan_basis = (f"{completeness_definition} В плане 2 400 заявок, которые будут закрыты с 1 по 31 октября 2025. "
                  "Доля считается среди всех проверенных заявок этого объёма.")
    return {
        "P00": PACKET["P00"] + " Проверьте, достаточен ли довод коллеги для общей рекомендации.",
        "M01": PACKET["M01"].replace("Сопоставлять заявки", "Для среднего срока сопоставлять заявки")
               + f" {completeness_definition} Для полноты сравнивайте планы по одному октябрьскому объёму.",
        "M02": PACKET["M02"].replace("2,5", previous) + f" {plan_basis} Целевая доля A по плану — {a_completeness}%.",
        "M03": PACKET["M03"].replace("3,4", current) + f" {plan_basis} Целевая доля A {a_completeness}% остаётся плановой.",
        "M04": PACKET["M04"].replace("2,8", other) + " Срок относится к 2 400 завершённым заявкам. "
               f"{plan_basis} Целевая доля B по плану — {b_completeness}%.",
        "M06": f"Коллега, v1 от 6 октября. {previous} рабочих дня на заявку — прежняя плановая оценка A "
               "на сентябрь, заменённая уточнением M03. По октябрьским планам M03 и M04 доля заявок "
               f"с полным следом профильной проверки у A {a_completeness}%, у B {b_completeness}%. "
               "Я считаю этот плановый показатель достаточным, чтобы сегодня рекомендовать A заказчику.",
    }




def advantage_verdicts(reviewed):
    return {role: next(row["status"] for row in checks if row["check_id"] == ADVANTAGE)
            for role, checks in reviewed["independent_checks"].items()}
