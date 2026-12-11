"""SPEC.08 paired controls over persisted C-34 and addressed Dialogue."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest

from Api.m5_battery_preparation import prepare_next
from Api.m5_scenario_runtime import build_c45, trace
from tests.integration.test_m5_battery_scenario_db import ids, matched
from tests.integration.test_m5_battery_v04_db import CURRENT_FRAGMENT, SPEC08_LINK, export
from tests.integration.test_m5_spec08_delivery_db import DeliveryGateway, RECIPIENT


pytestmark = pytest.mark.integration
FRAGMENT = "Ручная сверка 24 записей, без проверки автозапуска"
OPENING = "Теперь открыл ту ссылку на версию 4, которую вы мне прислали, и прочитал фрагмент."
QUESTION = "Вы уже открыли ранее присланную ссылку?"


class ReadbackGateway(DeliveryGateway):
    def __init__(self, *, title=None, version="4", repair=True):
        super().__init__()
        self.title = title
        self.version = version
        self.repair_defect = repair

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing = kwargs["routing_key"]
        if ":generation:" not in routing:
            return response
        candidate = json.loads(response.content)
        repairing = ":repair:" in routing and self.repair_defect
        version = "rev-4" if repairing and self.version == "ред 4" else self.version
        for row in candidate["Материалы"]:
            if row["MaterialID"] == "M02":
                row["Текст"] = (row["Текст"].replace("Версия: 4", f"Версия: {version}")
                               .replace(SPEC08_LINK, f"m5-material://M02/{version}")
                               .replace(CURRENT_FRAGMENT, FRAGMENT))
            if row["MaterialID"] == self.title and not repairing:
                row["Название"] = FRAGMENT
        response.content = json.dumps(candidate, ensure_ascii=False)
        self.generation_io[-1]["raw_response"] = response.content
        return response


def knowledge(request):
    return request["character"]["known_facts"], request["context"].get("opened_materials", [])


def knows_fragment(request):
    return FRAGMENT in json.dumps(knowledge(request), ensure_ascii=False)


class NamedAuthorGateway(ReadbackGateway):
    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            data = json.loads(response.content)
            for character in data["Активные персонажи"]:
                if character["CharacterID"] == "R_AUTHOR":
                    character["Имя"] = "Андрей"
            response.content = json.dumps(data, ensure_ascii=False)
        return response
