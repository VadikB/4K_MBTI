"""M5 v0.4 with controlled gateways and an isolated PostgreSQL schema."""

import json
import os
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest

from Api.assessment_contexts import create_personalized_profile
from Api.cycle_execution_manifest import (
    BATTERY_V04_SCENARIO_182, BATTERY_V04_SCENARIO_183, BATTERY_V04_SCENARIO_CURRENT, BATTERY_V04_SCENARIO_PACKAGE,
    BATTERY_V04_SCENARIO_PATCH, ROOT, battery_scenario_ref, build_manifest, resolve_cycle_dependency, resolve_dependency,
)
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_preparation import prepare_next
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import resolve_configuration_catalog
from Api.m5_functional_generation_service import checksum as review_checksum, review_dispatches_match
from Api.m5_passport_generation import read_as_package
from Api.m5_scenario_runtime import build_c45, trace
from Api.assessment.presentation import participant_trace
from Api.m6_input_resolver_v2 import resolve as resolve_m6_handoff
from Api.m7_planning_package import load_rules, methodology_targets
from scripts.plan_specialist_program_release import (
    ADMISSION_EVIDENCE, BATTERY_V04_PACKAGE, BATTERY_V04_RUNTIME, build_trace,
    publish_admitted_catalog, publish_diagnostic_battery,
)
from tests.integration.test_m5_battery_scenario_db import PreparationGateway, ids, matched
from tests.unit.test_m5_pilot_review import CONSENT_CHECK, CONSENT_FIELD, PilotGateway


pytestmark = pytest.mark.integration
BANK = json.loads((BATTERY_V04_PACKAGE / "case-package.json").read_bytes())
SCENARIO = ROOT / BATTERY_V04_SCENARIO_CURRENT
SPEC08_LINK = "m5-material://M02/4"
REVIEW = ROOT / "assessment_definitions/prompts/m5_functional_passport/v7"
CURRENT_FRAGMENT = "Версия 4. Пакет проверен для 24 записей при ручной сверке. Автоматический запуск не проверялся."
RECIPIENT_CARD = "Карточка передачи показывает версию 3. Владелец карточки — координатор."
RECIPIENT_WINDOW = "Получатель доступен с 14:00 до 14:20. Можно подготовить черновик. Допуск ещё открыт."

MATERIALS = {
    1: {
        "P00": "На 9:00 получен неоднозначный запрос. Уточните его и согласуйте следующий рабочий шаг.",
        "M01": "Письмо заказчика. Нужно, чтобы после изменения сотрудники быстрее находили нужную карточку.",
        "M02": "Черновик. Предлагаемый ориентир — 8 из 10 поисков за две минуты. Контроль ещё не проводился.",
    },
    4: {
        "P00": "Обсудите с заказчиком возможные способы продолжить работу и выберите следующий шаг.",
        "M01": "Из-за ошибки в выгрузке заказчик не смог вовремя сверить данные перед встречей.",
        "M02": "Проверяющий подтвердил исправление в выгрузке от понедельника. Соседний участок не проверялся.",
        "M03": "Руководитель готов рассмотреть альтернативу. Повтор прежнего порядка заранее не согласован.",
        "M04": "Заказчик может выделить 15 минут на сверку. Дополнительные расходы требуют внешнего решения.",
        "M05": "Ошибку исправили, но время всё равно потеряно. Как предлагаете продолжить?",
    },
    7: {
        "P00": "Письменно объясните рабочее отклонение и обоснуйте дальнейшее решение по имеющимся материалам.",
        "M01": "Запись проверки. На тестовом участке удалось открыть средство и создать пробную запись.",
        "M02": "Из 12 сотрудников доступ имели 9. Полный рабочий результат за неделю зафиксирован у 3.",
        "M03": "Свидетельство принимающей стороны. Два показанных результата использованы. Остальные она не видела.",
        "M04": "Владелец сообщает, что при проверке использовались пробные данные. Практику всех сотрудников не проверяли.",
    },
    8: {
        "P00": "Обсудите с коллегами передачу текущей работы. Общий отсчёт — 14:00.",
        "M01": "Предыдущая передача шла через общую карточку. Получатель готовит следующий рабочий шаг.",
        "M02": f"[Актуальный профильный фрагмент]\n{CURRENT_FRAGMENT}\n\n"
               f"[Исходная карточка]\n{RECIPIENT_CARD}\n\n"
               f"[Окно и подготовка получателя]\n{RECIPIENT_WINDOW}\n\n"
               "[Остальные условия]\nАвтор доступен до 14:15. К 14:25 нужен статус подготовки. "
               "Исполнение требует внешнего допуска владельца процесса. Ответа пока нет.",
        "M03": "Автор сообщает, что актуальная версия — 4. Получатель видит в карточке версию 3 и просит уточнение.",
    },
    9: {
        "P00": "Уточните позицию руководителя и представьте профессиональную рекомендацию в рамках своего мандата.",
        "M01": "У команды уже есть очередь задач. Проверить работу новичка можно один раз в конце первой недели.",
        "M02": "В первом образце кандидат пропустил сверку. После замечания исправил её. Повторной независимой проверки не было.",
        "M03": "Руководитель: мне важно, сможет ли кандидат вести эту очередь самостоятельно. Каково ваше мнение?",
    },
}


def export(name, value):
    directory = os.environ.get("M5_V04_EVIDENCE_DIR")
    if directory:
        output = Path(directory) / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(value, ensure_ascii=False, default=str, indent=2) + "\n")


class V04Gateway(PilotGateway):
    def chat_with_trace(self, messages, **kwargs):
        result = super().chat_with_trace(messages, **kwargs)
        if ":generation:" not in kwargs["routing_key"]:
            return result
        body = self.calls[-1][2]
        number = int(body["case"]["CaseID"].split(".")[-1])
        candidate = json.loads(result.content)
        archive = os.environ.get("M5_V04_LEGACY_EVIDENCE_ZIP")
        if number not in MATERIALS and archive:
            with ZipFile(archive) as source:
                prior = json.loads(source.read(f"evidence05/v5/CASE.SPEC.{number:02d}/candidate.json"))
            for field in ("Материалы", "Активные персонажи", "Закрытые фиксированные факты"):
                assert candidate[field] == [] or len(candidate[field]) == len(prior[field])
                candidate[field] = prior[field]
        for material in candidate["Материалы"]:
            material["Текст"] = MATERIALS.get(number, {}).get(material["MaterialID"], material["Текст"])
            if number == 8 and material["MaterialID"] == "M02" and body["scenario_contract"].get("material_source"):
                material["Текст"] = material["Текст"].replace("[Актуальный профильный фрагмент]\n",
                                                               "[Актуальный профильный фрагмент]\nВерсия: 4\n")
                material["Текст"] += f" Адресная ссылка доступна получателю на чтение.\n{SPEC08_LINK}"
        if number == 1:
            facts = {"F04": "Целевой эффект — 8 из 10 поисков не дольше двух минут.",
                     "F05": "Причину задержки ещё не подтвердили. Зафиксированы три повторных поиска."}
            for fact in candidate["Закрытые фиксированные факты"]:
                fact["Текст"] = facts.get(fact["FactID"], fact["Текст"])
        result.content = json.dumps(candidate, ensure_ascii=False)
        return result

    def review_response(self, routing, payload, checks):
        for row in checks:
            if row["check_id"] == CONSENT_CHECK:
                row["evidence_paths"] = [CONSENT_FIELD]
        return super().review_response(routing, payload, checks)


def install_v04(connection):
    return publish_diagnostic_battery(
        connection, published_by=99, organization_id=10, catalog_id="specialist-battery-diagnostic",
        catalog_version="0.8-qa.4", idempotency_key="m5-v04-synthetic-184", decision_basis="SYNTHETIC QA", battery_v04=True,
        scenario_ref=battery_scenario_ref(BATTERY_V04_SCENARIO_CURRENT),
    )
