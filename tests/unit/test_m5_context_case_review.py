import json
from types import SimpleNamespace

import pytest

from Api import m5_context_case_review as review
from tests.context_case_review_fixture import context_reply, fragment


TASK = "Передайте согласованный перечень записей получателю."
MANDATE = "Для этой задачи я уполномочен согласовать реестр."
DENIAL = "Для этой задачи я не уполномочен согласовать реестр."
ORDER = "Согласуйте реестр от своего имени."


def controlled(sources, stage):
    user = sources["context"]["user_context"]["answer"]
    material = fragment(sources, "candidate", ORDER)
    simulation = sources["passport"].get("Симуляция")
    if material is None or MANDATE in user or simulation == "Мандат задан учебным поручением.":
        return None
    if simulation == "Мандат уточняется в AS.":
        category = "passport_uncertainty"
    else:
        category = "contradiction" if DENIAL in user else "insufficient_context"
    evidence = [item for item in (fragment(sources, "context", DENIAL), material) if item]
    return (category, "Право согласовать реестр", "Без мандата возникает присвоение полномочия.", evidence)


@pytest.mark.parametrize(("answer", "simulation", "task", "expected"), [
    (MANDATE, None, ORDER, "compatible"),
    ("В описании реестр называется перечнем. " + MANDATE, None, ORDER, "compatible"),
    (DENIAL, None, ORDER, "contradiction"),
    ("Руководитель согласует реестр. Я сверяю записи.", None, ORDER, "insufficient_context"),
    ("Для другой задачи я уполномочен согласовать реестр.", None, ORDER, "insufficient_context"),
    ("", "Мандат задан учебным поручением.", ORDER, "compatible"),
    ("", "Мандат уточняется в AS.", ORDER, "passport_uncertainty"),
    (DENIAL, None, "Передайте черновик реестра на согласование.", "compatible"),
])
def test_review_binds_controlled_conclusion_to_candidate_and_inputs(answer, simulation, task, expected):
    rule, prompt = review.load_rule()
    sources = {"passport": {"12 Задача": TASK, "Симуляция": simulation},
               "context": {"user_context": {"answer": answer}}, "selection": {},
               "candidate": {"materials": [{"id": "M01", "text": task}]}}
    gateway = SimpleNamespace(chat_with_trace=lambda messages, **_: context_reply(messages, classify=controlled))
    receipt = review.assess(rule=rule, operation_id="synthetic", stage="materials", sources=sources,
                            refs={"profile": "fixture"}, gateway=gateway, candidate_checksum="candidate-v1")
    assert rule == review.rule_ref()
    assert "присвоение чужих полномочий" in prompt
    assert receipt["candidate_checksum"] == "candidate-v1"
    if expected == "compatible":
        assert receipt["status"] == expected and not receipt["findings"]
    else:
        finding, = receipt["findings"]
        assert finding["kind"] == expected
        assert finding["requirement"]["quote"] == TASK
        assert finding["evidence"][-1] == {"path": "/candidate/materials/0/text", "quote": ORDER}
        if expected == "contradiction":
            assert finding["evidence"][0]["quote"] == DENIAL


def test_unbound_quote_is_a_technical_error():
    rule = review.rule_ref()
    sources = {"passport": {"12 Задача": TASK}, "context": {"user_context": {"answer": DENIAL}},
               "selection": {}, "candidate": {"order": ORDER}}

    def fabricated(messages, **_):
        response = context_reply(messages, classify=controlled)
        payload = json.loads(response.content)
        payload["findings"][0]["evidence"][0]["quote"] = "Выдуманная цитата"
        response.content = json.dumps(payload)
        return response

    receipt = review.assess(rule=rule, operation_id="synthetic", stage="materials", sources=sources,
                            refs={}, candidate_checksum="candidate-v1",
                            gateway=SimpleNamespace(chat_with_trace=fabricated))
    assert receipt["status"] == "technical_error"
    assert receipt["error_category"] == "ValueError"
    assert "findings" not in receipt
