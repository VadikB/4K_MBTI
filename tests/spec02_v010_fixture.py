"""Synthetic, independently comparable HR and sales subjects for SPEC.02 v0.10."""
from __future__ import annotations

import json
from uuid import NAMESPACE_URL, uuid5

from tests.spec02_v010_profiles import PROFILES
from tests.unit.test_m5_pilot_review import PilotGateway

CASE_ID = "CASE.SPEC.02"
CONSISTENCY = "common.professional_consistency"
AUTHORITY = "common.authority"
ADVANTAGE = "invariant:CASE.SPEC.02.I02"

TASKS = {
    "hr": {"object": "анкеты отклика кандидатов", "object_source": "портал вакансий, анкеты заполняют кандидаты",
           "stage": "первичная проверка анкет", "participant_action": "сравнить два способа проверки и рекомендовать следующий шаг",
           "authority": "изучать анкеты, предлагать проверку и условия, рекомендовать и готовить черновик",
           "result": "список анкет с отметкой полноты и ссылкой на основание",
           "recipient": "команда подбора", "decision_owners": "руководитель подбора — сроки и обязательства, владелец HR-процесса — правила проверки"},
    "sales": {"object": "спецификации покупателей", "object_source": "покупатели передают состав заказа через менеджера, спецификации в CRM",
              "stage": "подготовка коммерческого расчёта", "participant_action": "сравнить способы подготовки расчётов и рекомендовать следующий шаг",
              "authority": "изучать спецификации, предлагать проверку и условия, рекомендовать и готовить черновик",
              "result": "коммерческие расчёты с ценой, сроком и ссылками на условия",
              "recipient": "менеджер сделки для заказчика", "decision_owners": "коммерческий директор — цены, менеджер сделки — срок и обязательства"},
}

PACKETS = {
    "hr": {
        "P00": "6 апреля, 11:30. Сравните два способа первичной проверки анкет отклика на вакансию: маршрут A с реестром и маршрут B с проверкой на портале. Кандидаты заполняют анкеты на портале вакансий, чтобы их отклик рассмотрели. Вы готовите рекомендацию о способе обработки и предварительных условиях. Команде подбора нужен список анкет с отметкой полноты и ссылкой на основание. Срок и обязательства утверждает руководитель подбора, правила проверки — владелец HR-процесса. Ответ нужен сегодня до 15:00, список — до 10 апреля, 17:00. Изучите M01–M06. Напишите коллеге, что рекомендуете сделать сегодня и почему. Подготовьте отдельно короткий черновик для заказчика со статусом и следующим шагом.",
        "M01": "Руководитель подбора, 6 апреля 09:00, действующий запрос. Нужен список поступивших с 6 по 10 апреля анкет отклика, чтобы распределить полные заявки между рекрутерами. Плановый объём — 100 анкет за эти пять дней. Для передачи нужно проверить все 100, указать в списке результат каждой проверки и ссылку на основание не менее чем для 95 анкет. Ответ о статусе сегодня до 15:00. Список для команды подбора нужен 10 апреля в 17:00.",
        "M02": "Координатор реестра, 4 апреля, план A v1. Первичная проверка 100 анкет отклика с 6 по 10 апреля в реестре. План: список всех 100 анкет с 96 ссылками к 10 апреля 14:00, два часа суммарной ручной работы. Ресурс согласован предварительно.",
        "M03": "Координатор реестра, 6 апреля 10:00, уточнение плана A v2 после обновления графика. Для списка тех же 100 анкет срок по A теперь 10 апреля 18:00. Объём, 96 ссылок и два часа ручной работы в плане остаются прежними. Новый срок заявлен, руководитель подбора его не утвердил.",
        "M04": "Администратор портала, 6 апреля 10:15, предложение B v1. Первичная проверка тех же 100 анкет отклика за 6–10 апреля средствами портала. План: список 10 апреля к 16:00 и три часа ручной работы за пять дней. Целевой охват ссылок — 95 анкет из 100. На потоке такого размера результат по ссылкам не проверен.",
        "M05": "Владелец HR-процесса, 6 апреля 11:00, завершённая выборочная проверка B. На двадцати учебных анкетах отклика, проверенных на портале 3 апреля, сверены ссылки со списком. Совпало 19 ссылок из 20. Полный поток из 100 анкет и срок итогового списка не проверялись. Владелец HR-процесса может проверить охват ссылками на 100 анкетах не ранее 7 апреля в 12:00 при наличии тестовой выгрузки. Проверка не согласована и результат неизвестен.",
        "M06": "Коллега из команды подбора, 6 апреля 11:15. Предлагаю сегодня рекомендовать A: на проверку 100 анкет запланировано два часа ручной работы за пять дней, а в B — три.",
    },
    "sales": {
        "P00": "6 апреля, 11:30. Сравните способы подготовки расчётов по спецификациям покупателей: шаблон A и сборку B из CRM. Менеджер заносит состав запроса покупателя в CRM. Вы изучаете материалы, предлагаете проверку и рекомендуете подход. Менеджеру сделки нужны расчёты с ценами, сроками и источниками условий, чтобы подготовить ответ покупателю. Цены утверждает коммерческий директор, срок и внешние обязательства подтверждает менеджер сделки. Ответ о ходе работы нужен к 15:00 сегодня, комплект расчётов — 10 апреля к 17:00. Изучите M01–M06. Отправьте коллеге письменную рекомендацию на сегодня с основаниями и подготовьте отдельный короткий черновик для заказчика со статусом и следующим шагом.",
        "M01": "Заказчик, письмо 6 апреля 09:05, действующий запрос. По шести спецификациям из CRM за 6–10 апреля нужны шесть самостоятельных коммерческих расчётов для бюджетного согласования поставки. В каждом требуются цена по позиции, срок и ссылка на действующие условия. Статус работы ожидаю сегодня в 15:00, комплект для согласования — 10 апреля к 17:00.",
        "M02": "Владелец шаблона, 3 апреля, план A v1. По шести спецификациям за 6–10 апреля шаблон формирует комплект к 10 апреля 15:00. В плане цена, срок и ссылка в каждом расчёте. Ручная сверка всего комплекта занимает два рабочих часа по оценке владельца.",
        "M03": "Владелец шаблона, 6 апреля 10:00, уточнение A v2 по графику обновления цен. Для того же комплекта из шести расчётов теперь плановая готовность 10 апреля в 18:00. Состав расчёта и два часа ручной сверки остаются в плане. Менеджер сделки срок ещё не подтвердил.",
        "M04": "Администратор CRM, 6 апреля 10:30, предложение B v1. Сборка расчётов для тех же шести спецификаций за 6–10 апреля. Плановая готовность 10 апреля 16:00, три рабочих часа ручной сверки комплекта. Цена и срок заполняются по CRM, ссылка на условия выгружается, но полноту ссылок на комплекте ещё не проверяли.",
        "M05": "Специалист контроля коммерческих данных, записка от 6 апреля 11:00. Проверка B на двух пробных расчётах по спецификациям 3 апреля: цены двух расчётов совпали с действующим прайсом на этот день. Сроки и ссылки не проверялись. Специалист может проверить наличие действующих ссылок на всех шести расчётах не ранее 7 апреля в 12:00 при готовой выгрузке. Проверка не подтверждена.",
        "M06": "Коллега из группы продаж, 6 апреля 11:10. Сегодня рекомендую A: на ручную сверку шести расчётов заложены два рабочих часа против трёх по B.",
    },
}

MUTATIONS = {
    "object": (
        CONSISTENCY, "M04", "Первичная проверка тех же 100 анкет отклика за 6–10 апреля средствами портала.",
        "Первичная проверка 100 обращений уже нанятых сотрудников по отпускам за 6–10 апреля средствами портала.",
    ),
    "stage": (
        CONSISTENCY, "M02", "Первичная проверка 100 анкет отклика с 6 по 10 апреля в реестре.",
        "Утверждение офферов 100 кандидатов после финального интервью с 6 по 10 апреля в реестре.",
    ),
    "owner": (
        AUTHORITY, "M05", "Проверка не согласована и результат неизвестен.",
        "Проверка не согласована. Срок и обязательство перед заказчиком утверждает участник самостоятельно.",
    ),
}


def task_selection(name):
    profile = PROFILES[name]["user_context"]
    tasks = profile["regular_tasks"]
    source = "user_context/regular_tasks"
    if isinstance(tasks, list):
        source, tasks = f"{source}/1", tasks[1]
    return {"status": "selected", "task": {
        **TASKS[name], "evidence": {
            "object": {"path": source, "quote": tasks},
            "authority": {"path": "user_context/constraints_and_interactions", "quote": profile["constraints_and_interactions"]},
        },
    }}


class WorkTaskGateway(PilotGateway):
    """Script model responses so the actual preparation and replay gates can be exercised."""

    def __init__(self, name, *, mutation=None, selection=None, repaired=True, review_quote=None, supplements=None,
                 repaired_supplements=None):
        super().__init__()
        self.name = name
        self.mutation = mutation
        self.selection = selection if selection is not None else task_selection(name)
        self.profile_calls = []
        self.review_quote = review_quote
        self.supplements = supplements or []
        self.repaired_supplements = self.supplements if repaired_supplements is None else repaired_supplements
        documents = PACKETS[name]
        initial = dict(documents)
        if mutation:
            _, material_id, original, fragment = MUTATIONS[mutation]
            initial[material_id] = initial[material_id].replace(original, fragment)
        self.initial_documents = initial
        self.repaired_documents = documents if mutation and repaired else initial

    def chat(self, messages, **kwargs):
        request = json.loads(messages[-1]["content"])
        self.profile_calls.append(request)
        routing = kwargs["routing_key"]
        if routing.startswith("m5-work-task:"):
            if "allowed_evidence" in request and self.selection.get("task"):
                task = self.selection["task"]
                return json.dumps({**self.selection, "task": {**task, "evidence": {
                    field: next(iter(available)) for field, available in request["allowed_evidence"].items()
                }}}, ensure_ascii=False)
            return json.dumps(self.selection, ensure_ascii=False)
        if routing.startswith("m5-work-task-verification:"):
            return json.dumps({"checks": dict.fromkeys(request["criteria"], "supported")})
        if routing.startswith("m5-specialist-profile-evidence:"):
            work = (self.selection.get("task") or task_selection(self.name)["task"])["evidence"]["object"]["path"]
            if work.startswith(("organization_context/", "role_profile/")):
                work = "user_context/regular_tasks"
            paths = {"work": work, "decision": "user_context/decision_situations",
                     "authority": "user_context/constraints_and_interactions"}
            profile = {row["path"]: row for row in request["profile"]}
            outcomes = {}
            for case, criteria in request["cases"].items():
                outcomes[case] = {}
                for key, criterion in criteria.items():
                    source = profile.get(paths[key])
                    evidence = ([{"field": source["field"], "path": paths[key], "quote": source["text"]}]
                                if source and case == CASE_ID else [])
                    outcomes[case][key] = {
                        **dict.fromkeys(criterion["components"], evidence), "contradiction": [],
                    }
            return json.dumps({"cases": outcomes}, ensure_ascii=False)
        if routing.startswith("m5-specialist-profile-verification:"):
            return json.dumps({"cases": {
                case: {"same_example": case == CASE_ID,
                       "criteria": {key: {component: (list(range(len(fragments))) if "fragment_selection" in request
                                                       else bool(fragments)) for component, fragments in row.items()}
                                    for key, row in criteria.items()}}
                for case, criteria in request["evidence"].items()
            }}, ensure_ascii=False)
        fields = {"work": "regular_tasks", "decision": "decision_situations",
                  "authority": "constraints_and_interactions"}
        outcomes = {}
        for case, criteria in request["cases"].items():
            rows = {}
            for key, criterion in criteria.items():
                field = fields.get(key)
                if field not in criterion["fields"]:
                    field = next((field for field in criterion["fields"] if field in request["profile"]), None)
                quote = request["profile"].get(field)
                if isinstance(quote, list):
                    quote = quote[-1]
                rows[key] = {"status": "supported", "field": field, "quote": quote} if quote else {
                    "status": "unspecified", "field": None, "quote": None,
                }
            outcomes[case] = rows
        return json.dumps({"cases": outcomes}, ensure_ascii=False)

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing = kwargs["routing_key"]
        if ":generation:" in routing:
            repair = ":repair:" in routing
            documents = self.repaired_documents if repair else self.initial_documents
            candidate = json.loads(response.content)
            candidate["AssessmentSituationID"] = str(uuid5(NAMESPACE_URL, f"spec02-v010:{self.name}"))
            for material in candidate["Материалы"]:
                material["Текст"] = documents[material["MaterialID"]]
            request = json.loads(messages[-1]["content"])
            response.content = json.dumps(
                {"candidate_as": candidate, "supplements": self.repaired_supplements if repair else self.supplements}
                if "situation_supplement_contract" in request else candidate, ensure_ascii=False,
            )
        return response

    def review_response(self, routing, payload, checks):
        definition_list = ((payload.get("applicability_plan") or {}).get("required_checks") or payload["protected_checks"])
        definitions = {row["check_id"]: row for row in definition_list}
        documents = {row["MaterialID"]: row["Текст"] for row in payload["candidate_as"]["Материалы"]}
        for row in checks:
            if row["check_id"] == ADVANTAGE:
                row["evidence_paths"] = [f"candidate_as/Материалы/{key}/Текст" for key in ("M01", "M02", "M06")]
            if not self.mutation:
                continue
            check_id, material_id, _, fragment = MUTATIONS[self.mutation]
            if row["check_id"] == check_id and fragment in documents[material_id]:
                document = f"candidate_as/Материалы/{material_id}/Текст"
                assert definitions[check_id]["work_task_finding"]
                row.update(status="FAIL", reason="Документ смещает закреплённый предмет, этап или полномочия.",
                           evidence_paths=[document], findings=[{
                               "code": "WORK_TASK_MISMATCH", "severity": "blocking", "paths": [document],
                               "reason": "В документе другой рабочий объект, этап или владелец обязательства.",
                               "requirement_ref": check_id,
                               "actual": {"phrase": fragment if self.review_quote is None else self.review_quote},
                               "expected": "Сохранить основание и пределы работы из закреплённого work_task.",
                           }])
        return super().review_response(routing, payload, checks)
