"""SPEC.08 generation and addressed knowledge through the real QA lifecycle."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest

from Api.m5_battery_preparation import prepare_next
from Api.m5_scenario_runtime import trace
from tests.integration.test_m5_battery_scenario_db import ids, matched
from tests.integration.test_m5_battery_v04_db import CURRENT_FRAGMENT, RECIPIENT_CARD, SPEC08_LINK, V04Gateway, export


pytestmark = pytest.mark.integration
RECIPIENT = "R_RECIPIENT"
PROFILE_HEADING = "[Актуальный профильный фрагмент]"
CARD_HEADING = "[Исходная карточка]"
WINDOW_HEADING = "[Окно и подготовка получателя]"
LIMITS_HEADING = "[Остальные условия]"
M02_PATH = "candidate_as/Материалы/M02/Текст"


class DeliveryGateway(V04Gateway):
    def __init__(self, defect=None, *, repeat=False):
        super().__init__()
        self.defect = defect
        self.repeat = repeat
        self.generation_io = []

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing = kwargs["routing_key"]
        if ":generation:" in routing:
            candidate = json.loads(response.content)
            material = next(row for row in candidate["Материалы"] if row["MaterialID"] == "M02")
            text = material["Текст"]
            if self.repeat or ":repair:" not in routing:
                if self.defect == "heading":
                    text = text.replace(CARD_HEADING, "[Старая карточка]")
                elif self.defect == "duplicate":
                    text = text.replace(RECIPIENT_CARD, RECIPIENT_CARD + "\n" + CURRENT_FRAGMENT)
            material["Текст"] = text
            response.content = json.dumps(candidate, ensure_ascii=False)
            self.generation_io.append({"operation": routing, "messages": messages, "raw_response": response.content})
        return response
