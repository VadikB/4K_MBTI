"""Управляемые ответы отделяют распознавание предложения от выдачи M04."""

from copy import deepcopy

import pytest

from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.m5_battery_scenario import plan_turn
from Api.m5_rule_engine import CharacterReply, DeepSeekSemanticAdapter
from tests.unit.test_p4k08_spec03_context import (
    PUBLIC_FACT,
    PUBLIC_UPDATE,
    ROLES,
    ControlledAdapter,
    spec03,
)


# Контрольная реплика из spec.tsv. Исторический запрос модели проверяется отдельно.
PROPOSAL = "Предлагаю параллельно сверить состав и условия поддержки, затем собрать расчёт. Кто готов взяться за свою часть?"
AGREEMENT = "Согласен."


class PlanningAdapter(ControlledAdapter):
    def __init__(self, text, decisions, *, missing_response=None):
        super().__init__({
            "SCENARIO_CONTROL": ("CONTINUE", None),
            "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": ROLES}]}),
            **decisions,
        })
        self.calls = []
        self.update_request = None
        self.missing_response = missing_response

    def decide(self, *, rule, text, turn_id, context):
        self.calls.append(rule["rule_id"])
        if rule["rule_id"] == "E01_UPDATE":
            adapter = DeepSeekSemanticAdapter(DeepSeekGateway(api_keys=[]))
            _, self.update_request = adapter._request(rule, text, context)
        return super().decide(rule=rule, text=text, turn_id=turn_id, context=context)

    def respond(self, *, material, character, text, turn_id, context):
        speaker = character["character_id"]
        self.calls.append(f"respond:{speaker}")
        if speaker == self.missing_response:
            return CharacterReply("UNKNOWN", "", "controlled")
        return super().respond(material=material, character=character, text=text, turn_id=turn_id, context=context)


def _matched_speakers(speakers):
    return "MATCH", {"speaker_ids": speakers}


def _plan(spec03, state, text, decisions, *, turn_id, missing_response=None):
    adapter = PlanningAdapter(text, decisions, missing_response=missing_response)
    plan = plan_turn(spec03, state, text=text, turn_id=turn_id, semantic=adapter, character=adapter)
    return plan, adapter


def _start(spec03, turn_id, message):
    design = spec03["runtime_rules"]["battery_scenario"]
    return {
        "disclosed_materials": list(design["start_ids"]),
        "dialogue_history": [{
            "turn_id": turn_id, "speaker_type": "assessee", "speaker_id": "assessee", "content_text": message,
        }],
    }


@pytest.mark.parametrize(("feedback", "missing_response", "expected_speakers", "expect_delivery"), [
    pytest.param({}, None, set(), False, id="no-feedback"),
    pytest.param({"E03_REPLY": _matched_speakers(["C1", "C2"])}, None, {"C1", "C2"}, False,
                 id="one-colleague-not-selected"),
    pytest.param({"E03_REPLY": _matched_speakers(ROLES)}, "C3", {"C1", "C2"}, False,
                 id="one-selected-colleague-has-no-reply"),
    pytest.param({"E03_REPLY": _matched_speakers(["C1", "C2"]), "E04_BOUNDARY": _matched_speakers(["C3"])},
                 None, set(ROLES), True, id="complete-feedback-including-boundary"),
])
def test_spec03_delivery_and_transfer_depend_on_actual_colleague_responses(
    spec03, feedback, missing_response, expected_speakers, expect_delivery,
):
    start = _start(spec03, "h1", PROPOSAL)
    first, adapter = _plan(spec03, start, PROPOSAL, {
        "E01_UPDATE": _matched_speakers(ROLES), **feedback,
    }, turn_id="h1", missing_response=missing_response)

    assert first.decisions["E01_UPDATE"][1].details == {"speaker_ids": ROLES}
    assert {reply.speaker for reply in first.replies} == expected_speakers
    assert all(adapter.calls.index("E01_UPDATE") < index
               for index, name in enumerate(adapter.calls) if name.startswith("respond:"))
    assert "M04" not in start["disclosed_materials"]

    if expect_delivery:
        update, = first.deliveries
        assert (update["id"], update["delivery_id"], update["speaker_ids"], update["audience"]) == (
            "E01_UPDATE", "M04", ["C2"], "assessee",
        )
        assert update.get("recipient_ids", ["assessee"]) == ["assessee"]
        assert next(reply for reply in first.replies if reply.speaker == "C3").occurred_rule_ids == ("E04_BOUNDARY",)
    else:
        assert not first.deliveries

    # Повторный ход использует предъявленные материалы, сформированные первым планом.
    available = [*start["disclosed_materials"], *(rule["delivery_id"] for rule in first.deliveries)]
    state = {**start, "disclosed_materials": available}
    if expect_delivery:
        repeat, adapter = _plan(spec03, state, PROPOSAL, {
            "E01_UPDATE": _matched_speakers(ROLES),
            "E03_REPLY": _matched_speakers(ROLES),
        }, turn_id="repeat")
        assert not repeat.deliveries
        assert "E01_UPDATE" not in adapter.calls

    fifth, adapter = _plan(spec03, state, PUBLIC_UPDATE, {
        "E02_TRANSFER": ("MATCH", {"recipient_ids": ["C2"], "text": PUBLIC_FACT}),
        "E03_REPLY": _matched_speakers(ROLES),
    }, turn_id="h5")
    assert not fifth.deliveries
    if expect_delivery:
        (rule, transfer), = fifth.transfers
        assert (rule, transfer.sender_id, transfer.recipient_ids, transfer.text) == (
            "E02_TRANSFER", "assessee", tuple(ROLES), PUBLIC_FACT,
        )
        assert adapter.messages == dict.fromkeys(ROLES, PUBLIC_UPDATE)
        assert all("M04" not in materials for materials in adapter.known_materials.values())
    else:
        assert "E02_TRANSFER" not in fifth.decisions
        assert not fifth.transfers


def test_spec03_update_model_request_excludes_current_replies_and_supplied_answers(spec03):
    state = _start(spec03, "h1", PROPOSAL)
    _, adapter = _plan(spec03, state, PROPOSAL, {
        "E01_UPDATE": _matched_speakers(ROLES), "E03_REPLY": _matched_speakers(ROLES),
    }, turn_id="h1")
    request = adapter.update_request
    assert request["message"] == PROPOSAL
    assert request["factual_context"]["state"]["prior_turns"] == []
    assert "M04" not in request["factual_context"]["data"]["public_materials"]
    condition = request["condition"]
    passport = next(rule["passport"] for rule in spec03["runtime_rules"]["battery_scenario"]["events"]
                    if rule["id"] == "E01_UPDATE")
    assert condition["participant_trigger"] == passport["При каком условии"]
    assert condition["allowed_speakers"] == ROLES
    assert "passport_rule" not in condition
    assert "Что происходит" not in str(condition)
    assert "проверит сервер позднее" in condition["instruction"]
    assert "адресной выдачи материала" in condition["instruction"]
    assert "отклик" in condition["instruction"]
    assert request["response_contract"]["details_by_code"] == {"MATCH": {"required": ["speaker_ids"]}}
    assert set(request) == {"condition", "allowed_codes", "message", "factual_context", "response_contract"}


def test_spec03_agreement_no_match_does_not_schedule_update_with_feedback(spec03):
    plan, adapter = _plan(spec03, _start(spec03, "h1", AGREEMENT), AGREEMENT, {
        "E01_UPDATE": ("NO_MATCH", None), "E03_REPLY": _matched_speakers(ROLES),
    }, turn_id="h1")
    assert adapter.update_request["message"] == AGREEMENT
    assert plan.decisions["E01_UPDATE"][1].code == "NO_MATCH"
    assert {reply.speaker for reply in plan.replies} == set(ROLES)
    assert not plan.deliveries


def test_spec03_update_requires_occurred_reply_when_rule_needs_confirmation(spec03):
    spec03 = deepcopy(spec03)
    rules = spec03["runtime_rules"]["battery_scenario"]["events"]
    reply_rule = next(rule for rule in rules if rule["id"] == "E03_REPLY")
    reply_rule["reply_confirmation"] = "Подтверждена проверка своей части."
    plan, _ = _plan(spec03, _start(spec03, "h1", PROPOSAL), PROPOSAL, {
        "E01_UPDATE": _matched_speakers(ROLES),
        "E03_REPLY": _matched_speakers(ROLES),
        "E03_REPLY:confirmed:C1": ("MATCH", None),
        "E03_REPLY:confirmed:C2": ("MATCH", None),
    }, turn_id="h1")
    c3_reply = next(reply for reply in plan.replies if reply.speaker == "C3")
    assert c3_reply.rule_ids == ("E03_REPLY",)
    assert c3_reply.occurred_rule_ids == ()
    assert not plan.deliveries
