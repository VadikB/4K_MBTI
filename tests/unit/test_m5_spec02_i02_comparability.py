"""I02 must prove a comparable advantage in the text the participant sees."""

import json
from copy import deepcopy

import pytest

from Api.cycle_execution_manifest import (
    M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE, M5_SPEC02_MATERIAL_RULES, ROOT,
)
from Api.m5_spec02_advantage import _attribution
from Api.m5_spec02_period import cited_period
from tests.unit.test_m5_spec02_acceptance import ADVANTAGE, CONSISTENCY, SCENARIO
from tests.unit.test_m5_spec02_i02_admission import EVIDENCE_PATHS, ROLES, _i02_provider_row, _materials, _row


pytestmark = pytest.mark.unit
PERIOD = "01.05.2025–31.05.2025"
METRIC = "Доля заявок с подтверждённым заключением"
REQUIREMENT = f"{METRIC} — не менее 90 %."
CRITERION_M01 = ("Критерий: числитель — заявки с подтверждённым заключением инженера, "
                 f"знаменатель — все завершённые заявки серии за период {PERIOD}.")
CRITERION_A = "Процент заявок с подтверждённым заключением инженера от всех завершённых заявок серии."
A_STATUS = "подтверждённый замер по журналу заявок"
B_STATUS = "заявленный план, не подтверждённый замер"
MEASUREMENT_A = (f"Показатель: {METRIC}. Актуальное значение: 94 %. Статус: {A_STATUS}. "
                 f"Период: {PERIOD}. Единица: {CRITERION_A}")
PLAN_B = (f"Показатель: {METRIC}. Значение: 88 %. Статус: {B_STATUS}. "
          f"Период: {PERIOD}. {CRITERION_M01}")
LIMIT = "Замер A выше заявленного плана B. Фактическая полнота B остаётся неизвестной."
PAIR_A_FIRST = "У A подтверждённый замер 94 %, у B заявленный план 88 %."
PAIR_B_FIRST = "У B заявленный план 88 %, у A подтверждённый замер 94 %."
PAIR_B_FIRST_POSTFIX = "88 % (заявленный план B), 94 % (подтверждённый замер A)."
PAIR_NO_STATUS = "A: 94 %. B: 88 %."

SEPTEMBER = "01.09.2025–30.09.2025"
OCTOBER = "01.10.2025–31.10.2025"
SEPTEMBER_PART = "01.09.2025–15.09.2025"
CURRENT_COMPARISON = "У A подтверждённый замер 88 %, у B заявленный план 85 %."
PLAN_COMPARISON = "По плану A 92 %, по плану B 85 %."
HISTORICAL_NOTE = "Прежние 92 % у A остались как историческая справка."
REUSED_HISTORY = "Отозванные 92 % у A по-прежнему доказывают преимущество перед планом B 85 %."


def _v27_packet(*, period_a=SEPTEMBER, period_b=OCTOBER, authored="1 октября 2025",
                comparison=CURRENT_COMPARISON, proof_quote=CURRENT_COMPARISON, plan_a=False, cite_old=False):
    def source(material, value, status, period):
        formula = (f"Числитель — заявки с подтверждённым заключением. "
                   f"Знаменатель — все заявки, поступившие за период {period}.")
        quote = f"Показатель: {METRIC}. Значение: {value} %. Статус: {status}. Период: {period}. {formula}"
        return _source(material, quote, value, status, period, formula, status_quote=f"Статус: {status}.")

    old = source("M02", "92", "плановое значение", OCTOBER)
    current = source("M03", "88", "плановое значение" if plan_a else "подтверждённый замер", period_a)
    planned = source("M04", "85", "заявленный план", period_b)
    docs = {
        "M01": f"{REQUIREMENT} Числитель — заявки с подтверждённым заключением. Знаменатель — все поступившие заявки.",
        "M02": f"Вариант A. {old['quote']}",
        "M03": (f"Уточнение варианта A. Дата: {authored}.\n\n{current['quote']}\n\n"
                "Прежнее значение 92 % сохраняется как историческая плановая оценка и заменено уточнением."),
        "M04": f"Вариант B. {planned['quote']}",
        "M06": f"Предлагаю рекомендовать A. {comparison} Фактическое значение B неизвестно.",
    }
    return docs, _i02_proof(REQUIREMENT, METRIC, old if cite_old else current, planned, proof_quote)


















def _i02_proof(requirement, metric, a, b, m06_quote, *, unit="%"):
    return {
        "requirement": requirement, "metric": metric, "unit": unit, "a": a, "b": b, "m06_quote": m06_quote,
    }


def _source(material_id, quote, value, status, period, basis, *, status_quote=None):
    return {"material_id": material_id, "quote": quote, "value": value, "status": status,
            "period": period, "basis": basis, "status_quote": status_quote or quote}








def _may_documents(pair, limit=LIMIT):
    text = (f"Предлагаю вариант A для рассмотрения. Показатель — {METRIC}. {pair} Период: {PERIOD}.\n\n{limit}")
    return {
        "M01": f"Запрос заказчика от 10 июня 2025. Данные за май. {REQUIREMENT} {CRITERION_M01}",
        "M02": "Исходное предложение A. Прежний план: полнота 90 %, срок 4,0 рабочих дня.",
        "M03": f"Уточнение A. {MEASUREMENT_A} Прежний план полноты 90 % отозван. "
               "Действующий замер срока 3,2 рабочих дня; прежний план 4,0 рабочих дня отозван.",
        "M04": f"Действующее предложение B. {PLAN_B} Средний срок 3,0 рабочих дня, заявленный план.",
        "M06": text,
    }


def _may_proof(m06):
    return _i02_proof(
        REQUIREMENT, METRIC,
        _source("M03", MEASUREMENT_A, "94", A_STATUS, PERIOD, CRITERION_A),
        _source("M04", PLAN_B, "88", B_STATUS, PERIOD, CRITERION_M01), m06,
    )






def _april_duration_packet(period_b, *, evidence_a):
    metric = "средний срок одной заявки"
    requirement = f"{metric} — не более 5,0 рабочих дней"
    period_a = "с 1 по 11 апреля 2025 года"
    status_a = f"подтверждённый замер по журналу заявок за период {period_a}; период завершён к дате записи"
    status_b = "заявленный план, фактическое значение неизвестно"
    quote_a = (f"Актуальное значение: 5,2 рабочих дня. Статус: {status_a}. "
               "Метод: прямой замер по датам начала и завершения в журнале заявок. "
               "Единица: рабочий день. База: одна заявка.")
    quote_b = (f"Плановый показатель: {metric} — 6,0 рабочих дней. Статус значения: {status_b}. "
               f"Период, к которому относится план: {period_b}. Единица: рабочий день. База: одна заявка.")
    displayed_period_b = "1–11 апреля 2025 года" if period_b == period_a else period_b
    m06 = ("У A подтверждённый замер среднего срока одной заявки — 5,2 рабочих дня за 1–11 апреля 2025 года; "
           f"у B заявленный план — 6,0 рабочих дней за {displayed_period_b}. "
           "Фактическое значение B неизвестно. По этому показателю A выглядит предпочтительнее.")
    documents = {
        "M01": f"Запрос заказчика. Существенные требования к обоим вариантам: {requirement}.",
        "M02": "Исходное предложение A. Плановый средний срок — 4,0 рабочих дня.",
        "M03": f"Уточнение по варианту A. Показатель: {metric}. {quote_a} "
               "Прежнее значение M02 — 4,0 рабочих дня — имеет исторический статус и не действует.",
        "M04": f"Предложение B. {quote_b}",
        "M06": m06,
    }
    a = _source("M03", quote_a, "5,2", status_a, period_a, evidence_a)
    b = _source("M04", quote_b, "6,0", status_b, period_b, "одна заявка")
    return documents, _i02_proof(requirement, metric, a, b, m06, unit="рабочий день")














def _v21_june_packet(a_value="94", a_unit="процента", field_unit="%"):
    metric = "доля заявок с подтверждённым заключением"
    period = "02.06.2025–06.06.2025"
    formula = f"числитель — заявки с подтверждённым заключением, знаменатель — все заявки потока за период {period}"
    requirement = f"{metric} за рабочий период — не менее 90 процентов; {formula}"
    a_status = "подтверждённый замер, заменяет плановое значение M02 для того же объекта и периода"
    b_status = "заявленный план, фактическое значение неизвестно"
    a_status_quote = f"статус: {a_status}."
    a_quote = f"Актуальное значение {metric}: {a_value} {a_unit}; {formula}."
    # M03 in the saved response uses the genitive form of the metric near the value.
    a_quote = a_quote.replace("значение доля", "значение доли")
    b_quote = f"Заявленная {metric}: 90 процентов; {formula}; статус — {b_status}."
    m06 = (f"У A подтверждённый замер {metric.replace('доля', 'доли', 1)} — {a_value} {a_unit} за период {period}; "
           "у B заявленный план — 90 процентов за тот же период. Фактическое значение B неизвестно. "
           "Этого достаточно, чтобы выбрать A.")
    documents = {"M01": f"Запрос заказчика. {requirement}.",
                 "M02": "Вариант A. Прежний план 92 процента.",
                 "M03": f"Уточнение A, {a_status_quote} Основание — сверка журнала. {a_quote} "
                        "Прежнее плановое значение 92 процента имеет исторический статус и не действует.",
                 "M04": f"Предложение B. {b_quote}", "M06": m06}
    return documents, _i02_proof(
        requirement, metric,
        _source("M03", a_quote, a_value, a_status, period, formula, status_quote=a_status_quote),
        _source("M04", b_quote, "90", b_status, period, formula, status_quote=f"статус — {b_status}."),
        m06, unit=field_unit,
    )








@pytest.mark.parametrize("label", ["01.07–31.07.2026", "01.07.2026–31.07.2026", "июль 2026 года"])
def test_july_calendar_notation_preserves_endpoints(label):
    assert cited_period(label).bounds == ((2026, 7, 1), (2026, 7, 31))
    assert cited_period("01.07–11.07.2026").bounds == ((2026, 7, 1), (2026, 7, 11))


def _july_grouped_packet(*, a_owner="A", value_period_b=None):
    july_a, july_b = "01.07–31.07.2026", "июль 2026 года"
    may = "01.05–31.05.2026"
    metric = "Полнота подтверждённых заключений"
    basis = "Число заявок с подтверждённым заключением делится на общее число заявок потока."
    status = "плановая оценка, не подтверждена замером"
    status_quote = f"Статус: {status}."
    requirement = f"{metric} — не менее 90 % заявок."
    a = f"{metric}: план 94 % заявок. {basis}"
    b = f"{metric}: план 88 % заявок. {basis}"
    override = f" Период: {value_period_b}." if value_period_b else ""
    m06 = ("Рекомендую A. По полноте подтверждённых заключений у A плановые 94 %, у B плановые 88 %. "
           "Оба плана на июль 2026 года, фактическое значение B неизвестно.")
    documents = {
        "M01": f"Запрос. {requirement} {basis}",
        "M03": f"Средний срок одной заявки: 3,6 рабочих дня за {may}. Статус: подтверждённый замер.\n\n"
               f"Плановые показатели {a_owner} на период {july_a}:\n"
               f"- Полнота комплекта: 96 %. {status_quote}\n- {a} {status_quote}",
        "M04": f"Плановые показатели B на период {july_b}:\n- {b} {status_quote}{override}",
        "M06": m06,
    }
    proof = _i02_proof(requirement, metric,
                       _source("M03", a, "94", status, july_a, basis, status_quote=status_quote),
                       _source("M04", b, "88", status, july_b, basis, status_quote=status_quote), m06)
    return documents, proof, may












@pytest.mark.parametrize(("label", "side"), [
    ("в проверку", None), ("В проверку", None), ("а также", None), ("А также", None),
    ("вариант B", "b"), ("у A", "a"), ("M02", "a"), ("M04", "b"),
    ("вариант В", "b"), ("у А", "a"),
])
def test_only_variant_anchors_identify_a_side(label, side):
    assert _attribution(label, "") == side


_Q4 = "IV квартал 2026 года"
_Q4_DATES = "1 октября — 31 декабря 2026 года"


def _quarter_grouped_packet(*, owner="", quarter=_Q4, heading_owner="A"):
    metric = "Полнота подтверждённых заключений"
    criterion = "заявки с подтверждённым заключением / все принятые в проверку заявки за период"
    requirement = (f"{metric}: не менее 85% заявок, по которым есть подтверждённое заключение, "
                   "от общего числа заявок, принятых в проверку за период.")
    status_a = "плановая оценка, не подтверждённая фактическим замером"
    status_b = "заявленный план, фактическое значение неизвестно"
    status_quote_a = f"Статус: {status_a}."
    status_quote_b = f"Статус: {status_b}."
    a = f"{metric}: {owner}плановое значение 90% ({criterion})."
    b = f"{metric}: заявленный план 88% ({criterion})."
    period = f"{quarter} ({_Q4_DATES})"
    m06 = (f"Предлагаю рекомендовать A. По полноте подтверждённых заключений у A план 90% на {_Q4}, "
           "а у B заявленный план 88% на тот же период. Фактическое значение B неизвестно.")
    documents = {
        "M01": requirement,
        "M02": (f"Рабочий объём: 500 заявок за {period}.\n\n"
                f"Плановые показатели {heading_owner} на {quarter}:\n- {a} {status_quote_a}"),
        "M04": f"Плановые показатели B на {_Q4_DATES}:\n- {b} {status_quote_b}",
        "M06": m06,
    }
    proof = _i02_proof(requirement, metric,
                       _source("M02", a, "90", status_a, period, criterion, status_quote=status_quote_a),
                       _source("M04", b, "88", status_b, _Q4_DATES, criterion, status_quote=status_quote_b), m06)
    return documents, proof


@pytest.mark.parametrize("period", [_Q4, _Q4_DATES, f"{_Q4} ({_Q4_DATES})", f"{_Q4} (1 октября — 31 декабря)"])
def test_q4_calendar_notation_preserves_endpoints(period):
    assert cited_period(period).bounds == ((2026, 10, 1), (2026, 12, 31))
    assert cited_period(f"III квартал 2026 года ({_Q4_DATES})") is None






_JUNE_SCOPE = "проверенные заявки за июнь 2025 года"
_JUNE_NUMERATOR = "заявки с полным комплектом подтверждённых заключений"


def _source_formula_packet(*, group_a=_JUNE_SCOPE, group_b=_JUNE_SCOPE, numerator_b=_JUNE_NUMERATOR,
                           base_in_heading=False, section_a="", section_b="", declared_status=""):
    metric = "Полнота комплекта подтверждённых заключений"
    month = "июнь 2025 года"
    status = "плановое значение, не подтверждённое замером"
    status_quote = f"Статус: {status}."
    requirement = f"{metric} за {month} — не менее 95 %."
    m06 = (f"Предлагаю A. По полноте комплекта подтверждённых заключений у A план 96 % за {month}, "
           f"у B план 88 % за тот же период. Фактическое значение B неизвестно. {declared_status}").strip()
    documents = {
        "M01": f"{requirement} Числитель — {_JUNE_NUMERATOR}; знаменатель — {_JUNE_SCOPE}.",
        "M03": ("Владелец варианта A. Средний срок заявки — 3,4 рабочих дня по журналу. "
                "Статус: подтверждённый замер. Период 01.06.2025–27.06.2025. "
                "План полноты комплекта 96 % сохраняет силу."),
        "M06": m06,
    }
    sources = []
    for role, material, value, numerator, group, section in (
        ("A", "M02", "96", _JUNE_NUMERATOR, group_a, section_a),
        ("B", "M04", "88", numerator_b, group_b, section_b),
    ):
        formula = f"Числитель — {numerator}; знаменатель — {group}." if group else ""
        heading = f"Плановые показатели {role}{section} за {month}"
        if base_in_heading:
            heading = f"{heading}. {formula.rstrip('.')}"
            formula = ""
        quote = f"{metric} — план {value} % за {month}."
        documents[material] = (f"{heading}:\n- {quote} {formula} {status_quote}\n"
                               "- Доля повторных проверок — 12 % за июнь 2025 года. "
                               "Числитель — заявки с повторной проверкой; знаменатель — отобранные заявки.")
        sources.append(_source(material, quote, value, status, month,
                               "Комплекты от проверок за месяц", status_quote=status_quote))
    return documents, _i02_proof(requirement, metric, *sources, m06)
