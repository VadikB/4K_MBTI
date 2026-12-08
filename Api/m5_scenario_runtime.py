"""Минимальный событийный исполнитель пяти M5 Case для assessment/QA scope."""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder

from Api.m5_case_runtime import checksum
from Api.m5_functional_generation_service import checksum as functional_checksum
from Api import m5_addressed_scenario, m5_battery_scenario, m5_cycle_runtime
from Api.m5_rule_engine import (
    CharacterResponseAdapter,
    CharacterReply,
    ControlledCharacterAdapter,
    ControlledSemanticAdapter,
    DeepSeekCharacterAdapter,
    DeepSeekSemanticAdapter,
    RuleOutcome,
    SAVED_DECISION_MISMATCH,
    SemanticDecisionAdapter,
    evaluate_rule,
    execute_frozen_ai_json,
)
from Api.snapshot_integrity import (
    SNAPSHOT_COMPOSITION_MISMATCH,
    SNAPSHOT_DEPENDENCY_UNAVAILABLE,
    SNAPSHOT_INTEGRITY_FAILED,
    SNAPSHOT_OWNER_MISMATCH,
    SnapshotIntegrityError,
)


def model_check_case03(scheme: dict, *, rules: dict, initiated_by: str, scheme_authored_by: str) -> dict:
    rules_version = str(rules["version"])
    routes = scheme.get("routes") if isinstance(scheme, dict) else None
    if not isinstance(routes, dict) or any(key not in routes for key in "ABCDEF"):
        return {"status": "INDETERMINATE", "reason": "ROUTE_OR_CONDITION_NOT_SPECIFIED",
                "initiated_by": initiated_by, "scheme_authored_by": scheme_authored_by, "rules_version": rules_version}
    inputs = {key: (value.get("start"), value.get("duration_minutes"), value.get("deadline"))
              for key, value in rules["inputs"].items()}
    durations = rules["route_duration_minutes"]
    results = {}
    for key in "ABCDEF":
        route = routes[key]
        if route not in {"catalog", "unique", "defer", "reject_for_input"}:
            return {"status": "INDETERMINATE", "reason": f"UNKNOWN_ROUTE:{key}",
                    "initiated_by": initiated_by, "scheme_authored_by": scheme_authored_by, "rules_version": rules_version}
        start, duration, deadline = inputs[key]
        if start is None or route in {"defer", "reject_for_input"}:
            results[key] = {"route": route, "computable": route in {"defer", "reject_for_input"}, "finish": None}
            continue
        expected_duration = int(durations[route])
        if duration != expected_duration:
            duration = expected_duration
        finish = datetime.fromisoformat(start) + timedelta(minutes=duration)
        day_end = int(rules["workday"]["end_hour"])
        if finish.hour > day_end or (finish.hour == day_end and finish.minute):
            overflow = finish - finish.replace(hour=day_end, minute=0)
            finish = (finish + timedelta(days=1)).replace(hour=int(rules["workday"]["start_hour"]), minute=0) + overflow
        results[key] = {"route": route, "computable": True, "finish": finish.isoformat(timespec="minutes"),
                        "meets_deadline": finish <= datetime.fromisoformat(deadline)}
    return {"status": "COMPLETED", "results": results, "initiated_by": initiated_by,
            "scheme_authored_by": scheme_authored_by, "rules_version": rules_version}


def run_model_check_case03(connection, *, assessment_situation_id: str, scheme: dict, rules: dict,
                           initiated_by: str, scheme_authored_by: str, turn_id: str | None = None) -> dict:
    row = _as_row(connection, assessment_situation_id, lock=True)
    if row["status"] != "active" or row["snapshot_json"]["case_ref"]["id"] != "CASE-TDISC-03":
        raise ValueError("MODEL_CHECK_NOT_APPLICABLE")
    if initiated_by == "assessee":
        if turn_id is None or not connection.execute(
            "SELECT 1 AS ok FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND turn_id=%s AND speaker_type='assessee'",
            (row["id"], UUID(turn_id)),
        ).fetchone():
            raise ValueError("MODEL_CHECK_REQUIRES_REAL_ASSESSEE_TURN")
    key = checksum({"scheme": scheme, "initiated_by": initiated_by, "scheme_authored_by": scheme_authored_by,
                    "turn_id": turn_id, "rules_version": rules["version"]})
    requested = append_event(connection, as_db_id=int(row["id"]), event_type="model_check_requested",
                             event_key=f"model-check-requested:{key}",
                             cause={"initiated_by": initiated_by, "scheme_authored_by": scheme_authored_by,
                                    "turn_id": turn_id}, payload={"scheme": scheme, "rules_version": rules["version"]})
    result = model_check_case03(scheme, rules=rules, initiated_by=initiated_by, scheme_authored_by=scheme_authored_by)
    event_type = "model_check_indeterminate" if result["status"] == "INDETERMINATE" else "model_check_completed"
    completed = append_event(connection, as_db_id=int(row["id"]), event_type=event_type,
                             event_key=f"model-check-result:{key}",
                             cause={"requested_event_id": str(requested["event_id"]), "turn_id": turn_id}, payload=result)
    return {"result": result, "requested_event": requested, "result_event": completed}


def _as_row(connection, assessment_situation_id: str, *, lock: bool = False):
    # The completion worker locks Cycle before AS. Use the same order for turns,
    # transitions and handoffs so concurrent close cannot deadlock against a turn.
    if lock:
        connection.execute("""SELECT id FROM m5_cycles WHERE id=(
            SELECT cycle_db_id FROM m5_assessment_situations WHERE assessment_situation_id=%s
        ) FOR UPDATE""", (UUID(assessment_situation_id),)).fetchone()
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute("SELECT * FROM m5_assessment_situations WHERE assessment_situation_id=%s" + suffix,
                             (UUID(assessment_situation_id),)).fetchone()
    if not row:
        raise ValueError("M5_AS_NOT_FOUND")
    snapshot = row.get("snapshot_json")
    if not isinstance(snapshot, dict) or checksum(snapshot) != row.get("snapshot_checksum"):
        raise SnapshotIntegrityError(SNAPSHOT_INTEGRITY_FAILED, "M5 AS checksum does not match payload.")
    if str(snapshot.get("assessment_situation_id")) != str(row["assessment_situation_id"]):
        raise SnapshotIntegrityError(SNAPSHOT_OWNER_MISMATCH, "M5 AS snapshot belongs to another AS.")
    if (str((snapshot.get("cycle_ref") or {}).get("id")) != str(row.get("cycle_db_id"))
            or str((snapshot.get("session_ref") or {}).get("id")) != str(row.get("session_db_id"))):
        raise SnapshotIntegrityError(SNAPSHOT_OWNER_MISMATCH, "M5 AS Cycle/Session ownership mismatch.")
    execution_payload = row.get("execution_payload_json")
    execution_ref = snapshot.get("execution_payload_ref") or {}
    if not isinstance(execution_payload, dict) or checksum(execution_payload) != execution_ref.get("checksum"):
        raise SnapshotIntegrityError(
            SNAPSHOT_INTEGRITY_FAILED,
            "M5 execution payload checksum does not match its frozen reference.",
        )
    dependencies = connection.execute(
        """
        SELECT cv.case_id, cv.case_version, cv.content_checksum, pp.checksum AS profile_checksum
        FROM m5_case_versions cv
        JOIN assessment_personalized_profiles pp ON pp.id = %s
        WHERE cv.id = %s
        """,
        (row["personalized_profile_id"], row["case_version_id"]),
    ).fetchone()
    if not dependencies:
        raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "M5 AS dependency is unavailable.")
    case_ref = snapshot.get("case_ref") or {}
    profile_ref = snapshot.get("profile_ref") or {}
    functional = ((execution_payload.get("ai_operations") or {}).get("functional_personalization") or {})
    layers = functional.get("indicator_target_layers")
    layer_integrity = (
        functional.get("schema_version") == 2
        or (
            functional.get("schema_version") == 3
            and isinstance(layers, dict)
            and layers == (functional.get("accepted_as") or {}).get("IndicatorTargetLayers")
            and functional_checksum(layers) == functional.get("indicator_target_layers_checksum")
        )
    )
    functional_case_ok = bool(functional) and (
        layer_integrity
        and case_ref.get("checksum") == functional.get("compiled_case_checksum")
        and ((functional.get("source_snapshot") or {}).get("refs") or {}).get("case", {}).get(
            "case_version_checksum") == dependencies["content_checksum"]
    )
    if (
        case_ref.get("id") != dependencies["case_id"]
        or str(case_ref.get("version")) != str(dependencies["case_version"])
        or (case_ref.get("checksum") != dependencies["content_checksum"] and not functional_case_ok)
        or profile_ref.get("checksum") != dependencies["profile_checksum"]
        or profile_ref.get("id") != f"assessment_personalized_profiles:{row['personalized_profile_id']}"
    ):
        raise SnapshotIntegrityError(
            SNAPSHOT_COMPOSITION_MISMATCH,
            "M5 AS references do not match its frozen CaseVersion or PersonalizedProfile.",
        )
    return row


def _next_sequence(connection, as_db_id: int) -> int:
    row = connection.execute("""
        SELECT GREATEST(COALESCE((SELECT max(sequence_no) FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s),0),
                        COALESCE((SELECT max(sequence_no) FROM m5_scenario_events WHERE assessment_situation_db_id=%s),0))+1 AS n
    """, (as_db_id, as_db_id)).fetchone()
    return int(row["n"])


def latest_material_sequence(connection, as_db_id: int) -> int:
    """The M7 question can be presented without extending the assessed material."""
    row = connection.execute("""SELECT MAX(sequence_no) AS boundary FROM (
        SELECT sequence_no FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s
          AND NOT (speaker_type='assessment' AND speaker_id='m7-clarification')
        UNION ALL SELECT sequence_no FROM m5_scenario_events WHERE assessment_situation_db_id=%s
        ) material""", (as_db_id, as_db_id)).fetchone()
    return row["boundary"] or 0


def build_execution_envelope(connection, row: dict) -> dict:
    snapshot = row["snapshot_json"]
    if checksum(snapshot) != row["snapshot_checksum"]:
        raise SnapshotIntegrityError(SNAPSHOT_INTEGRITY_FAILED, "M5 AS checksum does not match payload.")
    admitted = bool(snapshot["admission"]["admitted"])
    qa_override = connection.execute(
        "SELECT id, authorized_by, reason, admission_unchanged FROM m5_qa_overrides WHERE assessment_situation_db_id=%s",
        (row["id"],),
    ).fetchone()
    if not admitted and not (row["usage_scope"] == "qa" and qa_override):
        raise ValueError("AS_NOT_ADMITTED")
    return {
        "schema_version": 1, "contract": "C-34", "assessment_situation_ref": {
            "id": str(row["assessment_situation_id"]), "version": "1", "checksum": row["snapshot_checksum"]},
        "execution_payload_ref": snapshot["execution_payload_ref"],
        "participant_payload_checksum": checksum(snapshot["participant_payload"]),
        "indicator_ids": [x["indicator_id"] for x in snapshot["indicator_targets"]],
        "admitted": admitted, "usage_scope": row["usage_scope"],
        "qa_override_ref": f"m5_qa_overrides:{qa_override['id']}" if qa_override else None,
        "admission_unchanged": bool(qa_override["admission_unchanged"]) if qa_override else True,
    }


def append_event(connection, *, as_db_id: int, event_type: str, event_key: str, cause: dict,
                 payload: dict | None = None, material_id: str | None = None) -> dict:
    existing = connection.execute("SELECT * FROM m5_scenario_events WHERE assessment_situation_db_id=%s AND event_key=%s",
                                  (as_db_id, event_key)).fetchone()
    if existing:
        return dict(existing)
    row = connection.execute("""
        INSERT INTO m5_scenario_events (assessment_situation_db_id,event_id,event_type,event_key,cause_json,material_id,payload_json,sequence_no)
        VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s::jsonb,%s) RETURNING *
    """, (as_db_id, uuid4(), event_type, event_key, json.dumps(cause, ensure_ascii=False), material_id,
          json.dumps(payload or {}, ensure_ascii=False), _next_sequence(connection, as_db_id))).fetchone()
    return dict(row)


def _sealed_runtime(payload):
    if m5_battery_scenario.scenario_contract(payload):
        return m5_battery_scenario
    if m5_addressed_scenario.scenario_contract(payload):
        return m5_addressed_scenario
    return None


def _state(connection, row: dict, *, lock: bool = False) -> dict:
    suffix = " FOR UPDATE" if lock else ""
    saved = connection.execute(
        "SELECT * FROM m5_scenario_states WHERE assessment_situation_db_id=%s" + suffix, (row["id"],)
    ).fetchone()
    if saved:
        return dict(saved)
    rules = row["execution_payload_json"].get("runtime_rules", {})
    stages = sorted(row["execution_payload_json"].get("scenario", []), key=lambda x: x["order"])
    if _sealed_runtime(row["execution_payload_json"]):
        initial_stage = "S2"
    else:
        initial_stage = stages[0]["step_id"] if stages else "S1"
    initial = {
        "status": row["status"], "current_stage": initial_stage, "disclosed_materials": [],
        "opened_branches": [], "not_opened_branches": [], "applied_effects": [],
    }
    return dict(connection.execute("""
        INSERT INTO m5_scenario_states
            (assessment_situation_db_id, revision, current_stage, state_json, rules_checksum)
        VALUES (%s,0,%s,%s::jsonb,%s) RETURNING *
    """, (row["id"], initial_stage, json.dumps(initial, ensure_ascii=False), checksum(rules))).fetchone())


def _save_state(connection, saved: dict, value: dict) -> dict:
    updated = connection.execute("""
        UPDATE m5_scenario_states SET revision=revision+1, current_stage=%s, state_json=%s::jsonb, updated_at=NOW()
        WHERE assessment_situation_db_id=%s AND revision=%s RETURNING *
    """, (value["current_stage"], json.dumps(value, ensure_ascii=False), saved["assessment_situation_db_id"],
          saved["revision"])).fetchone()
    if not updated:
        raise ValueError("M5_STATE_REVISION_CONFLICT")
    return dict(updated)


def _record_decision(connection, *, row: dict, saved: dict, key: str, rule: dict, decision,
                     ai_attempt_no: int | None = None) -> dict:
    existing = connection.execute(
        "SELECT * FROM m5_rule_decisions WHERE assessment_situation_db_id=%s AND decision_key=%s",
        (row["id"], key),
    ).fetchone()
    if existing:
        if existing["outcome"] == "ERROR" and decision.outcome != RuleOutcome.ERROR:
            existing = connection.execute("""
                UPDATE m5_rule_decisions SET outcome=%s,decision_json=%s::jsonb,created_at=NOW()
                WHERE id=%s RETURNING *
            """, (decision.outcome.value, json.dumps(decision.as_dict(), ensure_ascii=False), existing["id"])).fetchone()
        return dict(existing)
    recorded = dict(connection.execute("""
        INSERT INTO m5_rule_decisions
            (assessment_situation_db_id,decision_id,decision_key,rule_id,rule_version,input_revision,outcome,decision_json)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb) RETURNING *
    """, (row["id"], uuid4(), key, rule["rule_id"], rule.get("version", "1"), saved["revision"],
          decision.outcome.value, json.dumps(decision.as_dict(), ensure_ascii=False))).fetchone())
    connection.execute("""
        UPDATE m5_ai_attempts SET accepted_result_ref=%s
        WHERE assessment_situation_db_id=%s AND action_key=%s AND outcome='accepted'
          AND (%s::integer IS NULL OR attempt_no=%s)
    """, (f"m5_rule_decisions:{recorded['decision_id']}", row["id"], key, ai_attempt_no, ai_attempt_no))
    return recorded


def _record_ai_attempt(connection, *, row: dict, action_key: str, action_type: str,
                       boundary_sequence: int, input_value: dict, result: object,
                       attempt_no: int | None = None, validation_details: dict | None = None) -> dict | None:
    ai_trace = getattr(result, "ai_trace", None)
    if not isinstance(ai_trace, dict):
        return None
    outcome_value = getattr(getattr(result, "outcome", None), "value", None)
    result_status = getattr(result, "status", None)
    accepted = outcome_value in {"TRUE", "FALSE", "UNKNOWN"} or result_status == "COMPLETED"
    identity_status = ai_trace.get("identity_status")
    if identity_status == "technical_failure":
        outcome = "technical_failure"
        code = "PROVIDER_CALL_FAILED"
    elif identity_status == "sent_mismatch":
        outcome = "rejected"
        code = "M5_AI_SENT_CONFIG_MISMATCH"
    elif accepted:
        outcome = "accepted"
        code = "VALIDATED"
    else:
        outcome = "rejected"
        code = getattr(result, "code", None) or "OUTPUT_REJECTED"
    if attempt_no is None:
        attempt_no = int(connection.execute(
            "SELECT count(*) AS n FROM m5_ai_attempts WHERE assessment_situation_db_id=%s AND action_key=%s",
            (row["id"], action_key),
        ).fetchone()["n"]) + 1
    validation = {"code": code, "identity_status": identity_status, **(validation_details or {})}
    return dict(connection.execute("""
        INSERT INTO m5_ai_attempts
            (assessment_situation_db_id,action_key,action_type,request_id,attempt_id,boundary_sequence,
             input_checksum,intended_json,sent_json,provider_json,response_json,outcome,validation_json,attempt_no)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s::jsonb,%s) RETURNING *
    """, (row["id"], action_key, action_type, uuid4(), uuid4(), boundary_sequence,
          checksum(input_value), json.dumps(ai_trace.get("intended") or {}, ensure_ascii=False),
          json.dumps(ai_trace.get("sent") or {}, ensure_ascii=False),
          json.dumps(ai_trace.get("provider") or {}, ensure_ascii=False),
          json.dumps(ai_trace.get("response") or {}, ensure_ascii=False), outcome,
          json.dumps(validation, ensure_ascii=False), attempt_no)).fetchone())


def _evaluate(connection, *, row: dict, saved: dict, operation_key: str, rule: dict, state: dict,
              text: str, turn_id: str, adapter: SemanticDecisionAdapter):
    factual_state = dict(state)
    factual_state["dialogue_history"] = [dict(item) for item in connection.execute(
        """SELECT turn_id::text AS turn_id,sequence_no,speaker_type,speaker_id,content_text FROM m5_dialogue_turns
           WHERE assessment_situation_db_id=%s ORDER BY sequence_no""", (row["id"],)).fetchall()]
    factual_state["events"] = [dict(item) for item in connection.execute(
        """SELECT event_id::text AS event_id,sequence_no,event_type,material_id FROM m5_scenario_events
           WHERE assessment_situation_db_id=%s ORDER BY sequence_no""", (row["id"],)).fetchall()]
    request_value = {"rule": rule, "text": text, "turn_id": turn_id,
                     "state_revision": saved["revision"], "factual_state": factual_state}
    operation = None
    if rule["type"] == "semantic_decision":
        operation = connection.execute("""
            INSERT INTO m5_semantic_operations
                (assessment_situation_db_id,operation_id,operation_key,input_revision,input_checksum,status,request_json)
            VALUES (%s,%s,%s,%s,%s,'pending',%s::jsonb)
            ON CONFLICT (assessment_situation_db_id,operation_key) DO UPDATE SET operation_key=EXCLUDED.operation_key
            RETURNING *
        """, (row["id"], uuid4(), operation_key, saved["revision"], checksum(request_value),
              json.dumps(request_value, ensure_ascii=False))).fetchone()
        if operation["status"] == "completed":
            from Api.m5_rule_engine import Decision
            value = operation["result_json"]
            return Decision(RuleOutcome(value["outcome"]), value["code"], value["basis"], tuple(value["turn_ids"]),
                            value["handler_version"], value["adapter"], value.get("model"), value["controlled_test"],
                            value.get("prompt_ref"), details=value.get("details"))
    decision = evaluate_rule(rule, state=factual_state, data={}, text=text, turn_id=turn_id, semantic_adapter=adapter)
    _record_ai_attempt(connection, row=row, action_key=operation_key, action_type="semantic_decision",
                       boundary_sequence=_next_sequence(connection, int(row["id"])) - 1,
                       input_value=request_value, result=decision)
    if operation:
        current = connection.execute("SELECT status FROM m5_assessment_situations WHERE id=%s", (row["id"],)).fetchone()
        current_state = connection.execute("SELECT revision FROM m5_scenario_states WHERE assessment_situation_db_id=%s", (row["id"],)).fetchone()
        late = current["status"] not in {"active", "paused"} or int(current_state["revision"]) != int(saved["revision"])
        operation_status = "failed" if decision.outcome == RuleOutcome.ERROR else ("rejected_late" if late else "completed")
        connection.execute("""
            UPDATE m5_semantic_operations SET status=%s, result_json=%s::jsonb, completed_at=NOW() WHERE id=%s
        """, (operation_status, json.dumps(decision.as_dict(), ensure_ascii=False), operation["id"]))
        if late:
            append_event(connection, as_db_id=int(row["id"]), event_type="late_result_rejected",
                         event_key=f"late:{operation['operation_id']}", cause={"operation_id": str(operation["operation_id"])})
            from Api.m5_rule_engine import Decision
            return Decision(RuleOutcome.ERROR, "LATE_RESULT_REJECTED", "AS state changed", (turn_id,))
    return decision


def _apply_material(connection, *, row: dict, saved: dict, state: dict, material: dict, decision_row: dict,
                    turn_id: str, event_type: str, delivery: dict | None = None) -> dict | None:
    material_id = material["material_id"]
    effect_key = f"material:{material_id}"
    if effect_key in state["applied_effects"]:
        return None
    if material["disclosure_condition"].get("type") in {"semantic_request", "method_owner_unresolved"}:
        append_event(connection, as_db_id=int(row["id"]), event_type="conditional_branch_opened",
                     event_key=f"branch-opened:{material_id}",
                     cause={"turn_id": turn_id, "decision_id": str(decision_row["decision_id"])},
                     material_id=material_id, payload={"condition_confirmed": True})
        state["opened_branches"].append(material_id)
    event = append_event(
        connection, as_db_id=int(row["id"]), event_type=event_type, event_key=effect_key,
        cause={"turn_id": turn_id, "decision_id": str(decision_row["decision_id"]),
               "rule_id": decision_row["rule_id"], "rule_version": decision_row["rule_version"]},
        material_id=material_id, payload={"content": material["participant_payload"], "recipient": "assessee",
                                          **(delivery or {})},
    )
    state["applied_effects"].append(effect_key)
    state["disclosed_materials"].append(material_id)
    connection.execute("""
        INSERT INTO m5_effect_applications
            (assessment_situation_db_id,effect_key,effect_type,rule_decision_id,event_id,state_revision)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
    """, (row["id"], effect_key, event_type, decision_row["id"], event["id"], saved["revision"] + 1))
    return event


def _apply_character_response(connection, *, row: dict, saved: dict, state: dict, material: dict,
                              decision_row: dict, trigger_turn: dict, adapter: CharacterResponseAdapter) -> dict | None:
    effect_key = f"character-response:{material['material_id']}:{trigger_turn['turn_id']}"
    if effect_key in state["applied_effects"]:
        return None
    character = next((x for x in row["execution_payload_json"]["characters"]
                      if x["character_id"] == material.get("speaker_id")), None)
    if not character:
        raise ValueError("CHARACTER_RESPONSE_SPEAKER_UNRESOLVED")
    history = [dict(item) for item in connection.execute(
        """SELECT turn_id::text AS turn_id,sequence_no,speaker_type,speaker_id,content_text
           FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND sequence_no<=%s ORDER BY sequence_no""",
        (row["id"], trigger_turn["sequence_no"]),
    ).fetchall()]
    occurred = [dict(item) for item in connection.execute(
        """SELECT event_id::text AS event_id,sequence_no,event_type,material_id
           FROM m5_scenario_events WHERE assessment_situation_db_id=%s AND sequence_no<=%s ORDER BY sequence_no""",
        (row["id"], trigger_turn["sequence_no"]),
    ).fetchall()]
    raw_character = character.get("content") if isinstance(character.get("content"), dict) else character
    character_input = {
        "character_id": character["character_id"],
        "role_card": raw_character,
        "public_position": character.get("public_position") or raw_character.get("Текст"),
        "known_facts": raw_character.get("Начальные знания", character.get("known_facts", [])),
        "disclosure_constraints": {
            "material_audiences": [
                {"material_id": item["material_id"], "audience": (item.get("content") or {}).get("Аудитория", [])}
                for item in row["execution_payload_json"].get("materials", [])
            ],
            "rule": material.get("result_check") or material.get("reaction_rule"),
        },
    }
    reply = adapter.respond(material=material, character=character_input, text=trigger_turn["content_text"],
                            turn_id=str(trigger_turn["turn_id"]),
                            context={"dialogue_history": history, "events": occurred,
                                     "disclosed_materials": state["disclosed_materials"],
                                     "stage": state["current_stage"],
                                     "facilitator_only": {"must_not_be_disclosed": True}})
    return _persist_character_reply(connection, row=row, saved=saved, state=state, material=material,
                                    decision_row=decision_row, trigger_turn=trigger_turn, reply=reply)


def _append_character_turn(connection, *, row: dict, speaker_id: str, content: str, request_id: str):
    return connection.execute("""
        INSERT INTO m5_dialogue_turns
            (assessment_situation_db_id,turn_id,sequence_no,speaker_type,speaker_id,content_text,request_id)
        VALUES (%s,%s,%s,'character',%s,%s,%s) RETURNING *
    """, (row["id"], uuid4(), _next_sequence(connection, int(row["id"])), speaker_id, content, request_id)).fetchone()


def _persist_character_reply(connection, *, row: dict, saved: dict, state: dict, material: dict,
                             decision_row: dict, trigger_turn: dict, reply: CharacterReply,
                             scenario_event_id: str | None = None, recipient_ids=None,
                             scenario_event_ids=None, opened_source: dict | None = None) -> dict | None:
    effect_key = f"character-response:{material['material_id']}:{trigger_turn['turn_id']}"
    if effect_key in state["applied_effects"]:
        return None
    speaker_id = material["speaker_id"]
    _record_ai_attempt(
        connection, row=row, action_key=effect_key, action_type="character_response",
        boundary_sequence=int(trigger_turn["sequence_no"]),
        input_value={"material_id": material["material_id"], "character_id": speaker_id,
                     "turn_id": str(trigger_turn["turn_id"]), "state_revision": saved["revision"]},
        result=reply,
    )
    if reply.status != "COMPLETED" or not reply.content:
        return None
    character_turn = _append_character_turn(
        connection, row=row, speaker_id=speaker_id, content=reply.content,
        request_id=f"character:{trigger_turn['request_id']}:{material['material_id']}",
    )
    connection.execute("""
        UPDATE m5_ai_attempts SET accepted_result_ref=%s
        WHERE assessment_situation_db_id=%s AND action_key=%s AND outcome='accepted'
    """, (f"m5_dialogue_turns:{character_turn['turn_id']}", row["id"], effect_key))
    event = append_event(
        connection, as_db_id=int(row["id"]), event_type="character_response", event_key=effect_key,
        cause={"trigger_turn_id": str(trigger_turn["turn_id"]), "character_turn_id": str(character_turn["turn_id"]),
               "decision_id": str(decision_row["decision_id"]), "rule_id": decision_row["rule_id"]},
        material_id=material["material_id"],
        payload={"speaker_id": speaker_id, "response": reply.content, "adapter": reply.adapter,
                 "model": reply.model, "controlled_test": reply.controlled_test, "prompt_ref": reply.prompt_ref,
                 **({"scenario_event_id": scenario_event_id, "recipient_ids": recipient_ids or ["assessee"]}
                    if scenario_event_id else {}),
                 **({"scenario_event_ids": scenario_event_ids} if scenario_event_ids is not None else {}),
                 **({"opened_source": opened_source} if opened_source else {})})
    state["applied_effects"].append(effect_key)
    connection.execute("""
        INSERT INTO m5_effect_applications
            (assessment_situation_db_id,effect_key,effect_type,rule_decision_id,event_id,state_revision)
        VALUES (%s,%s,'character_response',%s,%s,%s) ON CONFLICT DO NOTHING
    """, (row["id"], effect_key, decision_row["id"], event["id"], saved["revision"] + 1))
    return event


def start(connection, assessment_situation_id: str) -> dict:
    row = _as_row(connection, assessment_situation_id, lock=True)
    m5_cycle_runtime.assert_collecting(
        connection, cycle_db_id=int(row["cycle_db_id"]), session_db_id=int(row["session_db_id"]),
    )
    if row["status"] == "rejected" and row["usage_scope"] != "qa":
        raise ValueError("AS_NOT_ADMITTED")
    if row["status"] == "rejected" and row["usage_scope"] == "qa" and not connection.execute(
        "SELECT 1 AS ok FROM m5_qa_overrides WHERE assessment_situation_db_id=%s AND admission_unchanged",
        (row["id"],),
    ).fetchone():
        raise ValueError("QA_SERVER_AUTHORIZATION_REQUIRED")
    if row["status"] not in {"admitted", "rejected", "active"}:
        raise ValueError("M5_AS_CANNOT_START")
    envelope = build_execution_envelope(connection, row)
    connection.execute("UPDATE m5_assessment_situations SET status='active', started_at=COALESCE(started_at,NOW()) WHERE id=%s", (row["id"],))
    saved = _state(connection, row, lock=True)
    state = deepcopy(saved["state_json"])
    state["status"] = "active"
    event = append_event(connection, as_db_id=int(row["id"]), event_type="scenario_started", event_key="scenario_started",
                         cause={"type": "C-34", "scope": row["usage_scope"]}, payload={"execution_envelope": envelope})
    for material in row["execution_payload_json"].get("initial_materials", []):
        material_id = material["material_id"]
        append_event(connection, as_db_id=int(row["id"]), event_type="material_disclosed",
                     event_key=f"initial-material:{material_id}", cause={"type": "initial_presentation"},
                     material_id=material_id, payload={"content": material, "recipient": "assessee"})
        if material_id not in state["disclosed_materials"]:
            state["disclosed_materials"].append(material_id)
    design = m5_addressed_scenario.scenario_contract(row["execution_payload_json"])
    battery = m5_battery_scenario.scenario_contract(row["execution_payload_json"])
    if battery and battery["opening"] and "battery:opening" not in state["applied_effects"]:
        opening = battery["opening"]
        material_id = opening["material_id"]
        turn = _append_character_turn(connection, row=row, speaker_id=opening["speaker_id"],
                                      content=battery["concrete_materials"][material_id]["Текст"],
                                      request_id="scenario-opening")
        state["applied_effects"].append("battery:opening")
        state["disclosed_materials"].append(material_id)
        state.setdefault("battery_audiences", {})[str(turn["turn_id"])] = ["assessee"]
        append_event(connection, as_db_id=row["id"], event_type="opening_message", event_key="battery:opening",
                     cause={"character_turn_id": str(turn["turn_id"])}, material_id=material_id,
                     payload={**opening, "recipient_ids": ["assessee"]})
    if design and not connection.execute(
        "SELECT 1 FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND request_id='scenario-opening'",
        (row["id"],),
    ).fetchone():
        opening = next(item for item in row["execution_payload_json"]["characters"]
                       if item["character_id"] == design["opening_speaker_id"])
        _append_character_turn(connection, row=row, speaker_id=opening["character_id"],
                               content=opening["public_position"], request_id="scenario-opening")
    if state != saved["state_json"]:
        _save_state(connection, saved, state)
    return {"status": "active", "participant_payload": row["snapshot_json"]["participant_payload"],
            "execution_envelope": envelope, "event": event}


class _DecisionReplayAdapter:
    def __init__(self, decisions: dict[str, object]):
        self.decisions = decisions

    def decide(self, *, rule: dict, text: str, turn_id: str, context: dict):
        return self.decisions[rule["rule_id"]]


class _CharacterReplayAdapter:
    def __init__(self, replies: dict[str, CharacterReply]):
        self.replies = replies

    def respond(self, *, material: dict, character: dict, text: str, turn_id: str, context: dict) -> CharacterReply:
        return self.replies.get(
            material["material_id"], CharacterReply("UNKNOWN", None, "detached-replay")
        )


def _candidate_rules(payload: dict, *, include_qa_unresolved: bool,
                     current_stage: str) -> list[tuple[dict, dict, str]]:
    result = []
    for material in payload["materials"]:
        condition = material["disclosure_condition"]
        event_condition = material["event_condition"]
        is_character_reaction = material.get("kind") == "character_reaction"
        if not is_character_reaction and (material.get("participant_payload") is None or condition.get("type") == "never"):
            continue
        candidates = []
        if condition.get("type") == "semantic_request":
            candidates.append(("disclosure", condition, "material_disclosed"))
        elif condition.get("type") == "method_owner_unresolved" and include_qa_unresolved:
            candidates.append(("qa_unresolved_branch", condition, "material_disclosed"))
        event_kind = event_condition.get("type", "")
        if event_kind == "semantic_author_condition" and is_character_reaction:
            candidates.append(("character_reaction", event_condition, "character_response"))
        elif event_kind == "semantic_author_condition" or event_kind == "after_first_substantive_turn" or event_kind.startswith("after_first_"):
            candidates.append(("mandatory", event_condition, "mandatory_update"))
        elif is_character_reaction and event_kind.startswith("on_"):
            candidates.append(("character_reaction", event_condition, "character_response"))
        for purpose, specification, event_type in candidates:
            rule_id = f"{material['material_id']}:{purpose}"
            result.append((material, {
                "rule_id": rule_id, "version": "2", "type": "semantic_decision",
                "decision_code": specification.get("type", "semantic"), "condition": specification,
                "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"], "true_code": "MATCH",
            }, event_type))
    stages = sorted(payload.get("scenario", []), key=lambda x: x["order"])
    for stage in stages:
        if stage["step_id"] != current_stage:
            continue
        result.append(({}, {
            "rule_id": f"{payload['case_id']}:{stage['step_id']}:completion", "version": "1",
            "type": "semantic_decision", "decision_code": "STAGE_COMPLETION",
            "condition": {"stage": stage["title"], "rules": stage["rules"]},
            "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"], "true_code": "MATCH",
        }, "stage_transitioned"))
    return result


def _record_addressed_attempts(connection, *, row: dict, turn: dict, attempt: dict, decisions: dict) -> None:
    for event_id, (rule, decision) in decisions.items():
        _record_ai_attempt(
            connection, row=row, action_key=f"{turn['request_id']}:{event_id}", action_type="semantic_decision",
            boundary_sequence=turn["sequence_no"], attempt_no=attempt["attempt_no"],
            input_value={"rule": rule, "turn_id": str(turn["turn_id"]), "state_revision": attempt["input_revision"]},
            result=decision, validation_details={
                "request_id": turn["request_id"],
                "turn_id": str(turn["turn_id"]),
                "turn_attempt_token": str(attempt["attempt_token"]),
                "input_revision": attempt["input_revision"],
                "rule_id": event_id,
                "rule_version": rule["version"],
                "result": {"outcome": decision.outcome.value, "code": decision.code, "basis": decision.basis,
                           "handler_version": decision.handler_version},
            },
        )


def _dialogue_review_refs(run, attempt, *, previous=None):
    return {
        **{key: str(value) for key, value in (run or {}).items() if key != "run_no"},
        "phase": "dialogue", "operation_id": attempt["request_id"], "turn_id": str(attempt["turn_id"]),
        "operation_attempt": attempt["attempt_no"], "attempt_token": str(attempt["attempt_token"]),
        **({"previous_attempt_token": str(previous["attempt_token"])} if previous else {}),
    }


def _record_dialogue_attempt(connection, run, refs, turn, attempt, *, status, code=None, decision=None):
    if not run:
        return
    from Api import cycle_review_store

    rule_id, failure = decision or (None, None)
    cycle_review_store.append(connection, run["run_no"], "dialogue_attempt_outcome", refs, {
        "status": status, "code": code, "sequence_no": turn["sequence_no"], "input_revision": attempt["input_revision"],
        **({"rule_id": rule_id, "basis": failure.basis} if failure else {}),
    })


def _record_replaced_turn_attempt(connection, run, turn, previous):
    if not run or not previous:
        return
    refs = _dialogue_review_refs(run, previous)
    if previous["status"] == "pending":
        _record_dialogue_attempt(connection, run, refs, turn, previous, status="superseded",
                                 code="M5_TURN_ATTEMPT_SUPERSEDED")
    elif previous["status"] == "failed":
        # A retry can still consume an operation recorded before immutable receipts were available.
        saved = connection.execute("""SELECT 1 FROM internal_cycle_review_events
            WHERE run_no=%s AND kind='dialogue_attempt_outcome' AND scope->>'attempt_token'=%s LIMIT 1""",
            (run["run_no"], refs["attempt_token"])).fetchone()
        if not saved:
            _record_dialogue_attempt(connection, run, refs, turn, previous, status="failed", code=previous["error_code"])


def _queue_failed_turn_review(connection, run, operation):
    if run:
        from Api import cycle_review_publication, cycle_review_snapshot

        cycle_review_publication.queue_terminal(connection, run, state=cycle_review_snapshot.dialogue_failure(operation))


def _fail_detached_turn(connection_factory, *, row: dict, turn: dict, attempt: dict,
                        operation_ref: str, error: Exception, review_run=None, review_refs=None) -> None:
    with connection_factory() as connection:
        connection.execute("SELECT id FROM m5_cycles WHERE id=%s FOR UPDATE", (row["cycle_db_id"],))
        current = connection.execute(
            "SELECT * FROM m5_turn_operations WHERE assessment_situation_db_id=%s AND request_id=%s FOR UPDATE",
            (row["id"], turn["request_id"]),
        ).fetchone()
        failure = None
        if isinstance(error, m5_addressed_scenario.SemanticTurnError):
            _record_addressed_attempts(connection, row=row, turn=turn, attempt=attempt, decisions=error.decisions)
            code = str(error)
            failure = next(((rule_id, decision) for rule_id, (_, decision) in error.decisions.items()
                            if decision.outcome == RuleOutcome.ERROR and decision.code == code), None)
        elif isinstance(error, ValueError) and str(error) == SAVED_DECISION_MISMATCH:
            code = SAVED_DECISION_MISMATCH
        else:
            code = type(error).__name__
        if not current or current["attempt_token"] != attempt["attempt_token"] or current["status"] != "pending":
            connection.commit()
            return
        m5_cycle_runtime.end_blocking_wait(
            connection, cycle_db_id=int(row["cycle_db_id"]), session_db_id=int(row["session_db_id"]),
            operation_ref=operation_ref, reason="m5_turn_provider_failed",
        )
        stopped = connection.execute(
            "UPDATE m5_turn_operations SET status='failed',error_code=%s,completed_at=NOW() WHERE id=%s RETURNING *",
            (code[:200], current["id"]),
        ).fetchone()
        _record_dialogue_attempt(connection, review_run, review_refs, turn, attempt, status="failed",
                                 code=stopped["error_code"], decision=failure)
        _queue_failed_turn_review(connection, review_run, stopped)
        connection.commit()


def read_applied_turn_receipt(connection, *, assessment_situation_id: str,
                              request_id: str, turn_id: str, content: str) -> dict | None:
    """Read an already applied exact operation without admitting a new write."""
    row = _as_row(connection, assessment_situation_id, lock=True)
    return _applied_turn_receipt(connection, row=row, request_id=request_id, turn_id=turn_id, content=content)


def _applied_turn_receipt(connection, *, row: dict, request_id: str, turn_id: str, content: str) -> dict | None:
    # The immutable applied receipt needs only a read.
    operation = connection.execute(
        "SELECT turn_id,request_checksum,status,result_json FROM m5_turn_operations "
        "WHERE assessment_situation_db_id=%s AND request_id=%s",
        (row["id"], request_id),
    ).fetchone()
    if operation is None:
        return None
    request_checksum = checksum({"turn_id": turn_id, "content": content})
    if (str(operation["turn_id"]) != turn_id
            or operation["request_checksum"] != request_checksum):
        raise ValueError("M5_IDEMPOTENCY_PAYLOAD_MISMATCH")
    if operation["status"] != "applied":
        return None
    return {**dict(operation["result_json"]), "idempotent": True}


def _saved_spec06_network_failure(connection, *, situation: dict, operation: dict, payload: dict) -> dict | None:
    if payload.get("case_id") != "CASE.SPEC.06" or not m5_battery_scenario.scenario_contract(payload):
        return None
    failures = connection.execute("""
        SELECT attempt_no,boundary_sequence,provider_json,validation_json
        FROM m5_ai_attempts
        WHERE assessment_situation_db_id=%s AND action_key=%s AND outcome='technical_failure'
          AND attempt_no<=%s AND response_json='{}'::jsonb
          AND validation_json->>'code'='PROVIDER_CALL_FAILED'
          AND validation_json#>>'{result,code}'='SEMANTIC_ADAPTER_ERROR'
          AND validation_json->>'turn_id'=%s
        ORDER BY attempt_no
    """, (situation["id"], operation["request_id"] + ":E02_LIMIT", operation["attempt_no"],
          str(operation["turn_id"]))).fetchall()
    for failure in failures:
        provider = failure["provider_json"]
        transport = provider.get("transport_attempts")
        if (transport and all(item.get("outcome") == "network_error" for item in transport)
                and not (provider.get("request_id") or provider.get("finish_reason") or provider.get("usage"))):
            return failure
    return None


_LOCAL_SPEC06_CHECKPOINT_ERRORS = {SAVED_DECISION_MISMATCH, "ValueError"}


def _saved_spec06_decisions(connection, *, situation: dict, operation: dict, failure: dict) -> dict:
    first_failure = (operation["error_code"] == "SEMANTIC_ADAPTER_ERROR"
                     and operation["attempt_no"] == failure["attempt_no"])
    # A local checkpoint check can fail before the provider budget is used.
    local_failure = (operation["error_code"] in _LOCAL_SPEC06_CHECKPOINT_ERRORS
                     and operation["attempt_no"] == failure["attempt_no"] + 1)
    if (operation["status"] != "failed" or not (first_failure or local_failure)
            or failure["validation_json"].get("input_revision") != operation["input_revision"]):
        return {}
    request_prefix = operation["request_id"] + ":"
    records = connection.execute("""
        SELECT a.attempt_no,a.input_checksum,a.sent_json,a.response_json,a.validation_json
        FROM m5_ai_attempts a JOIN m5_scenario_states s
          ON s.assessment_situation_db_id=a.assessment_situation_db_id
        WHERE a.assessment_situation_db_id=%s AND starts_with(a.action_key,%s) AND a.attempt_no=%s
          AND a.outcome='accepted' AND a.accepted_result_ref IS NULL
          AND a.validation_json->>'identity_status'='sent_matches_snapshot'
          AND a.validation_json->>'turn_attempt_token'=%s
          AND a.validation_json->>'turn_id'=%s AND a.boundary_sequence=%s AND s.revision=%s
          AND NOT EXISTS (SELECT 1 FROM m5_dialogue_turns t WHERE t.assessment_situation_db_id=a.assessment_situation_db_id
                          AND t.speaker_type='assessee' AND t.sequence_no>a.boundary_sequence)
          AND NOT EXISTS (SELECT 1 FROM m5_rule_decisions d WHERE d.assessment_situation_db_id=a.assessment_situation_db_id
                          AND starts_with(d.decision_key,%s))
          AND NOT EXISTS (SELECT 1 FROM m5_ai_attempts later WHERE later.assessment_situation_db_id=a.assessment_situation_db_id
                          AND starts_with(later.action_key,%s) AND later.attempt_no>a.attempt_no)
        ORDER BY a.id
    """, (situation["id"], request_prefix, failure["attempt_no"],
          failure["validation_json"].get("turn_attempt_token"), str(operation["turn_id"]),
          failure["boundary_sequence"], operation["input_revision"], request_prefix, request_prefix)).fetchall()
    expected = [("SCENARIO_CONTROL", "CONTINUE"), ("SCENARIO_AUDIENCE", "MATCH")]
    if [(record["validation_json"]["rule_id"], record["validation_json"]["result"]["code"])
            for record in records] != expected:
        return {}
    return {record["validation_json"]["rule_id"]: record for record in records}


class _ResumeSemanticAdapter:
    def __init__(self, adapter, *, reader, checkpoints, input_revision):
        self.adapter = adapter
        self.reader = reader
        self.checkpoints = checkpoints
        self.input_revision = input_revision

    def decide(self, *, rule: dict, text: str, turn_id: str, context: dict):
        checkpoint = self.checkpoints.get(rule["rule_id"])
        if checkpoint is None:
            return self.adapter.decide(rule=rule, text=text, turn_id=turn_id, context=context)
        request = {"rule": rule, "turn_id": turn_id, "state_revision": self.input_revision}
        if checkpoint["input_checksum"] != checksum(request) and rule["rule_id"] == "SCENARIO_CONTROL":
            # Resume the previously verified request if this turn predates the intent guidance.
            condition = {key: rule["condition"][key] for key in ("rule", "finish")}
            rule = {**rule, "condition": condition}
            request["rule"] = rule
        if checkpoint["input_checksum"] != checksum(request):
            raise ValueError(SAVED_DECISION_MISMATCH)
        try:
            return self.reader.restore_decision(rule=rule, text=text, turn_id=turn_id,
                                                context=context, checkpoint=checkpoint)
        except ValueError as exc:
            if (str(exc) != SAVED_DECISION_MISMATCH or rule["rule_id"] != "SCENARIO_AUDIENCE"
                    or "audience_routing" not in context["state"]):
                raise
            # An in-flight turn may have a verified audience request from before the routing context.
            legacy_state = {key: value for key, value in context["state"].items() if key != "audience_routing"}
            return self.reader.restore_decision(rule=rule, text=text, turn_id=turn_id,
                                                context={**context, "state": legacy_state}, checkpoint=checkpoint)


def can_retry_saved_battery_turn(connection, *, situation: dict, operation: dict) -> bool:
    if (operation["status"] != "failed"
            or operation["error_code"] not in (_LOCAL_SPEC06_CHECKPOINT_ERRORS
                                               | {"SEMANTIC_ADAPTER_ERROR", "SEMANTIC_OUTPUT_INVALID"})):
        return False
    payload = situation.get("execution_payload_json")
    if payload is None:
        payload = connection.execute(
            "SELECT execution_payload_json FROM m5_assessment_situations WHERE id=%s", (situation["id"],),
        ).fetchone()["execution_payload_json"]
    failure = _saved_spec06_network_failure(connection, situation=situation, operation=operation, payload=payload)
    if failure:
        return bool(_saved_spec06_decisions(connection, situation=situation, operation=operation, failure=failure))
    return _can_retry_saved_battery_output(connection, situation=situation, operation=operation, payload=payload)


def _can_retry_saved_battery_output(connection, *, situation: dict, operation: dict, payload: dict) -> bool:
    if operation["status"] != "failed":
        return False
    truncated_audience = (operation["error_code"] == "SEMANTIC_ADAPTER_ERROR"
                          and m5_battery_scenario.supports_compact_audience(payload))
    factless_clarification = (
        operation["error_code"] == "SEMANTIC_OUTPUT_INVALID" and payload.get("case_id") == "CASE.SPEC.08"
        and any(event["id"] == "E04_CLARIFY" and event["kind"] == "reply" and not event["fact_ids"]
                for event in (m5_battery_scenario.scenario_contract(payload) or {}).get("events", []))
    )
    if not (truncated_audience or factless_clarification):
        return False
    failure = connection.execute("""
        SELECT a.outcome,a.validation_json->>'rule_id' AS rule_id,
               a.validation_json#>>'{result,basis}' AS basis,a.provider_json->>'finish_reason' AS finish_reason
        FROM m5_ai_attempts a JOIN m5_scenario_states s
          ON s.assessment_situation_db_id=a.assessment_situation_db_id
        WHERE a.assessment_situation_db_id=%s AND starts_with(a.action_key,%s)
          AND a.attempt_no=%s AND s.revision=%s
        ORDER BY a.id DESC LIMIT 1
    """, (situation["id"], operation["request_id"] + ":", operation["attempt_no"],
          operation["input_revision"])).fetchone()
    return bool(failure and (
        (truncated_audience and failure["rule_id"] == "SCENARIO_AUDIENCE"
         and failure["outcome"] == "technical_failure" and failure["finish_reason"] == "length")
        or (factless_clarification and failure["rule_id"] == "E04_CLARIFY"
            and failure["outcome"] == "rejected" and failure["basis"] == "invalid details.fact_ids")
    ))


def submit_turn_detached(*, assessment_situation_id: str, request_id: str, turn_id: str, content: str,
                         semantic_adapter: SemanticDecisionAdapter | None = None,
                         character_adapter: CharacterResponseAdapter | None = None,
                         connection_factory=None, enqueue_interim_by: int | None = None) -> dict:
    """Execute provider work between two committed DB phases, fenced by AS state revision."""
    if connection_factory is None:
        from Api.database import get_connection as connection_factory

    from Api import cycle_review_capture, cycle_review_store

    attempt_token = uuid4()
    operation_ref = f"m5-turn:{assessment_situation_id}:{request_id}:{attempt_token}"
    compact_audience = False
    checkpoints = {}
    with connection_factory() as connection:
        row = _as_row(connection, assessment_situation_id, lock=True)
        receipt = _applied_turn_receipt(
            connection, row=row, request_id=request_id, turn_id=turn_id, content=content,
        )
        if receipt is not None:
            return receipt
        m5_cycle_runtime.assert_collecting(
            connection, cycle_db_id=int(row["cycle_db_id"]), session_db_id=int(row["session_db_id"]),
        )
        if row["status"] != "active":
            raise ValueError("M5_AS_NOT_ACTIVE")
        saved = _state(connection, row, lock=True)
        payload = row["execution_payload_json"]
        sealed_runtime = _sealed_runtime(payload)
        is_addressed = sealed_runtime is not None
        request_checksum = checksum({"turn_id": turn_id, "content": content})
        existing_operation = connection.execute(
            "SELECT * FROM m5_turn_operations WHERE assessment_situation_db_id=%s AND request_id=%s FOR UPDATE",
            (row["id"], request_id),
        ).fetchone()
        if existing_operation:
            if existing_operation["request_checksum"] != request_checksum:
                raise ValueError("M5_IDEMPOTENCY_PAYLOAD_MISMATCH")
            if existing_operation["status"] == "applied":
                return {**dict(existing_operation["result_json"]), "idempotent": True}
            if is_addressed:
                if existing_operation["status"] == "rejected_late":
                    raise ValueError(existing_operation["error_code"])
                if existing_operation["input_revision"] != saved["revision"]:
                    raise ValueError("M5_STATE_REVISION_CONFLICT")
            if existing_operation["status"] == "pending" and existing_operation["locked_at"] > datetime.now(existing_operation["locked_at"].tzinfo) - timedelta(minutes=2):
                raise ValueError("M5_TURN_OPERATION_IN_PROGRESS")
            if payload.get("case_id") == "CASE.SPEC.06":
                failure = _saved_spec06_network_failure(connection, situation=row, operation=existing_operation, payload=payload)
                if failure:
                    checkpoints = _saved_spec06_decisions(connection, situation=row, operation=existing_operation,
                                                          failure=failure)
                    if not checkpoints:
                        raise ValueError("M5_SAVED_TURN_RETRY_UNAVAILABLE")
                else:
                    compact_audience = _can_retry_saved_battery_output(
                        connection, situation=row, operation=existing_operation, payload=payload,
                    )
            attempt = connection.execute("""
                UPDATE m5_turn_operations SET status='pending',attempt_token=%s,attempt_no=attempt_no+1,
                    input_revision=%s,locked_at=NOW(),error_code=NULL WHERE id=%s RETURNING *
            """, (attempt_token, saved["revision"], existing_operation["id"])).fetchone()
        else:
            attempt = connection.execute("""
                INSERT INTO m5_turn_operations
                    (assessment_situation_db_id,request_id,turn_id,request_checksum,input_revision,status,attempt_token)
                VALUES (%s,%s,%s,%s,%s,'pending',%s) RETURNING *
            """, (row["id"], request_id, UUID(turn_id), request_checksum, saved["revision"], attempt_token)).fetchone()
        turn = connection.execute(
            "SELECT * FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND request_id=%s",
            (row["id"], request_id),
        ).fetchone() or connection.execute("""
            INSERT INTO m5_dialogue_turns
                (assessment_situation_db_id,turn_id,sequence_no,speaker_type,speaker_id,content_text,request_id)
            VALUES (%s,%s,%s,'assessee','assessee',%s,%s) RETURNING *
        """, (row["id"], UUID(turn_id), _next_sequence(connection, int(row["id"])), content, request_id)).fetchone()
        if str(turn["turn_id"]) != turn_id or turn["content_text"] != content:
            raise ValueError("M5_IDEMPOTENCY_PAYLOAD_MISMATCH")
        m5_cycle_runtime.begin_blocking_wait(
            connection, cycle_db_id=int(row["cycle_db_id"]), session_db_id=int(row["session_db_id"]),
            operation_ref=operation_ref, reason="m5_turn_provider_wait",
        )
        state = deepcopy(saved["state_json"])
        factual_state = _factual_state(connection, row, state, turn)
        run = cycle_review_store.for_situation(connection, row["id"])
        _record_replaced_turn_attempt(connection, run, turn, existing_operation)
        connection.commit()

    refs = _dialogue_review_refs(run, attempt, previous=existing_operation)
    try:
        with cycle_review_capture.observing(run, connection_factory, **refs):
            cycle_review_capture.record("dialogue_input", factual_state)
            operations = payload.get("ai_operations") or {}
            if semantic_adapter is None and not operations.get("semantic_decision"):
                raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "Frozen semantic AI configuration is missing.")
            if character_adapter is None and not operations.get("character_response"):
                raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "Frozen character AI configuration is missing.")
            adapter = semantic_adapter or DeepSeekSemanticAdapter(operation=operations["semantic_decision"])
            if checkpoints:
                reader = adapter if isinstance(adapter, DeepSeekSemanticAdapter) else DeepSeekSemanticAdapter(
                    operation=operations["semantic_decision"],
                )
                adapter = _ResumeSemanticAdapter(adapter, reader=reader, checkpoints=checkpoints,
                                                 input_revision=attempt["input_revision"])
            responder = character_adapter or DeepSeekCharacterAdapter(operation=operations["character_response"])
            addressed_plan = None
            if is_addressed:
                addressed_plan = sealed_runtime.plan_turn(
                    payload, factual_state, text=content, turn_id=turn_id, semantic=adapter, character=responder,
                    **({"compact_audience": True} if compact_audience else {}),
                )
            else:
                decisions, replies = _plan_legacy_provider_turn(payload, factual_state, content, turn_id, adapter, responder)
    except Exception as exc:
        _fail_detached_turn(connection_factory, row=row, turn=turn, attempt=attempt,
                            operation_ref=operation_ref, error=exc, review_run=run, review_refs=refs)
        raise

    with connection_factory() as connection:
        _as_row(connection, assessment_situation_id, lock=True)
        operation = connection.execute(
            "SELECT * FROM m5_turn_operations WHERE assessment_situation_db_id=%s AND request_id=%s FOR UPDATE",
            (row["id"], request_id),
        ).fetchone()
        if addressed_plan is not None:
            _record_addressed_attempts(connection, row=row, turn=turn, attempt=attempt,
                                       decisions=addressed_plan.decisions)
        if not operation or operation["attempt_token"] != attempt["attempt_token"] or operation["status"] != "pending":
            connection.commit()
            raise ValueError("M5_TURN_ATTEMPT_SUPERSEDED")
        m5_cycle_runtime.end_blocking_wait(
            connection, cycle_db_id=int(row["cycle_db_id"]),
            session_db_id=int(row["session_db_id"]), operation_ref=operation_ref,
            reason="m5_turn_provider_finished",
        )
        try:
            with connection.transaction():
                result = submit_turn(
                    connection, assessment_situation_id=assessment_situation_id, request_id=request_id,
                    turn_id=turn_id, content=content,
                    semantic_adapter=adapter if is_addressed else _DecisionReplayAdapter(decisions),
                    character_adapter=responder if is_addressed else _CharacterReplayAdapter(replies),
                    expected_revision=int(operation["input_revision"]), addressed_plan=addressed_plan,
                    addressed_attempt_no=attempt["attempt_no"] if is_addressed else None,
                    enqueue_interim_by=enqueue_interim_by,
                )
        except Exception as exc:
            code = str(exc)
            status = "rejected_late" if code in {"M5_AS_NOT_ACTIVE", "M5_STATE_REVISION_CONFLICT", "M5_TURN_SUPERSEDED", "M7_COLLECTION_CLOSED", "M7_TIME_LIMIT_REACHED"} else "failed"
            stopped = connection.execute(
                "UPDATE m5_turn_operations SET status=%s,error_code=%s,completed_at=NOW() WHERE id=%s RETURNING *",
                (status, code, operation["id"]),
            ).fetchone()
            _record_dialogue_attempt(connection, run, refs, turn, attempt, status=status, code=stopped["error_code"])
            if status == "failed":
                _queue_failed_turn_review(connection, run, stopped)
            connection.commit()
            raise
        if is_addressed:
            result = jsonable_encoder(result)
        connection.execute(
            "UPDATE m5_turn_operations SET status='applied',result_json=%s::jsonb,completed_at=NOW() WHERE id=%s",
            (json.dumps(result, ensure_ascii=False, default=str), operation["id"]),
        )
        _record_dialogue_attempt(connection, run, refs, turn, attempt, status="applied")
        connection.commit()
        return result


def _factual_state(connection, row: dict, state: dict, turn: dict) -> dict:
    sequence = turn["sequence_no"]
    return {
        **state,
        "dialogue_history": [dict(item) for item in connection.execute(
            "SELECT turn_id::text AS turn_id,sequence_no,speaker_type,speaker_id,content_text "
            "FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND sequence_no<=%s ORDER BY sequence_no",
            (row["id"], sequence),
        ).fetchall()],
        "events": [dict(item) for item in connection.execute(
            "SELECT event_id::text AS event_id,sequence_no,event_type,material_id "
            "FROM m5_scenario_events WHERE assessment_situation_db_id=%s AND sequence_no<=%s ORDER BY sequence_no",
            (row["id"], sequence),
        ).fetchall()],
    }


def _plan_legacy_provider_turn(payload, factual_state, content, turn_id, adapter, responder):
    rules = _candidate_rules(
        payload, include_qa_unresolved=isinstance(adapter, ControlledSemanticAdapter),
        current_stage=factual_state["current_stage"],
    )
    decisions = {rule["rule_id"]: evaluate_rule(
        rule, state=factual_state, data={}, text=content, turn_id=turn_id, semantic_adapter=adapter,
    ) for _, rule, _ in rules}
    replies = {}
    for material, rule, _ in rules:
        if not material or decisions[rule["rule_id"]].outcome != RuleOutcome.TRUE or not rule["rule_id"].endswith(":character_reaction"):
            continue
        character = next((item for item in payload["characters"] if item["character_id"] == material.get("speaker_id")), None)
        if not character:
            continue
        raw_character = character.get("content") if isinstance(character.get("content"), dict) else character
        character_input = {
            "character_id": character["character_id"], "role_card": raw_character,
            "public_position": character.get("public_position") or raw_character.get("Текст"),
            "known_facts": raw_character.get("Начальные знания", character.get("known_facts", [])),
            "disclosure_constraints": {"material_audiences": [
                {"material_id": item["material_id"], "audience": (item.get("content") or {}).get("Аудитория", [])}
                for item in payload.get("materials", [])
            ], "rule": material.get("result_check") or material.get("reaction_rule")},
        }
        replies[material["material_id"]] = responder.respond(
            material=material, character=character_input, text=content, turn_id=turn_id,
            context={"dialogue_history": factual_state["dialogue_history"],
                     "events": factual_state["events"],
                     "disclosed_materials": factual_state["disclosed_materials"],
                     "stage": factual_state["current_stage"],
                     "facilitator_only": {"must_not_be_disclosed": True}},
        )

    return decisions, replies


def submit_turn(connection, *, assessment_situation_id: str, request_id: str, turn_id: str, content: str,
                semantic_adapter: SemanticDecisionAdapter | None = None,
                character_adapter: CharacterResponseAdapter | None = None,
                expected_revision: int | None = None,
                addressed_plan: m5_addressed_scenario.TurnPlan | m5_battery_scenario.BatteryTurn | None = None,
                addressed_attempt_no: int | None = None,
                enqueue_interim_by: int | None = None) -> dict:
    row = _as_row(connection, assessment_situation_id, lock=True)
    m5_cycle_runtime.assert_collecting(
        connection, cycle_db_id=int(row["cycle_db_id"]), session_db_id=int(row["session_db_id"]),
    )
    if row["status"] != "active":
        raise ValueError("M5_AS_NOT_ACTIVE")
    existing = connection.execute("SELECT * FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND request_id=%s",
                                  (row["id"], request_id)).fetchone()
    saved = _state(connection, row, lock=True)
    if expected_revision is not None and int(saved["revision"]) != int(expected_revision):
        raise ValueError("M5_STATE_REVISION_CONFLICT")
    state = deepcopy(saved["state_json"])
    turn = existing or connection.execute("""
            INSERT INTO m5_dialogue_turns (assessment_situation_db_id,turn_id,sequence_no,speaker_type,speaker_id,content_text,request_id)
            VALUES (%s,%s,%s,'assessee','assessee',%s,%s) RETURNING *
        """, (row["id"], UUID(turn_id), _next_sequence(connection, int(row["id"])), content, request_id)).fetchone()
    if existing and (str(existing["turn_id"]) != turn_id or existing["content_text"] != content):
        raise ValueError("M5_IDEMPOTENCY_PAYLOAD_MISMATCH")
    events = []
    payload = row["execution_payload_json"]
    operations = row["execution_payload_json"].get("ai_operations") or {}
    if semantic_adapter is None and not operations.get("semantic_decision"):
        raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "Frozen semantic AI configuration is missing.")
    if character_adapter is None and not operations.get("character_response"):
        raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "Frozen character AI configuration is missing.")
    adapter = semantic_adapter or DeepSeekSemanticAdapter(operation=operations["semantic_decision"])
    responder = character_adapter or DeepSeekCharacterAdapter(operation=operations["character_response"])
    if _sealed_runtime(payload):
        return _submit_addressed_turn(
            connection, row=row, saved=saved, state=state, turn=turn, existing=bool(existing),
            plan=addressed_plan, semantic=adapter, character=responder, detached=expected_revision is not None,
            ai_attempt_no=addressed_attempt_no, enqueue_interim_by=enqueue_interim_by,
        )
    for material in payload["materials"]:
        condition = material["disclosure_condition"]
        event_condition = material["event_condition"]
        is_character_reaction = material.get("kind") == "character_reaction"
        if not is_character_reaction and (material.get("participant_payload") is None or condition.get("type") == "never"):
            continue
        candidates = []
        if condition.get("type") == "semantic_request":
            candidates.append(("disclosure", condition, "material_disclosed"))
        elif condition.get("type") == "method_owner_unresolved" and isinstance(adapter, ControlledSemanticAdapter):
            candidates.append(("qa_unresolved_branch", condition, "material_disclosed"))
        event_kind = event_condition.get("type", "")
        if event_kind == "semantic_author_condition" and is_character_reaction:
            candidates.append(("character_reaction", event_condition, "character_response"))
        elif event_kind == "semantic_author_condition":
            candidates.append(("mandatory", event_condition, "mandatory_update"))
        elif event_kind == "after_first_substantive_turn":
            candidates.append(("mandatory", event_condition, "mandatory_update"))
        elif event_kind.startswith("after_first_"):
            candidates.append(("mandatory", event_condition, "mandatory_update"))
        elif is_character_reaction and event_kind.startswith("on_"):
            candidates.append(("character_reaction", event_condition, "character_response"))
        for purpose, specification, event_type in candidates:
            rule_id = f"{material['material_id']}:{purpose}"
            rule = {"rule_id": rule_id, "version": "2", "type": "semantic_decision",
                    "decision_code": specification.get("type", "semantic"), "condition": specification,
                    "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"], "true_code": "MATCH"}
            decision = _evaluate(connection, row=row, saved=saved, operation_key=f"{request_id}:{rule_id}",
                                 rule=rule, state=state, text=content, turn_id=str(turn["turn_id"]), adapter=adapter)
            decision_row = _record_decision(connection, row=row, saved=saved,
                                            key=f"{request_id}:{rule_id}", rule=rule, decision=decision)
            if decision.outcome == RuleOutcome.TRUE:
                event = (_apply_character_response(connection, row=row, saved=saved, state=state, material=material,
                                                   decision_row=decision_row, trigger_turn=turn, adapter=responder)
                         if purpose == "character_reaction" else
                         _apply_material(connection, row=row, saved=saved, state=state, material=material,
                                         decision_row=decision_row, turn_id=str(turn["turn_id"]), event_type=event_type))
                if event:
                    events.append(event)
    stages = sorted(payload.get("scenario", []), key=lambda x: x["order"])
    current_index = next((i for i, item in enumerate(stages) if item["step_id"] == state["current_stage"]), None)
    if current_index is not None:
        stage = stages[current_index]
        rule = {"rule_id": f"{payload['case_id']}:{stage['step_id']}:completion", "version": "1",
                "type": "semantic_decision", "decision_code": "STAGE_COMPLETION",
                "condition": {"stage": stage["title"], "rules": stage["rules"]},
                "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"], "true_code": "MATCH"}
        decision = _evaluate(connection, row=row, saved=saved, operation_key=f"{request_id}:{rule['rule_id']}",
                             rule=rule, state=state, text=content, turn_id=str(turn["turn_id"]), adapter=adapter)
        decision_row = _record_decision(connection, row=row, saved=saved, key=f"{request_id}:{rule['rule_id']}",
                                        rule=rule, decision=decision)
        if decision.outcome == RuleOutcome.TRUE:
            target = stages[current_index + 1]["step_id"] if current_index + 1 < len(stages) else "ready_for_scenario_end"
            event = append_event(connection, as_db_id=int(row["id"]), event_type="stage_transitioned",
                                 event_key=f"stage:{stage['step_id']}:{target}",
                                 cause={"turn_id": str(turn["turn_id"]), "decision_id": str(decision_row["decision_id"]),
                                        "rule_id": rule["rule_id"]}, payload={"from": stage["step_id"], "to": target})
            state["current_stage"] = target
            events.append(event)
    if state != saved["state_json"]:
        _save_state(connection, saved, state)
    if existing:
        events = [dict(x) for x in connection.execute(
            """SELECT * FROM m5_scenario_events WHERE assessment_situation_db_id=%s
               AND (cause_json->>'turn_id'=%s OR cause_json->>'trigger_turn_id'=%s) ORDER BY sequence_no""",
            (row["id"], str(turn["turn_id"]), str(turn["turn_id"]))).fetchall()]
    return {"turn": dict(turn), "events": events, "idempotent": bool(existing)}


def _submit_addressed_turn(connection, *, row: dict, saved: dict, state: dict, turn: dict,
                           existing: bool, plan, semantic, character, detached: bool,
                           ai_attempt_no: int | None, enqueue_interim_by: int | None) -> dict:
    turn_id = str(turn["turn_id"])
    request_id = turn["request_id"]
    if existing and not detached:
        events = connection.execute("""
            SELECT * FROM m5_scenario_events WHERE assessment_situation_db_id=%s
              AND (cause_json->>'turn_id'=%s OR cause_json->>'trigger_turn_id'=%s) ORDER BY sequence_no
        """, (row["id"], turn_id, turn_id)).fetchall()
        return {"turn": dict(turn), "events": [dict(event) for event in events], "idempotent": True}

    latest = connection.execute("""
        SELECT max(sequence_no) AS seq FROM m5_dialogue_turns
        WHERE assessment_situation_db_id=%s AND speaker_type='assessee'
    """, (row["id"],)).fetchone()
    if latest["seq"] != turn["sequence_no"]:
        raise ValueError("M5_TURN_SUPERSEDED")
    if state["status"] != "active" or state["current_stage"] not in {"S2", "S3"}:
        raise ValueError("M5_AS_NOT_ACTIVE")
    payload = row["execution_payload_json"]
    design = m5_addressed_scenario.scenario_contract(payload)
    if plan is None:
        plan = _sealed_runtime(payload).plan_turn(
            payload, _factual_state(connection, row, state, turn), text=turn["content_text"],
            turn_id=turn_id, semantic=semantic, character=character,
        )
    decisions = {}
    for event_id, (rule, decision) in plan.decisions.items():
        key = f"{request_id}:{event_id}"
        if not detached:
            _record_ai_attempt(connection, row=row, action_key=key, action_type="semantic_decision",
                               boundary_sequence=turn["sequence_no"], input_value={
                                   "rule": rule, "turn_id": turn_id, "state_revision": saved["revision"],
                               }, result=decision)
        decisions[event_id] = _record_decision(connection, row=row, saved=saved, key=key, rule=rule,
                                               decision=decision,
                                               ai_attempt_no=decision.source_attempt_no or ai_attempt_no)

    if plan.ending:
        battery = m5_battery_scenario.scenario_contract(payload)
        events = []
        after_replies = battery and plan.ending_after_replies
        if battery and (after_replies or (battery.get("student") and plan.replies)):
            events = _apply_battery_plan(connection, row, saved, state, turn, plan, decisions)
            if state != saved["state_json"]:
                _save_state(connection, saved, state)
        reason = "participant_final_submission" if plan.ending == "FINAL" else "participant_ended_scenario"
        if after_replies:
            reason = "scenario_completed_after_replies"
        result = transition(
            connection, assessment_situation_id=str(row["assessment_situation_id"]), action="scenario_end",
            reason=reason, request_id=f"turn:{turn_id}",
            scenario_event_id=(battery["finish"].get("ID", "SCENARIO_COMPLETION")
                               if battery and plan.ending == "FINAL" else None),
        )
        if enqueue_interim_by is not None:
            from Api.m10_orchestration import enqueue_handoff
            handoff = build_c45(connection, str(row["assessment_situation_id"]), mode="interim")
            enqueue_handoff(connection, handoff_id=str(handoff["handoff_id"]), created_by=enqueue_interim_by)
        return {"turn": dict(turn), "events": [*events, result["event"]], "idempotent": False}

    if isinstance(plan, m5_battery_scenario.BatteryTurn):
        events = _apply_battery_plan(connection, row, saved, state, turn, plan, decisions)
        if state != saved["state_json"]:
            _save_state(connection, saved, state)
        return {"turn": dict(turn), "events": events, "idempotent": False}

    events = []
    if plan.fragments is not None:
        state.setdefault("turn_fragments", {})[turn_id] = plan.fragments
    materials = {item["material_id"]: item for item in payload["materials"]}
    update = design["events"]["E01_UPDATE"]
    material_id = update["material_ids"][0]
    source = materials[material_id]
    disclosed = material_id in state["disclosed_materials"]
    sender = update["speaker_ids"][0]

    if plan.transfer and disclosed:
        share = plan.transfer
        message = turn
        if share.sender_id != "assessee":
            message = _append_character_turn(
                connection, row=row, speaker_id=share.sender_id, content=share.text, request_id=f"transfer:{request_id}",
            )
        transfer = {
            "scenario_event_id": "E02_TRANSFER", "sender_id": share.sender_id, "recipient_ids": list(share.recipient_ids),
            "text": share.text, "message_turn_id": str(message["turn_id"]), "material_id": material_id,
        }
        events.append(append_event(
            connection, as_db_id=int(row["id"]), event_type="information_transferred", event_key=f"transfer:{turn_id}",
            material_id=material_id, cause={"turn_id": turn_id, "message_turn_id": transfer["message_turn_id"],
                                          "decision_id": str(decisions["E02_TRANSFER"]["decision_id"])},
            payload=transfer,
        ))
        state.setdefault("addressed_transfers", []).append(transfer)

    for response_id, reply in plan.replies.items():
        event = _persist_character_reply(
            connection, row=row, saved=saved, state=state, material=materials[response_id],
            decision_row=decisions["E03_REPLY"], trigger_turn=turn, reply=reply, scenario_event_id="E03_REPLY",
        )
        if event:
            events.append(event)

    if plan.update and not disclosed and f"material:{material_id}" not in state["applied_effects"]:
        character = next(item for item in payload["characters"] if item["character_id"] == sender)
        if (source["speaker_id"] != sender or update["recipient_ids"] != ["assessee"]
                or update["repeat"] != "once" or source["event_condition"]["text"] != update["condition"]):
            raise ValueError("M5_ADDRESSED_DELIVERY_MISMATCH")
        acknowledgement = _persist_character_reply(
            connection, row=row, saved=saved, state=state, material=materials[f"CHARACTER.{sender}.E03_REPLY"],
            decision_row=decisions["E01_UPDATE"], trigger_turn=turn,
            reply=CharacterReply("COMPLETED", update["acknowledgement"], "scenario_contract"),
        )
        if acknowledgement:
            events.append(acknowledgement)
        content = source["participant_payload"]
        event = _apply_material(
            connection, row=row, saved=saved, state=state, material=source,
            decision_row=decisions["E01_UPDATE"], turn_id=turn_id, event_type="mandatory_update",
            delivery={
                "scenario_event_id": "E01_UPDATE", "speaker_id": sender, "speaker_name": character["name_and_role"],
                "recipient_ids": update["recipient_ids"],
                "content": {"material_id": material_id, "title": content["Название"], "text": content["Текст"]},
            },
        )
        if event:
            state["current_stage"] = "S3"
            events.append(event)

    if state != saved["state_json"]:
        _save_state(connection, saved, state)
    return {"turn": dict(turn), "events": events, "idempotent": False}


def _apply_battery_plan(connection, row, saved, state, turn, plan, decisions):
    design = m5_battery_scenario.scenario_contract(row["execution_payload_json"])
    turn_id = str(turn["turn_id"])
    state.setdefault("battery_fragments", {})[turn_id] = plan.fragments
    audiences = state.setdefault("battery_audiences", {})
    material_source = design.get("material_source", {})
    follow_up = material_source.get("opening_follow_up")
    opening_evidence = material_source.get("opening_reply_evidence")
    events = []
    def record_transfer(rule_id, transfer, *, document: dict | None = None):
        binding = next(rule for rule in design["events"] if rule["id"] == rule_id)
        link = plan.link_deliveries.get(rule_id)
        material_id = link["source"]["material_id"] if link else binding["requires_material_id"]
        payload = {"scenario_event_id": binding.get("record_as", rule_id), "sender_id": transfer.sender_id,
                   "recipient_ids": list(transfer.recipient_ids), "text": transfer.text,
                   **({"addressed_source": link["source"]} if link else {})}
        if document is not None:
            material_id = document["material_id"]
            payload.update(content=document, author_id=binding["author_id"])
        message = turn
        if transfer.sender_id != "assessee":
            message = _append_character_turn(connection, row=row, speaker_id=transfer.sender_id,
                                             content=transfer.text, request_id=f"forward:{turn['request_id']}:{rule_id}")
            audiences[str(message["turn_id"])] = list(transfer.recipient_ids)
        decision_key = rule_id if transfer.sender_id == "assessee" or document is not None else f"{rule_id}:accepted"
        event = append_event(
            connection, as_db_id=row["id"], event_type="information_transferred", event_key=f"transfer:{turn_id}:{rule_id}",
            material_id=material_id,
            cause={"turn_id": turn_id, "message_turn_id": str(message["turn_id"]),
                   "decision_id": str(decisions[decision_key]["decision_id"])},
            payload=payload,
        )
        events.append(event)
        if follow_up and link:
            pending = state.setdefault("battery_pending_materials", [])
            source = link["source"]
            for recipient in transfer.recipient_ids:
                if any(item["recipient_id"] == recipient and item["source"] == source
                       for item in state.get("battery_opened_materials", [])):
                    continue
                pending[:] = [item for item in pending if (item["recipient_id"], item["source"]) != (recipient, source)]
                pending.append({"source": source, "recipient_id": recipient,
                                "delivery_turn_id": turn_id, "delivery_event_id": str(event["event_id"])})
    for rule_id, transfer in plan.transfers:
        if transfer.sender_id == "assessee":
            record_transfer(rule_id, transfer)
    for reply in plan.replies:
        rule_id = reply.rule_ids[0]
        opened = reply.opened_material
        receipt_id = material_source.get("event_id")
        scenario_event_id = rule_id
        if ((opened and follow_up and not opening_evidence)
                or (opening_evidence and rule_id == f"{receipt_id}:follow_up:{reply.speaker}")):
            scenario_event_id = receipt_id
        pending = state.get("battery_pending_materials", [])
        delivery = next((item for item in pending if opened and item["recipient_id"] == opened["recipient_id"]
                         and item["source"] == opened["source"] and item["delivery_turn_id"] == opened["delivery_turn_id"]),
                        None)
        event = _persist_character_reply(
            connection, row=row, saved=saved, state=state,
            material={"material_id": f"CHARACTER.{reply.speaker}", "speaker_id": reply.speaker},
            decision_row=decisions[rule_id], trigger_turn=turn, reply=reply.response,
            scenario_event_id=scenario_event_id, scenario_event_ids=reply.occurred_rule_ids, recipient_ids=reply.recipients,
            opened_source=({"source": opened["source"], "delivery_event_id": delivery["delivery_event_id"],
                            "recipient_id": opened["recipient_id"]} if delivery else None),
        )
        if event:
            audiences[event["cause_json"]["character_turn_id"]] = list(reply.recipients)
            events.append(event)
            if design.get("student") and reply.occurred_rule_ids:
                state.setdefault("student_rule_occurrences", []).append({
                    "speaker_id": reply.speaker, "rule_ids": list(reply.occurred_rule_ids),
                    "turn_id": turn_id,
                })
            if reply.opportunity_ids:
                state.setdefault("student_opportunities", []).extend({
                    "indicator_id": indicator, "event_id": str(event["event_id"]),
                    "decision_id": str(decisions[f"STUDENT_OPPORTUNITY:{indicator}:{reply.speaker}"]["decision_id"]),
                } for indicator in reply.opportunity_ids)
            if opened:
                knowledge = state.setdefault("battery_opened_materials", [])
                if not any(item["recipient_id"] == opened["recipient_id"] and item["source"] == opened["source"]
                           for item in knowledge):
                    knowledge.append({**opened, **({"delivery_event_id": delivery["delivery_event_id"]} if delivery else {}),
                                      "confirmation_turn_id": event["cause_json"]["character_turn_id"]})
                    if delivery:
                        pending.remove(delivery)
    for rule_id, transfer in plan.transfers:
        if transfer.sender_id != "assessee":
            record_transfer(rule_id, transfer)
    for rule in plan.deliveries:
        material_id = rule["delivery_id"]
        content = design["concrete_materials"][material_id]
        speaker_id = rule["speaker_ids"][0]
        recipients = rule.get("recipient_ids", ["assessee"])
        document = m5_battery_scenario.delivery_content(material_id, content)
        addressed_delivery = rule.get("addressed_delivery")
        previous = m5_battery_scenario.material_recipients(state, material_id) if addressed_delivery else set()
        if addressed_delivery and set(recipients) <= previous:
            continue
        if previous:
            record_transfer(rule["id"], m5_addressed_scenario.Transfer(speaker_id, tuple(recipients), document["text"]),
                            document=document)
        else:
            event = _apply_material(
                connection, row=row, saved=saved, state=state,
                material={"material_id": material_id, "participant_payload": content,
                          "disclosure_condition": {"type": "mandatory"}},
                decision_row=decisions[rule["id"]], turn_id=turn_id, event_type="mandatory_update",
                delivery={"scenario_event_id": rule["id"], "speaker_id": speaker_id, "author_id": rule["author_id"],
                          "recipient_ids": recipients, "content": document},
            )
            if not event:
                continue
            events.append(event)
        if addressed_delivery:
            state.setdefault("student_material_audiences", {})[material_id] = sorted(previous.union(recipients))
    return events


def transition(connection, *, assessment_situation_id: str, action: str, reason: str, request_id: str,
               participant_command: bool = False, scenario_event_id: str | None = None) -> dict:
    row = _as_row(connection, assessment_situation_id, lock=True)
    event_types = {"pause": "interaction_paused", "resume": "interaction_resumed", "scenario_end": "scenario_completed",
                   "terminate": "interaction_terminated", "close": "assessment_situation_closed"}
    existing = connection.execute(
        "SELECT * FROM m5_scenario_events WHERE assessment_situation_db_id=%s AND event_key=%s",
        (row["id"], f"transition:{request_id}"),
    ).fetchone()
    if existing:
        if participant_command and (existing['event_type'] != event_types.get(action)
                or existing['cause_json'].get('reason') != reason):
            raise ValueError('IDEMPOTENCY_CONFLICT')
        return {"status": existing["payload_json"]["status"], "event": dict(existing), "idempotent": True}
    if participant_command and action == 'pause':
        raise ValueError('M7_PARTICIPANT_MANUAL_CONTROL_NOT_ALLOWED')
    if participant_command and action == 'resume':
        from Api.m7_completion import assert_participant_resume
        cycle = connection.execute('SELECT * FROM m5_cycles WHERE id=%s', (row['cycle_db_id'],)).fetchone()
        session = connection.execute('SELECT * FROM m5_cycle_sessions WHERE id=%s FOR UPDATE',
                                     (row['session_db_id'],)).fetchone()
        assert_participant_resume(connection,cycle=cycle,session=session,situation=row,resume_session=False)
    transitions = {
        ("active", "pause"): "paused", ("paused", "resume"): "active",
        ("active", "scenario_end"): "scenario_ended", ("active", "terminate"): "terminated",
        ("scenario_ended", "close"): "closed", ("paused", "terminate"): "terminated",
        ("terminated", "close"): "closed",
    }
    target = transitions.get((row["status"], action))
    if not target:
        raise ValueError("M5_INVALID_STATE_TRANSITION")
    if action == "scenario_end":
        disclosed = set((_state(connection, row, lock=True)["state_json"] or {}).get("disclosed_materials", []))
        for material in row["execution_payload_json"].get("materials", []):
            if material["disclosure_condition"].get("type") in {"semantic_request", "method_owner_unresolved"} and material["material_id"] not in disclosed:
                append_event(connection, as_db_id=int(row["id"]), event_type="conditional_branch_not_opened",
                             event_key=f"branch-not-opened:{material['material_id']}",
                             cause={"transition_request_id": request_id, "reason": "condition_not_confirmed"},
                             material_id=material["material_id"], payload={"condition_available": True})
    timestamps = ", scenario_ended_at=NOW()" if target in {"scenario_ended", "terminated"} else ", closed_at=NOW()" if target == "closed" else ""
    connection.execute(f"UPDATE m5_assessment_situations SET status=%s{timestamps} WHERE id=%s", (target, row["id"]))
    event = append_event(connection, as_db_id=int(row["id"]), event_type=event_types[action], event_key=f"transition:{request_id}",
                         cause={"reason": reason, "from": row["status"], "to": target},
                         payload={"status": target, **({"scenario_event_id": scenario_event_id} if scenario_event_id else {})})
    saved = _state(connection, row, lock=True)
    state = deepcopy(saved["state_json"])
    state["status"] = target
    if target == "scenario_ended":
        state["current_stage"] = "scenario_end"
    _save_state(connection, saved, state)
    return {"status": target, "event": event, "idempotent": False}


def trace(connection, assessment_situation_id: str) -> dict:
    row = _as_row(connection, assessment_situation_id)
    turns = [dict(x) for x in connection.execute("SELECT * FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s ORDER BY sequence_no", (row["id"],)).fetchall()]
    character_names = {x['character_id']: x['name_and_role'] for x in row['execution_payload_json'].get('characters', [])}
    if m5_battery_scenario.scenario_contract(row["execution_payload_json"]):
        from Api.m5_battery_contract import FACILITATOR

        character_names[FACILITATOR] = "Ведущий"
    for turn in turns:
        if turn['speaker_type'] == 'character':
            turn['speaker_name'] = character_names.get(turn['speaker_id'])
    events = [dict(x) for x in connection.execute("SELECT * FROM m5_scenario_events WHERE assessment_situation_db_id=%s ORDER BY sequence_no", (row["id"],)).fetchall()]
    state = connection.execute("SELECT * FROM m5_scenario_states WHERE assessment_situation_db_id=%s", (row["id"],)).fetchone()
    decisions = [dict(x) for x in connection.execute(
        "SELECT * FROM m5_rule_decisions WHERE assessment_situation_db_id=%s ORDER BY id", (row["id"],)).fetchall()]
    ai_attempts = [dict(x) for x in connection.execute(
        "SELECT * FROM m5_ai_attempts WHERE assessment_situation_db_id=%s ORDER BY id", (row["id"],)).fetchall()]
    c54_receipts = [dict(x) for x in connection.execute(
        "SELECT * FROM m5_c54_receipts WHERE assessment_situation_db_id=%s ORDER BY id", (row["id"],)).fetchall()]
    return {"assessment_situation_id": assessment_situation_id, "status": row["status"], "turns": turns,
            "events": events, "state": dict(state) if state else None, "decisions": decisions,
            "ai_attempts": ai_attempts, "c54_receipts": c54_receipts}


def build_c45(connection, assessment_situation_id: str, *, mode: str = "final") -> dict:
    row = _as_row(connection, assessment_situation_id, lock=True)
    if mode == "interim" and row["status"] != "scenario_ended":
        raise ValueError("C45_INTERIM_REQUIRES_SCENARIO_END_AND_OPEN_AS")
    if mode == "final" and row["status"] != "closed":
        raise ValueError("C45_FINAL_REQUIRES_CLOSED_AS")
    saved = trace(connection, assessment_situation_id)
    sequences = [int(x["sequence_no"]) for x in saved["turns"] + saved["events"]]
    boundary = max(sequences, default=0)
    existing = connection.execute("""
        SELECT * FROM m5_c45_handoffs
        WHERE assessment_situation_db_id=%s AND mode=%s AND boundary_sequence=%s
    """, (row["id"], mode, boundary)).fetchone()
    if existing:
        return dict(existing)
    snapshot = row["snapshot_json"]
    profile_row = connection.execute(
        "SELECT content_json, checksum FROM assessment_personalized_profiles WHERE id=%s",
        (row["personalized_profile_id"],),
    ).fetchone()
    if not profile_row or profile_row["checksum"] != snapshot["profile_ref"]["checksum"]:
        raise SnapshotIntegrityError(SNAPSHOT_DEPENDENCY_UNAVAILABLE, "Frozen PersonalizedProfile is unavailable.")
    execution = row["execution_payload_json"]
    battery = m5_battery_scenario.scenario_contract(execution)
    material_ids = {material["material_id"] for material in execution["materials"]}
    # A battery reply label stays in the dialogue event. Keep older replies
    # with a material binding, and pass unresolved actual references to PM-05.
    presented_materials = [
        {"material_id": x["material_id"], "event_id": str(x["event_id"]),
         "sequence_no": x["sequence_no"], "available_at": x["created_at"].isoformat(),
         "event_type": x["event_type"]}
        for x in saved["events"]
        if x["material_id"] and x["event_type"] in {"material_disclosed", "mandatory_update", "character_response"}
        and not (x["event_type"] == "character_response" and x["material_id"] not in material_ids
                 and m5_battery_scenario.is_character_response_label(
                     battery, x["material_id"], x["payload_json"].get("speaker_id")))
    ]
    envelope = {
        "schema_version": 1, "contract": "C-45", "mode": mode,
        "assessment_situation_ref": {"id": assessment_situation_id, "checksum": row["snapshot_checksum"]},
        "case_ref": snapshot["case_ref"], "profile_ref": snapshot["profile_ref"],
        "profile_snapshot": profile_row["content_json"], "base_role": snapshot["base_role"],
        "cycle_ref": snapshot.get("cycle_ref"), "session_ref": snapshot.get("session_ref"),
        "methodology_refs": snapshot["methodology_refs"], "indicator_targets": snapshot["indicator_targets"],
        "dialogue": {
            "turns": [{"turn_id": str(x["turn_id"]), "sequence_no": x["sequence_no"],
                       "speaker_type": x["speaker_type"], "speaker_id": x["speaker_id"],
                       "content": x["content_text"], "created_at": x["created_at"].isoformat()} for x in saved["turns"]],
            "events": [{"event_id": str(x["event_id"]), "sequence_no": x["sequence_no"],
                         "event_type": x["event_type"], "material_id": x["material_id"],
                         "cause": x["cause_json"], "payload": x["payload_json"],
                         "created_at": x["created_at"].isoformat()} for x in saved["events"]],
        },
        "presented_materials": presented_materials,
        "rule_decisions": [{"decision_id": str(x["decision_id"]), "rule_id": x["rule_id"],
                            "outcome": x["outcome"], "decision": x["decision_json"]} for x in saved["decisions"]],
        "runtime_state": saved["state"]["state_json"] if saved["state"] else None,
        "boundary_sequence": boundary, "boundary": {"inclusive_sequence": boundary,
            "turn_ids": [str(x["turn_id"]) for x in saved["turns"]],
            "event_ids": [str(x["event_id"]) for x in saved["events"]]},
        "assessment_situation_status": row["status"],
        "execution_payload_ref": snapshot["execution_payload_ref"],
        "sender_version": "m5-runtime/2",
        "receiver_mode": "technical_adapter", "evaluation_created": False,
        "evaluation_request": {
            "status": "not_created",
            "evaluator_ref": None,
            "rules_ref": None,
            "reason": "PM-05 evaluator is outside the implemented M5 runtime",
        },
    }
    design = m5_addressed_scenario.scenario_contract(execution)
    if design:
        happened = {event["payload_json"].get("scenario_event_id") for event in saved["events"]}
        envelope["conditional_opportunities"] = [
            {"indicator_id": indicator_id, **refs,
             "status": "DELIVERED" if refs["event_refs"][0] in happened else "NOT_ARISEN",
             "occurred_event_refs": [event_id for event_id in refs["event_refs"] if event_id in happened]}
            for indicator_id, refs in design["required_observability"].items()
        ]
    elif battery:
        happened = {event_id for event in saved["events"] for event_id in (
            event["payload_json"].get("scenario_event_ids", [event["payload_json"].get("scenario_event_id")])
        ) if event_id}
        disclosed = {event["material_id"] for event in saved["events"]
                     if event["event_type"] in {"opening_message", "material_disclosed", "mandatory_update"}}
        conditional = battery.get("conditional_observability", {})
        state = saved["state"]["state_json"] if saved["state"] else {}
        observed = {item["indicator_id"] for item in state.get("student_opportunities", [])}

        def opportunity_delivered(target):
            if target["indicator_id"] in conditional:
                return target["indicator_id"] in observed
            return happened.intersection(target["event_refs"]) or (
                not target["event_refs"] and target["material_refs"] and set(target["material_refs"]) <= disclosed
            )

        envelope["conditional_opportunities"] = [
            {"indicator_id": target["indicator_id"], "event_refs": target["event_refs"],
             "occurred_event_refs": [key for key in target["event_refs"] if key in happened],
             "occurred_material_refs": [key for key in target["material_refs"] if key in disclosed],
             "status": "DELIVERED" if opportunity_delivered(target) else "NOT_ARISEN"}
            for target in execution["indicator_targets"]
        ]
    digest = checksum(envelope)
    return dict(connection.execute("""
        INSERT INTO m5_c45_handoffs
            (assessment_situation_db_id,handoff_id,mode,boundary_sequence,envelope_json,envelope_checksum,receiver_status,receiver_ref)
        VALUES (%s,%s,%s,%s,%s::jsonb,%s,'accepted','technical-pm05-adapter/1') RETURNING *
    """, (row["id"], uuid4(), mode, boundary, json.dumps(envelope, ensure_ascii=False), digest)).fetchone())


def _validate_technical_c54(*, row: dict, handoff: dict, payload: dict, indicator_id: str) -> list[str]:
    envelope = handoff["envelope_json"]
    errors = []
    expected = {
        "contract": "C-54", "assessment_situation_id": str(row["assessment_situation_id"]),
        "handoff_id": str(handoff["handoff_id"]), "mode": handoff["mode"],
        "indicator_id": indicator_id, "boundary_sequence": handoff["boundary_sequence"],
        "status": "technical_received",
    }
    for key, value in expected.items():
        if payload.get(key) != value:
            errors.append(f"{key}:mismatch")
    target = next((x for x in envelope["indicator_targets"] if x["indicator_id"] == indicator_id), None)
    if not target:
        errors.append("indicator_id:unknown")
    elif payload.get("m2_version") != target["m2_version"]:
        errors.append("m2_version:mismatch")
    if handoff["mode"] == "final" and row["status"] != "closed":
        errors.append("assessment_situation:not_final")
    return errors


def execute_technical_c45(connection, *, assessment_situation_id: str, indicator_id: str,
                          mode: str = "final", gateway=None) -> dict:
    """QA-only transport proof. It never creates Evidence, IA or an assessment result."""
    row = _as_row(connection, assessment_situation_id, lock=True)
    if row["usage_scope"] != "qa":
        raise ValueError("M5_TECHNICAL_C45_QA_ONLY")
    handoff = build_c45(connection, assessment_situation_id, mode=mode)
    existing = connection.execute(
        "SELECT * FROM m5_c54_receipts WHERE handoff_id=%s AND indicator_id=%s",
        (handoff["handoff_id"], indicator_id),
    ).fetchone()
    if existing:
        return dict(existing)
    target = next((x for x in handoff["envelope_json"]["indicator_targets"] if x["indicator_id"] == indicator_id), None)
    if not target:
        raise ValueError("C54_INDICATOR_OUTSIDE_C45")
    operation = (row["execution_payload_json"].get("ai_operations") or {}).get("technical_c45")
    if not operation:
        raise ValueError("M5_TECHNICAL_C45_CONFIG_MISSING")
    input_value = {"handoff_id": str(handoff["handoff_id"]), "indicator_id": indicator_id,
                   "m2_version": target["m2_version"], "c45": handoff["envelope_json"]}
    action_key = f"technical-c45:{handoff['handoff_id']}:{indicator_id}"
    try:
        payload, ai_trace = execute_frozen_ai_json(
            operation=operation, prompt_bundle="m5_technical_c45", input_value=input_value, gateway=gateway,
            routing_key=action_key,
        )
        errors = _validate_technical_c54(row=row, handoff=handoff, payload=payload, indicator_id=indicator_id)
        if ai_trace.get("identity_status") == "sent_mismatch":
            errors.append("sent_config:mismatch")
        result = CharacterReply("COMPLETED" if not errors else "ERROR", None, "deepseek",
                                operation["model"], prompt_ref=operation["prompt_ref"], ai_trace=ai_trace)
        _record_ai_attempt(connection, row=row, action_key=action_key, action_type="technical_c45",
                           boundary_sequence=int(handoff["boundary_sequence"]), input_value=input_value, result=result)
        status = "accepted" if not errors else "rejected"
    except Exception as exc:
        payload = {"technical_error": type(exc).__name__}
        errors = [str(exc)]
        ai_trace = getattr(exc, "ai_trace", None) or {
            "intended": {key: operation.get(key) for key in
                         ("provider", "endpoint", "model", "parameters", "prompt_ref", "response_format")},
            "sent": {}, "provider": {}, "response": {}, "identity_status": "technical_failure",
        }
        result = CharacterReply("ERROR", None, "deepseek", operation["model"],
                                prompt_ref=operation["prompt_ref"], ai_trace=ai_trace)
        _record_ai_attempt(connection, row=row, action_key=action_key, action_type="technical_c45",
                           boundary_sequence=int(handoff["boundary_sequence"]), input_value=input_value, result=result)
        status = "technical_failure"
    receipt = connection.execute("""
        INSERT INTO m5_c54_receipts
            (assessment_situation_db_id,handoff_id,receipt_id,mode,indicator_id,m2_version,
             boundary_sequence,status,payload_json,validation_json,controlled_test)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,TRUE) RETURNING *
    """, (row["id"], handoff["handoff_id"], uuid4(), handoff["mode"], indicator_id,
          target["m2_version"], handoff["boundary_sequence"], status,
          json.dumps(payload, ensure_ascii=False), json.dumps({"errors": errors, "methodological_result": False}, ensure_ascii=False))).fetchone()
    if status == "accepted":
        connection.execute("""
            UPDATE m5_ai_attempts SET accepted_result_ref=%s
            WHERE assessment_situation_db_id=%s AND action_key=%s AND outcome='accepted'
        """, (f"m5_c54_receipts:{receipt['receipt_id']}", row["id"], action_key))
    return dict(receipt)
