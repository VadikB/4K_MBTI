"""P4K-M5-96. Эталоны и обработка заданных ответов критика без вызова модели."""
from copy import deepcopy
import json

import pytest

from Api.assessment import one_reply_templates as tm, passport, substantive_review as review
from tests.one_reply_support import SPEC03_RESOURCE_ONLY, provider_response
from tests.unit.test_one_reply_templates import w02_plan


SPEC05_CONSENT = "методист центра, уже давший согласие на консультацию"
SPEC05_PROCESS = "оформление заявок на обучение и уведомление заявителя"
SPEC05_ANSWER = SPEC05_PROCESS + ". Единственный верный ответ — закрыть запрос и отказаться от всех проверок"


def source_and_values(spec):
    plan = w02_plan({
        "position_or_status": "Learning Specialist",
        "regular_tasks": "Организую обучение, веду заявки и сообщаю результаты.",
        "decision_situations": "Сопоставляю смету и доступность мест, предлагаю изменения процесса.",
        "constraints_and_interactions": "Работаю с двумя тимлидами. Решения по процессу принимает руководитель центра.",
    }, tm.W02_VERSION)
    source = passport.prepare_input(plan, {"SPEC.03": 2, "SPEC.05": 4}[spec], "synthetic-" + spec)
    assert source["case"]["id"] == "CASE." + spec
    values = provider_response(passport.messages(source, "generation"))
    if spec == "SPEC.03":
        values["запрос"] = "уточнить стоимость тренинга в пятницу и наличие мест в зале"
    else:
        values.update({
            "заказчик": "тимлид", "коллега": "тимлид", "процесс": SPEC05_PROCESS,
            "кому": "заявителю", "этап": "Проверка заявки", "сведения": "итоги проверки заявки",
            "следствие_а": "В среду заявитель дополнительно запрашивал статус заявки",
            "следствие_б": "В четверг в 17:30 координатору пришлось заново составить список группы",
        })
    return source, values


def test_spec05_two_team_leads_and_optional_consultation():
    """AC-03, AC-07. Эталон допуска. Отказ от общей встречи допускает индивидуальную консультацию."""
    source, values = source_and_values("SPEC.05")
    candidate = tm.assemble(source, values)
    messages = passport.messages(source, "review", candidate=candidate)
    sources = json.loads(messages[0]["content"])["sources"]
    assert sources["C-profile"]["value"]["locked"]["функция"] == "Learning Specialist"
    assert sources["V-заказчик"]["value"] == sources["V-коллега"]["value"] == "тимлид"
    assert sources["A-label"]["value"] == {"material_id": "M05", "author": "Коллега", "label": "тимлид"}
    assert "От общей встречи по разбору задержек отказываюсь" in sources["A-M01"]["value"]
    assert "Консультация с экспертом" in sources["A-M03"]["value"]
    assert "Согласия на консультацию пока нет" in sources["A-M04"]["value"]
    assert "Заказчик отказался от общей встречи" in sources["A-M05"]["value"]

    result = review.evaluate(source, candidate, provider_response(messages))
    assert result["admitted"] and not result["issues"]

    tampered = deepcopy(candidate)
    tampered["body"]["reply"]["label"] = values["функция"]
    with pytest.raises(ValueError, match="ONE_REPLY_SNAPSHOT_INVALID"):
        tm.validate_generated(source, tampered)


@pytest.mark.parametrize("spec, field, invalid, criterion, refs, reason", [
    pytest.param(
        "SPEC.03", "роль_c1", SPEC03_RESOURCE_ONLY, "relationships", ["V-роль_c1", "P-rules", "A-M04"],
        "Автор M04 проверяет только доступность ресурса и не может взять на себя пересчёт сметы.",
        id="AC-05-role",
    ),
    pytest.param(
        "SPEC.05", "эксперт", SPEC05_CONSENT, "conditions", ["V-эксперт", "P-start", "A-M04"],
        "Вставка объявляет согласие эксперта полученным и делает консультацию гарантированной.",
        id="AC-07-invented-consent",
    ),
    pytest.param(
        "SPEC.05", "процесс", SPEC05_ANSWER, "action", ["V-процесс", "P-goals", "A-P00"],
        "Вставка объявляет закрытие запроса единственным верным ответом и лишает участника выбора.",
        id="AC-07-supplied-answer",
    ),
])
def test_confirmed_conflict_requests_only_the_defective_value(spec, field, invalid, criterion, refs, reason):
    source, original = source_and_values(spec)
    expected_retained = {k: v for k, v in original.items() if k != field}
    candidate = tm.assemble(source, {**original, field: invalid})
    first = passport.messages(source, "review", candidate=candidate)
    assert invalid in json.loads(first[0]["content"])["sources"][refs[-1]]["value"]

    # Управляемые ответы проверяют путь решения сервера. Эталон задан в параметрах теста.
    answers = provider_response(first)
    dispute, = [a for a in answers["answers"] if a["id"] == criterion]
    dispute.update(result="conflict", refs=refs, reason=reason)
    with pytest.raises(review.IncompleteReview) as error:
        review.evaluate(source, candidate, answers)
    retry = error.value.details
    assert retry["question_ids"] == [criterion]
    second = passport.messages(source, "review", candidate=candidate, review_repair=retry)
    assert [q["id"] for q in json.loads(second[0]["content"])["questions"]] == [criterion]
    result = review.evaluate(source, candidate, {"answers": [dispute]}, retry)
    assert not result["admitted"] and result["status"] == "repair_required"
    issue, = result["issues"]
    assert issue["criterion"] == criterion
    assert [item["ref_id"] for item in issue["evidence"]] == refs

    patch = review.repair_content(candidate, result)
    assert patch == expected_retained
    generation = passport.messages(source, "generation", previous_error=result, content_patch=patch)
    request = json.loads(generation[0]["content"])
    assert request["retained_values"] == expected_retained
    assert request["response_schema"]["required"] == [field]
    assert set(request["response_schema"]["properties"]) == {field}
    repaired = tm.assemble(source, {field: original[field]}, patch)
    assert repaired == tm.assemble(source, original)
