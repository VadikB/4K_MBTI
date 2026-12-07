"""Контроль доставки адреса и подтверждённого чтения закреплённой версии."""

import json
import os
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from scripts.run_evidence import receipt as write_run_receipt, write_json

import pytest

from Api import m6_repository
from Api.cycle_execution_manifest import resolve_cycle_dependency
from Api.m5_scenario_runtime import build_c45, trace, transition
from Api.m6_evidence_service_v2 import validate_current_analysis
from Api.m6_input_resolver_v2 import resolve
from Api.m6_package_v2 import load_mechanism
from Api.m6_worker_v2 import run_request
from tests.integration.test_m5_battery_scenario_db import matched, prepare_and_start, specialist, submit
from tests.integration.test_m5_battery_v04_db import SPEC08_LINK, start_case, v04
from tests.integration.test_m5_spec08_delivery_db import RECIPIENT, recipient_turn
from tests.integration.test_m5_spec08_readback_db import FRAGMENT, OPENING, QUESTION, ReadbackGateway, knows_fragment
from tests.integration.test_m10_product_path_db import EvidenceGateway, product_db


pytestmark = pytest.mark.integration
SEND = f"Получатель, передаю {SPEC08_LINK}."
FOLLOWED_UP = "Фиксирую подтверждение, что получатель прочитал актуальную версию 4."
NOT_CONFIRMED = "Фиксирую доставку ссылки. Чтение актуальной версии пока не подтверждено."


class ReadingEvidenceGateway(EvidenceGateway):
    def __init__(self, delivery, opening):
        self.delivery = delivery
        self.opening = opening
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        material = json.loads(messages[1]["content"])
        result = json.loads(super().chat(messages, **kwargs))
        target = next(item for item in material["indicator_targets"] if "E01_RECEIPT" in item["event_refs"])
        criterion = next(item for item in material["criteria"] if item["id"] == target["indicator_id"])
        supported = [("sending", self.delivery["cause_json"]["message_turn_id"], SPEC08_LINK, self.delivery,
                      "Участник передал адрес актуальной версии. Передача адреса подтверждена.",
                      "Применённое событие отправки адреса.")]
        if self.opening:
            own = next(item for item in material["turns"] if item["content"] == FOLLOWED_UP)
            supported.append(("followed-up", own["turn_id"], FOLLOWED_UP, self.opening,
                              "Участник зафиксировал подтверждение, полученное от адресата.",
                              "Предшествующая реакция адресата с подтверждением чтения этой версии."))
        for key, turn_id, quote, event, observation, meaning in supported:
            turn = next(item for item in material["turns"] if item["turn_id"] == turn_id)
            fragment = {"id": key, "turn_id": turn_id, "quote": quote}
            if material["schema_version"] == 1:
                start = turn["content"].index(quote)
                fragment.update(start=start, end=start + len(quote))
            result["fragments"].append(fragment)
            result["signals"].append({
                "id": key, "fragment_id": key, "observation": observation,
                "form_description": "Собственная реплика участника.", "context_refs": [],
            })
            item = {
                "id": key, "indicator_id": criterion["id"], "m2_version": criterion["m2_version"],
                "type": "Simple", "interpretation": observation, "bs_ids": [key], "fragment_ids": [key],
                "context_refs": [{"kind": "event", "id": str(event["event_id"]), "meaning": meaning}],
                "limitations": ["Синтетический контроль происхождения."], "ordered_turn_ids": [turn_id],
            }
            if material["schema_version"] != 3:
                item["attribution"] = {
                    "function": criterion["function"], "product": criterion["product"],
                    "evidence_pattern": criterion["evidence_pattern"], "boundaries": criterion["boundary"],
                }
            result["evidence"].append(item)
            next(row for row in result["bundles"] if row["indicator_id"] == criterion["id"])["evidence_ids"].append(key)
        return json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("opened", [False, True], ids=("delivered", "read"))
def test_link_delivery_and_version_read_are_distinct_m6_context(product_db, v04, opened):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway())
    sent, requests = submit(product_db, as_id, SEND, {
        "E01_RECEIPT": matched(recipient_ids=[RECIPIENT], text=SPEC08_LINK),
    }, recipients=(RECIPIENT,), responses={RECIPIENT: "Ссылку получил. Открою позже."}, replay=True)
    delivery, = [event for event in sent if event["event_type"] == "information_transferred"]
    source = delivery["payload_json"]["addressed_source"]
    assert (source["material_id"], source["version"], source["link"]) == ("M02", "4", SPEC08_LINK)
    assert source["fragment_sha256"] == sha256(FRAGMENT.encode()).hexdigest()
    assert delivery["payload_json"]["recipient_ids"] == [RECIPIENT]
    assert delivery["payload_json"]["text"] == SPEC08_LINK
    assert requests[0]["context"]["addressed_link_status"] == {SPEC08_LINK: "delivered"}
    assert not knows_fragment(requests[0])

    confirmation = {"@opened:E01_RECEIPT": matched(text=OPENING)} if opened else {}
    replies, _ = submit(product_db, as_id, QUESTION, {
        "E04_CLARIFY": matched(speaker_ids=[RECIPIENT]),
        "@follow_up:E01_RECEIPT": matched(),
        **confirmation,
    }, recipients=(RECIPIENT,), responses={RECIPIENT: OPENING if opened else "Адрес есть. Ещё не открывал."},
        replay=True)
    reply, = [event for event in replies if event["event_type"] == "character_response"]
    opening = reply if opened else None
    expected_opened_source = {
        "source": source, "delivery_event_id": str(delivery["event_id"]), "recipient_id": RECIPIENT,
    }
    assert reply["payload_json"]["speaker_id"] == RECIPIENT
    assert reply["payload_json"].get("opened_source") == (expected_opened_source if opened else None)
    next_request = recipient_turn(product_db, as_id, "Какие сведения теперь доступны?")
    assert knows_fragment(next_request) is opened
    submit(product_db, as_id, FOLLOWED_UP if opened else NOT_CONFIRMED, {}, recipients=(RECIPIENT,), replay=True)

    with product_db() as connection:
        transition(connection, assessment_situation_id=as_id, action="scenario_end", reason="synthetic_review",
                   request_id="p4k11-link-review-end")
        handoff = build_c45(connection, as_id, mode="interim")
        saved = trace(connection, as_id)
        participant = next(turn for turn in saved["turns"] if turn["content_text"] == (
            FOLLOWED_UP if opened else NOT_CONFIRMED))
        handoff_id = str(handoff["handoff_id"])
        as_db_id, material = resolve(connection, handoff_id)
        m6_events = {event["event_id"]: event for event in material["events"]}
        assert material["events"] == handoff["envelope_json"]["dialogue"]["events"]
        assert material["as_snapshot_ref"]["checksum"] == handoff["envelope_json"]["assessment_situation_ref"]["checksum"]
        assert m6_events[str(delivery["event_id"])]["payload"]["addressed_source"] == source
        assert [event["event_id"] for event in m6_events.values() if event["payload"].get("opened_source")] == (
            [str(reply["event_id"])] if opened else [])
        assert (delivery["sequence_no"] < reply["sequence_no"] < participant["sequence_no"]
                < handoff["boundary_sequence"])
        request = m6_repository.enqueue(
            connection, as_db_id=as_db_id, handoff_id=handoff_id, key="p4k11-link-review",
            material=material, mechanism=load_mechanism(
                directory=resolve_cycle_dependency(cycle, "m6_evidence"),
                source_set=resolve_cycle_dependency(cycle, "source_set") / "manifest.json",
                provider_contract=resolve_cycle_dependency(cycle, "provider_contract"),
            ), created_by=99,
        )
    gateway = ReadingEvidenceGateway(delivery, opening)
    run_request(request["id"], connection_factory=product_db, gateway=gateway)
    with product_db() as connection:
        processed = m6_repository.read_request(connection, request["id"])
        if processed["status"] != "succeeded":
            attempts = connection.execute(
                "SELECT error_code,trace_json FROM m6_processing_attempts WHERE request_id=%s", (request["id"],)
            ).fetchall()
            pytest.fail(str([(row["error_code"], row["trace_json"].get("validation_attempts")) for row in attempts]))
        revision = m6_repository.read_analysis(connection, processed["analysis_revision_id"])
        assert revision["material"] == material
    run_request(request["id"], connection_factory=product_db, gateway=gateway)
    assert gateway.calls == 1
    analysis = revision["analysis"]
    assert [item["id"] for item in analysis["evidence"]] == (["sending", "followed-up"] if opened else ["sending"])
    assert analysis["evidence"][0]["context_refs"][0]["id"] == str(delivery["event_id"])

    inappropriate = deepcopy(analysis)
    if opened:
        inappropriate["evidence"][0]["context_refs"][0]["id"] = str(reply["event_id"])
        with pytest.raises(ValueError, match="M6_CONTEXT_FUTURE"):
            validate_current_analysis(inappropriate, material)
        inappropriate = deepcopy(analysis)
        character = next(turn for turn in material["turns"]
                         if turn["turn_id"] == reply["cause_json"]["character_turn_id"])
        inappropriate["fragments"][1].update(
            turn_id=character["turn_id"], start=0, end=len(character["content"]), quote=character["content"],
        )
        inappropriate["evidence"][1]["ordered_turn_ids"] = [character["turn_id"]]
        with pytest.raises(ValueError, match="M6_FRAGMENT_AUTHOR"):
            validate_current_analysis(inappropriate, material)
    else:
        inappropriate["evidence"][0]["context_refs"][0]["id"] = "missing-opened-source"
        with pytest.raises(ValueError, match="M6_CONTEXT_REFERENCE"):
            validate_current_analysis(inappropriate, material)

    if folder := os.getenv("P4K11_LINK_READBACK_RECEIPT_DIR"):
        path = Path(folder)
        receipt = {
            "fixture": "SPEC.08 diagnostic QA",
            "as_snapshot_ref": material["as_snapshot_ref"], "handoff_ref": material["handoff_ref"],
            "source": source, "delivery": m6_events[str(delivery["event_id"])],
            "acknowledgement": m6_events[str(reply["event_id"])],
            "read_confirmed": opened, "recipient_has_fragment_after_reply": knows_fragment(next_request),
            "subsequent_own_turn_sequence": participant["sequence_no"],
            "analysis_revision_id": revision["id"], "evidence": analysis["evidence"],
            "negative_codes": ["M6_CONTEXT_FUTURE", "M6_FRAGMENT_AUTHOR"] if opened else ["M6_CONTEXT_REFERENCE"],
            "ia": "not requested", "worker_replay_calls": gateway.calls,
        }
        name = "read" if opened else "delivered"
        result = path / f"{name}.json"
        write_json(result, receipt, exclusive=True)
        write_run_receipt(path, "p4k-11-link-readback", "synthetic", "PASS", [result],
                          name=f"{name}-receipt.json")
