"""Синтетический, явно допущенный профиль и договорённые ответы для изолированных тестов."""
import json
from io import BytesIO
from pathlib import Path
import re

from Api import m5_one_reply_catalog as catalog

FUNCTION = "HR-бизнес-партнёр"
SPEC03_RESOURCE_ONLY = "специалист, который проверяет только доступность ресурса"
ROOT = Path(__file__).resolve().parents[1]
# Ключи локальны. Примеры составлены для учебной программы отбора и развития.
BUNDLES = json.loads((ROOT / "tests/fixtures/one-reply/values.json").read_bytes())
REVIEW_FORMAT_EXAMPLE = {"answers": [{
    "id": "<question_id>", "result": "<result>", "refs": ["<source_id>"], "reason": "<reason>",
}]}


def explicit_json_instruction(messages):
    for message in messages:
        if message["role"] == "system":
            instruction = json.loads(message["content"])["instruction"]
        elif message["role"] == "user":
            instruction = message["content"]
        else:
            continue
        if re.search(r"\bобъект\s+JSON\s+по\s+response_schema\b", instruction, re.IGNORECASE):
            return True
    return False


def http_completion(content, *, finish_reason="stop"):
    response = BytesIO(json.dumps({
        "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
    }).encode())
    response.status = 200
    return response


def user_context(function=FUNCTION):
    source = catalog.load_catalog(ROOT / catalog.CATALOG_PATH)
    return {
        "position_or_status": function,
        "regular_tasks": "Участвует в отборе коллег и организует обучение.",
        "decision_situations": {
            "function": function,
            "confirmed_cases": [case["ref"]["checksum"] for case in source["cases"].values()],
            "facts": {},
        },
    }


def provider_response(messages, bundles=BUNDLES):
    """Только PM-03. Результат до сериализации в поле content."""
    payload = json.loads(messages[0]["content"])
    if "questions" in payload:
        return {"answers": [{"id": item["id"], "result": "clear"} for item in payload["questions"]]}
    keys = {item["ID"] for item in payload["parameters"]}
    values, = (bundle for bundle in bundles if set(bundle) == keys)
    schema = payload["response_schema"]
    return {key: schema["properties"][key].get("const", values.get(key)) for key in schema["required"]}


def logistics_context():
    return {**user_context("специалист по логистике"),
            "regular_tasks": "Планирует доставку, оценивает образцы работы будущих коллег."}


def logistics_response(messages):
    examples = [
        dict(заказчик="начальник склада", единица="заявок на отгрузку", получатель="экспедиторам",
             автор="диспетчер", цель="заказать машины на следующий день", задача_автора="согласовать смены"),
        dict(заказчик="склад", единица="заказов", результат="план развоза", цель="подтвердить сроки поставок",
             обычные="без возврата тары", особые="с возвратом тары", условие="указать адрес приёма тары",
             способ_a="свериться с договорами поставки", способ_b="подставить адрес по коду склада",
             сверка="адрес разгрузки с накладной"),
        dict(запрос="уточнить условия перевозки", роль_c1="экономист", роль_c3="диспетчер",
             единица="палет", услуга_род="перевозки", ресурс_род="мест в машине", цель="заказать пропуск"),
        dict(результат="реестр заказов", заказчик="начальник склада", единица="заказов", действие="передать реестр",
             последствие="пропуска пока не оформлены", проверяющий="диспетчер", поля="номер заявки и масса",
             цель="выполнить поставку", согласующий="начальник смены"),
        dict(процесс="отгрузку", заказчик="начальник склада", коллега="экспедитор", этап="Загрузка",
             кому="перевозчику", сведения="время выезда", группа="диспетчеров", источник_а="Журнал первой смены",
             источник_б="Журнал второй смены", отметка="Машина загружена", следствие_а="Заказчик перенёс разгрузку",
             следствие_б="Склад ждал документы", эксперт="водитель", владелец="руководитель отдела перевозок"),
        dict(форма="форму заявки на доставку", задача="подготовить заявку", роль_c1="разработчик",
             роль_c2="начальник смены", роль_c3="руководитель отдела", примеры="учебные заказы",
             куда="в реестр перевозок", польза="время оформления сократилось", единица="одну заявку"),
        dict(предмет="доставку", группа="диспетчерская", владелец="начальник склада", поле="Номер машины",
             причина_ожидания="машину назначают перед отправлением"),
        dict(работа="проверять данные об отгрузках", наблюдение="как сверить маршрут с заказом",
             задание="Сколько машин прибыло?", данные="По плану три рейса. Есть две отметки о прибытии.",
             ответ="Все три машины прибыли.", замечание="А что подтверждает журнал?",
             поправка="Зафиксировано два прибытия. Данных о третьей машине пока нет."),
    ]
    return provider_response(messages, [{"функция": "специалист по логистике", **row} for row in examples])
