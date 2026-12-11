"""Регрессия C-45 для двух ходов с явным завершением через HTTP.

Поместить в tests/integration/ в рабочей копии 4K. Запуск:
python -m pytest --run-integration -q tests/integration/test_spec03_dialogue_handoff.py

Только изолированная тестовая PostgreSQL. P4K_SOURCE_PROBE_OUTPUT задаёт
необязательный каталог для кратких технических квитанций по каждой ветви.
"""
from __future__ import annotations

import json
import os
import traceback
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest

from Api import m5_scenario_runtime as runtime
from Api import m6_assessment_worker_v2, m6_worker_v2, routes, web_session_service
from Api.assessment_configuration import definition_checksum
from Api.m5_case_runtime import checksum
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.m6_input_resolver_v2 import normalize
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m10_product_path_db import EvidenceGateway, RecordedAdmissionGateway
from tests.integration.test_specialist_pilot_release_db import release_db
from tests.integration.test_task5_m6_interim_retry_db import (
    InterimAssessmentGateway, _request, _submit_to_interim,
)


pytestmark = pytest.mark.integration


def present_next(pilot, current_id):
    http = pilot.client
    m7 = f"/users/assessment/m7/cycles/{pilot.cycle_id}"
    finished = http.post(m7 + "/finish-situation", json={"idempotency_key":"finish-" + current_id})
    assert finished.status_code == 200, finished.text
    job = pilot.worker._claim()
    assert job and job["operation_id"] == "next:" + current_id
    pilot.worker._process(job)
    operation = pilot.worker.get_status(job["operation_id"])
    assert operation["status"] == "completed", operation.get("error_code")
    state = http.get(f"/users/assessment/cycles/{pilot.cycle_id}/runtime").json()
    presented = http.post(m7 + "/present-next", json=state["next_presentation"])
    assert presented.status_code == 201, presented.text
    body = presented.json()["runtime"]
    assert body["cycle_id"] == pilot.cycle_id
    return body["current_situation"]["assessment_situation_id"]


def send_turn(http, monkeypatch, situation_id, text, rules, recipients, responses, *, control="CONTINUE", fragments=None):
    # Шлюз задаёт ответы модели. Все переходы, C-45 и очередь исполняет продукт.
    gateway = TurnGateway(rules, control=control, recipients=recipients, responses=responses, fragments=fragments)
    command = {"turn_id": str(uuid4()), "request_id": str(uuid4()), "content": text}
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "DeepSeekSemanticAdapter", lambda **kw: DeepSeekSemanticAdapter(gateway, **kw))
        patch.setattr(runtime, "DeepSeekCharacterAdapter", lambda **kw: DeepSeekCharacterAdapter(gateway, **kw))
        receipt = http.post(f"/users/assessment/m5/situations/{situation_id}/turns", json=command)
    return receipt, command, gateway.character_calls


def observe_boundary(db, handoff_id):
    row = db.execute("""SELECT h.envelope_json AS envelope, s.execution_payload_json AS execution
                        FROM m5_c45_handoffs h JOIN m5_assessment_situations s ON s.id=h.assessment_situation_db_id
                        WHERE h.handoff_id=%s""", (handoff_id,)).fetchone()
    envelope, execution = row["envelope"], row["execution"]
    materials = {m["material_id"] for m in execution["materials"]}
    presented = [m["material_id"] for m in envelope["presented_materials"]]
    return {"handed_as_materials": presented, "top_level_materials": sorted(materials),
            "missing_from_top_level_materials": [m for m in presented if m not in materials]}


def check_document_references(db, as_id, criteria):
    """Изменения копий C-45 с действительным хешем каждой тестовой копии."""
    row = dict(db.execute(
        "SELECT * FROM m5_assessment_situations WHERE id=%s", (as_id,)
    ).fetchone())
    cycle = dict(db.execute("SELECT * FROM m5_cycles WHERE id=%s", (row["cycle_db_id"],)).fetchone())
    session = dict(db.execute(
        "SELECT * FROM m5_cycle_sessions WHERE id=%s", (row["session_db_id"],)
    ).fetchone())
    handoff = dict(db.execute(
        "SELECT * FROM m5_c45_handoffs WHERE assessment_situation_db_id=%s AND mode='interim'",
        (as_id,),
    ).fetchone())
    # Так общий нормализатор вызывается после проверки области в продуктовом адаптере M10.
    row["usage_scope"] = "qa"
    normalized = normalize(handoff, row, cycle, session, criteria)
    changes = {
        "unknown_material": "material_id",
        "foreign_event": "event_id",
        "wrong_event": "event_id",
        "wrong_sequence": "sequence_no",
        "wrong_scenario_rule": "payload.scenario_event_id",
        "wrong_content": "payload.content",
        "wrong_recipient": "payload.recipient_ids",
        "wrong_reply_recipient": "payload.recipient_ids",
        "missing_delivery": "presented_materials.event_id",
    }
    for changed, field in changes.items():
        copy = deepcopy(handoff)
        envelope = copy["envelope_json"]
        item = next(m for m in envelope["presented_materials"] if m["material_id"] == "M04")
        event = next(e for e in envelope["dialogue"]["events"] if e["event_id"] == item["event_id"])
        if changed == "unknown_material":
            item["material_id"] = "MISSING-DOCUMENT"
        elif changed == "foreign_event":
            item["event_id"] = str(uuid4())
        elif changed == "wrong_event":
            item["event_id"] = next(e["event_id"] for e in envelope["dialogue"]["events"]
                                    if e["event_type"] == "scenario_started")
        elif changed == "wrong_sequence":
            item["sequence_no"] += 1
        elif changed == "wrong_scenario_rule":
            event["payload"]["scenario_event_id"] = "E04_BOUNDARY"
        elif changed == "wrong_content":
            event["payload"]["content"]["text"] = "Иное содержание"
        elif changed == "wrong_recipient":
            event["payload"]["recipient_ids"] = ["assessee", "C1"]
        elif changed == "wrong_reply_recipient":
            reply = next(entry for entry in envelope["dialogue"]["events"]
                         if entry["event_type"] == "character_response" and entry["payload"]["speaker_id"] == "C1")
            turn_id = reply["cause"]["character_turn_id"]
            assert envelope["runtime_state"]["battery_audiences"][turn_id] == ["assessee"]
            assert reply["payload"]["recipient_ids"] == ["assessee"]
            reply["payload"]["recipient_ids"] = ["assessee", "C2"]
        else:
            envelope["presented_materials"].remove(item)
        # Изолируем проверку источника от более ранней проверки контрольной суммы.
        copy["envelope_checksum"] = checksum(envelope)
        with pytest.raises(ValueError, match=rf"SOURCE_UNRESOLVED:.*{field}$"):
            normalize(copy, row, cycle, session, criteria)

    historical = deepcopy(handoff)
    envelope = historical["envelope_json"]
    for event in envelope["dialogue"]["events"]:
        if event["event_type"] == "character_response":
            envelope["presented_materials"].append({
                **{key: event[key] for key in ("event_id", "material_id", "sequence_no", "event_type")},
                "available_at": event["created_at"],
            })
    envelope["presented_materials"].sort(key=lambda item: item["sequence_no"])
    with pytest.raises(ValueError, match="CHECKSUM_MISMATCH"):
        normalize(historical, row, cycle, session, criteria)
    historical["envelope_checksum"] = checksum(envelope)
    projected = normalize(historical, row, cycle, session, criteria)
    for key in ("turns", "events", "materials", "as_snapshot_ref", "execution_payload_ref"):
        assert projected[key] == normalized[key]
    assert projected["handoff_ref"]["checksum"] == historical["envelope_checksum"]
    assert checksum(envelope) == historical["envelope_checksum"]
    assert checksum(handoff["envelope_json"]) == handoff["envelope_checksum"]
    return list(changes)


def capture(record):
    if directory := os.getenv("P4K_SOURCE_PROBE_OUTPUT"):
        path = Path(directory)
        path.mkdir(exist_ok=True, parents=True)
        (path / (record["branch"] + ".json")).write_text(json.dumps(record, ensure_ascii=False, indent=2)+"\n")
