import json
from hashlib import sha256

import pytest

from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario, material_links
from Api.m5_battery_scenario import plan_turn
from Api.m5_rule_engine import CharacterReply, Decision, RuleOutcome
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE


pytestmark = pytest.mark.unit
CASE = "CASE.SPEC.08"
RECIPIENT = "R_RECIPIENT"
OLD_LINK = "m5-material://M02/v2"
CURRENT_LINK = "m5-material://M02/v3"
FRAGMENT = "Проверена только первая партия. Можно подготовить черновик. Выпуск после ответа владельца."


@pytest.mark.parametrize(("text", "expected"), [
    pytest.param(f"адрес:{CURRENT_LINK}?", CURRENT_LINK, id="colon-cyrillic"),
    pytest.param(f"(address:{CURRENT_LINK})", CURRENT_LINK, id="colon-latin"),
    pytest.param(f"https://example.test/a:{CURRENT_LINK}", None, id="nested-http"),
    pytest.param(f"https://[::1]:{CURRENT_LINK}", None, id="nested-ipv6"),
    pytest.param(f"https://example.test/?link=({CURRENT_LINK})", None, id="nested-wrapped"),
    pytest.param(f"data:text/plain,{CURRENT_LINK}", None, id="nested-data"),
    pytest.param(f"urn:example:{CURRENT_LINK}", None, id="nested-urn"),
    pytest.param(f"blob:{CURRENT_LINK}", None, id="nested-opaque"),
    pytest.param(f"local:record:{CURRENT_LINK}", None, id="nested-opaque-chain"),
    pytest.param(f"relative/path:{CURRENT_LINK}", None, id="colon-after-path"),
])
def test_internal_link_must_own_its_uri_span(text, expected):
    assert material_links(text) == ([(text.index(expected), expected)] if expected else [])


@pytest.mark.parametrize(("selection", "routed_question", "reply", "evidence", "opened", "question"), [
    pytest.param(OLD_LINK, None, "Да, открыл и прочитал.", None, False, None, id="old-link"),
    pytest.param("M02/v2", None, "Да, открыл и прочитал.", None, False, None, id="clipped-transfer-address"),
    pytest.param(OLD_LINK, "Получатель, вы открыли m5-material:", "Да, открыл и прочитал.", None, False, None,
                 id="clipped-question-address"),
    pytest.param(OLD_LINK, None, "Открыл и прочитал v30.", "Открыл и прочитал v3", False, None, id="version-digit"),
    pytest.param(OLD_LINK, None, "Открыл и прочитал v3.1.", "Открыл и прочитал v3", False, None, id="version-dot"),
    pytest.param(OLD_LINK, None, "Открыл и прочитал v3-rc.", "Открыл и прочитал v3", False, None, id="version-hyphen"),
    pytest.param(OLD_LINK, None, "Открыл и прочитал v3_1.", "Открыл и прочитал v3", False, None, id="version-underscore"),
    pytest.param(None, None, "Открыл и прочитал v30.", "Открыл и прочитал v3", False, None, id="current-link-clipped-version"),
    pytest.param(OLD_LINK, None, "Открыл и прочитал ранее доставленную версию v3.", None, True, None, id="exact-version"),
    pytest.param(OLD_LINK, None, f"Открыл и прочитал ранее доставленный документ {CURRENT_LINK}.", None, True, None,
                 id="exact-address"),
    pytest.param("M02/v2", None, "Да, открыл и прочитал.", None, False,
                 f"Получатель, вы открыли адрес:{OLD_LINK}?", id="no-space-clipped-transfer"),
    pytest.param("M02/v2", None, "Да, открыл и прочитал.", None, False,
                 f"Получатель, вы открыли https://example.test/?link={OLD_LINK}?", id="nested-clipped-transfer"),
    pytest.param(None, None, "Да, открыл и прочитал.", None, False,
                 "Получатель, вы открыли m5-material:/M02/v2?", id="incomplete-question-address"),
    pytest.param(None, None, "Да, открыл и прочитал.", None, False,
                 "Получатель, вы открыли карточку v2?", id="old-version-question"),
    pytest.param(None, None, "Открыл и прочитал только карточку v2.", "Открыл и прочитал", False, None,
                 id="old-version-outside-evidence"),
    pytest.param(None, None, f"Открыл и прочитал {OLD_LINK}.", "Открыл и прочитал", False, None,
                 id="old-link-outside-evidence"),
    pytest.param(None, None, "Открыл и прочитал urn:example:other.", "Открыл и прочитал", False, None,
                 id="opaque-urn-outside-evidence"),
    pytest.param(None, None, "Открыл и прочитал data:text/plain,other.", None, False, None,
                 id="opaque-data-in-evidence"),
    pytest.param(None, None, "Версия пока доступна. Я открыл и прочитал её.", "Я открыл и прочитал её.", True,
                 f"Получатель, версия ещё доступна по адресу {CURRENT_LINK}?", id="ordinary-prose-after-version-label"),
    pytest.param(None, f"Получатель, вы открыли {CURRENT_LINK}?", "Да, открыл и прочитал.", None, True,
                 f"Получатель, вы открыли {CURRENT_LINK}? Автор, вы открыли карточку v2?", id="unseen-other-version"),
    pytest.param(OLD_LINK, None, f"Открыл и прочитал v3. Старую ссылку {OLD_LINK} я не открывал.",
                 "Открыл и прочитал v3.", True, None, id="confirmed-version-with-separate-old-link-denial"),
])
def test_read_confirmation_uses_complete_source_and_evidence(
    selection, routed_question, reply, evidence, opened, question,
):
    bank = json.loads((BATTERY_V07_PACKAGE / "case-package.json").read_bytes())
    case = next(item for item in bank["cases"] if item["case_id"] == CASE)
    design = load_scenario(case, ROOT / BATTERY_V07_SCENARIO_PACKAGE)
    source = {"material_id": "M02", "section": design["material_source"]["section"],
              "version": "v3", "link": CURRENT_LINK, "fragment_sha256": sha256(FRAGMENT.encode()).hexdigest()}
    documents = {key: {"MaterialID": key, "Название": key, "Текст": key} for key in design["start_ids"]}
    documents["M02"]["Текст"] = FRAGMENT
    card = {**documents["M02"], "Текст": "Карточка v2. Обе партии ожидают проверки."}
    design.update(concrete_materials=documents, concrete_facts={}, scoped_materials={RECIPIENT: [card]},
                  linked_material={"source": source, "text": FRAGMENT})
    payload = {"case_id": CASE, "runtime_rules": {"battery_scenario": design}, "characters": [
        {"character_id": key, "closed_card": {"Имя": role["public_label"]}} for key, role in design["roles"].items()
    ]}
    question = question or f"Получатель, вы открыли {CURRENT_LINK if selection is None else OLD_LINK}?"
    answers = {
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": ("MATCH", {
            "fragments": [{"text": routed_question or question, "recipient_ids": [RECIPIENT]}],
        }),
        "E01_RECEIPT": (("NO_MATCH", None) if selection is None
                        else ("MATCH", {"text": selection, "recipient_ids": [RECIPIENT]})),
        "E04_CLARIFY": ("MATCH", {"speaker_ids": [RECIPIENT]}),
        f"E01_RECEIPT:opened:{RECIPIENT}": ("MATCH", {"text": evidence or reply}),
    }

    class CheckedAdapter:
        link_status = None

        def decide(self, *, rule, text, turn_id, context):
            if rule["rule_id"] in {"E04_CLARIFY", f"E01_RECEIPT:opened:{RECIPIENT}"}:
                assert context["data"] == {}
                scopes = context["state"]["recipient_contexts"]
                assert set(scopes) == {RECIPIENT}
                scope = scopes[RECIPIENT]
                assert scope["prior_turns"] == []
                assert card in scope["known_materials"] and documents["M02"] not in scope["known_materials"]
                assert scope["addressed_readable_links"] == [source] and scope["opened_materials"] == []
            code, details = answers.get(rule["rule_id"], ("NO_MATCH", None))
            outcome = RuleOutcome.TRUE if code in rule["true_codes"] else RuleOutcome.FALSE
            return Decision(outcome, code, "Синтетическая проверка", (turn_id,), details=details)

        def respond(self, *, material, character, text, turn_id, context):
            assert character["character_id"] == RECIPIENT
            assert card in character["known_facts"] and documents["M02"] not in character["known_facts"]
            self.link_status = context["addressed_link_status"]
            assert context["opened_materials"] == []
            return CharacterReply("COMPLETED", reply, "controlled")

    state = {
        "disclosed_materials": design["start_ids"],
        "dialogue_history": [{"turn_id": "author-chat", "speaker_type": "assessee", "content_text": FRAGMENT}],
        "battery_fragments": {"author-chat": [{"start": 0, "end": len(FRAGMENT), "recipient_ids": ["R_AUTHOR"]}]},
        "battery_pending_materials": [{"recipient_id": RECIPIENT, "source": source, "delivery_turn_id": "previous-turn"}],
    }
    adapter = CheckedAdapter()
    planned = plan_turn(payload, state, text=question, turn_id="current-turn", semantic=adapter, character=adapter)
    assert not planned.transfers
    reaction, = planned.replies
    if opened:
        assert reaction.opened_material == {"source": source, "text": FRAGMENT, "recipient_id": RECIPIENT,
                                            "delivery_turn_id": "previous-turn"}
    else:
        assert reaction.opened_material is None
    assert adapter.link_status[CURRENT_LINK] == "delivered"
    if OLD_LINK in dict(material_links(question)).values() and routed_question is None:
        assert adapter.link_status[OLD_LINK] == "unavailable"
