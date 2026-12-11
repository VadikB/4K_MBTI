"""Regression for the written candidate returned by the working provider."""
import pytest

from Api.cycle_execution_manifest import M5_BATTERY_PILOT_REVIEW_PACKAGES, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_source_calculations import division_findings, window_duration_findings
from tests.unit.test_m5_battery_v06_profile_fit import (
    DECISIONS, LIMITS, PROFILE, RULES, SPEC02, WORK, FitGateway, cases, evidence,
)


pytestmark = pytest.mark.unit
M03_WORKING_PROVIDER = (
    "Основание изменения: уточнённая оценка длительности одной операции — 0,65 рабочего дня на заявку при том же "
    "объёме 500 заявок и пяти рабочих днях. Значение 6,5 рабочих дней получено как 0,65 рабочего дня на заявку "
    "× 500 заявок = 325 человеко-дней суммарно; при доступных 15 человеко-днях (пять рабочих дней × три специалиста) "
    "средний срок закрытия заявки составляет 325 / 50 = 6,5 рабочих дней. Расчёт и последствия выполняет участник."
)
C3_WORKING_PROVIDER = ("Коллега 3: «Готов обсудить включение в конкретную проверку своей части: "
                       "окно — среда 10:00–13:00, длительность 4 часа. Условия и срок проверки определяю я».")


@pytest.mark.parametrize("document", [
    "500 заявок за пять рабочих дней. Средний выпуск 500 / 5 = 100.",
    "За 3 смены обработано 100 заявок. Среднее составило 100 / 3 = 33,3.",
    "За 5 дней обработано 1\u202f000 заявок. Среднее 1 000 ÷ 5 = 200.",
    "За 5 рабочих дней обработано 500 заявок. В другом потоке за смену по журналу измерено 112 завершённых заявок.",
    "Идентификатор A325/50, отчёт от 25/06/2025, код M05/03. Версия = 2.",
    "500 заявок за 5 рабочих дней. Работали две группы. 500/5 = 100. 100/2 = 50.",
])
def test_documented_calculations_identifiers_and_independent_measurements(document):
    assert division_findings(document) == []


def test_wrong_average_and_missing_basis_are_distinguished():
    assert division_findings("500 заявок за пять рабочих дней. Средний выпуск 500 / 5 = 112.") == [
        {"code": "battery_division_result", "expression": "500 / 5 = 112", "expected_result": "100"},
    ]
    expected = [{"code": "battery_division_basis", "expression": "325 / 50 = 6,5", "missing": ["50"]}]
    assert division_findings(M03_WORKING_PROVIDER) == expected
    assert division_findings(M03_WORKING_PROVIDER + " Ссылки C50 и M50/10/2025 номера не поясняют.") == expected
    assert division_findings("9 заявок. 9/3 = 3.") == [
        {"code": "battery_division_basis", "expression": "9/3 = 3", "missing": ["3"]},
    ]




@pytest.mark.parametrize("text", [
    "Для сверки окно — в среду 10:00–13:00, длительность 180 минут.",
    "Окно — среда 09:30–13:00, длительность 3,5 часа.",
    "Первый специалист доступен в окно — в среду 10:00–13:00. Длительность сверки другого специалиста 4 часа.",
    "Дежурство через смену: окно — 23:30–04:00, длительность 4 часа.",
])
def test_valid_intervals_and_unrelated_role_statements(text):
    assert window_duration_findings(text) == []
