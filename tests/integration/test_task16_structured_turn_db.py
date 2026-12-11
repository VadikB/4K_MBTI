"""HTTP-повтор синтетического хода №39 на закреплённой батарее 1.8.4."""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from Api import m5_scenario_runtime as runtime
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_spec03_dialogue_handoff import present_next
from tests.integration.test_specialist_pilot_release_db import release_db


pytestmark = pytest.mark.integration
ARCHIVE = json.loads((Path(__file__).parents[1] / "fixtures/m5/spec03_assignment_39.json").read_text())
REPLY = "Сверю первую часть по актуальной вводной в своём рабочем окне."
AUDIENCE_COMPLETION = "SCENARIO_AUDIENCE_COMPLETION"
AUDIENCE_CLARIFICATION = (
    "Не удалось определить, кому адресован вопрос. Отправьте его отдельным сообщением и начните с имени адресата."
)
SPLIT_QUESTIONS = {
    "C1": "Коллега 1, сможете сверить журнал с 10:00 до 12:00? Какие данные вам нужны?",
    "C3": "Коллега 3, сможете проверить итоговый свод? В какую папку загрузить результат?",
}


class ReplayGateway(TurnGateway):
    def __init__(self):
        super().__init__({"E03_REPLY": matched(speaker_ids=["C1"])}, control="CONTINUE", responses={"C1": REPLY})
        self.archived_responses = dict(ARCHIVE["provider_responses"])
        self.completion_fragments = None
        self.completion_raw = None
        self.marked = False
        self.call_count = 0

    def chat(self, messages, **kwargs):
        self.call_count += 1
        request = json.loads(messages[-1]["content"])
        condition = request.get("condition")
        if request.get("message") == ARCHIVE["command"]["content"]:
            if isinstance(condition, str):
                return self.archived_responses["SCENARIO_AUDIENCE"]
            if isinstance(condition, dict) and "finish" in condition:
                return self.archived_responses["SCENARIO_CONTROL"]
        if isinstance(condition, dict) and "audience_completion" in condition:
            if self.completion_raw is not None:
                return self.completion_raw
            assert self.completion_fragments is not None
            raw = json.dumps({"basis": "Синтетические полные границы адресованных фрагментов",
                              **matched(fragments=self.completion_fragments)}, ensure_ascii=False)
        else:
            raw = super().chat(messages, **kwargs)
        if self.marked and "response_contract" in request:
            return json.dumps({"type": "json_object", **json.loads(raw)}, ensure_ascii=False)
        return raw


def _command(text):
    return {"request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text}


def _send(http, path, command):
    response = http.post(path, json=command)
    assert response.status_code == 200, response.text
    return response.json()


def _trace(release_db, as_id):
    with release_db() as db:
        return runtime.trace(db, as_id)


def _sent(attempt):
    return json.loads(attempt["sent_json"]["messages"][-1]["content"])


def _assert_audience_clarification(event, rule_id=AUDIENCE_COMPLETION):
    assert event["event_type"] == "character_response"
    payload = event["payload_json"]
    assert payload["speaker_id"] == "FACILITATOR" and payload["recipient_ids"] == ["assessee"]
    assert payload["scenario_event_id"] == rule_id and payload["scenario_event_ids"] == []
    assert payload["response"] == AUDIENCE_CLARIFICATION
