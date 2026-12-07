"""C45, Evidence, IA and C56 on the owned student route with scripted transport."""
from copy import deepcopy
import json
import os
import sys

import pytest

from Api import m10_orchestration as orchestration, m5_scenario_runtime as runtime
from Api import m6_assessment_repository as assessments, m6_repository as evidence
from Api import m6_cycle_aggregation_repository as calculations, m8_results
from Api.database import get_connection
from Api.m10_input_resolver import resolve
from Api.m6_evidence_service_v2 import validate_current_analysis
from tests.integration.test_m10_product_path_db import (
    AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway, run_assessment, run_evidence,
)
from tests.integration.test_m5_student_assignment_owned_stand import _internal, run_student_owned_stand
from tests.integration.test_p4k10_student_db import (
    FIGURE_WITH_BASIS, check_stud01, check_stud03, check_stud04, check_stud05, compare_and_export,
    check_reply, events_of, send, speakers,
)

pytestmark = pytest.mark.integration
MODE_ENV = "P4K11_STUDENT_MODE"
TRANSFER = "K2.I08"
REWORK = "K3.I11"
FIRST_TRIAL = "Лично Нике. Отправь свою просьбу Косте в личку по образцу: тема и удобное время. Попробуй сейчас."
FIRST_REACTION = "Могу указать тему и время, но не знаю, как отметить, можно ли делиться деталями."
SHARE_EXCERPT = "тема, удобное время и отдельный вопрос о согласии делиться"
REVISION = (f"Лично Нике. Исправляю образец: {SHARE_EXCERPT}. "
            "По умолчанию детали остаются личными. Попробуй отправить просьбу по новой форме.")
SECOND_REACTION = "В новой форме отметила, что детали личные, и отправила Косте только тему и время."
OBSERVATION = "Лично Нике. Во второй пробе помогло поле согласия: Костя получил тему и время, детали остались личными."
MATERIAL_SHARE = f"Костя, пересылаю только общую форму: «{SHARE_EXCERPT}»."


@pytest.mark.parametrize("variant", ["full", "early"])
def test_student_c45_evidence_ia_contribution(test_database_url, tmp_path, monkeypatch, variant):
    monkeypatch.setenv(MODE_ENV, variant)
    run_student_owned_stand(test_database_url, tmp_path, monkeypatch, __file__, MODE_ENV)


def _full_stud04(participant, situation_id):
    initial, _ = send(participant, situation_id, FIRST_TRIAL, recipients=("NIKA",), rules={
        "R03": speakers("NIKA"), "R04": speakers("NIKA"),
        "STUDENT_OPPORTUNITY:K3.I10:NIKA": ("MATCH", None),
        "STUDENT_OPPORTUNITY:K3.I11:NIKA": ("MATCH", None),
    }, replies={"NIKA": FIRST_REACTION})
    first_reply = check_reply(initial, "NIKA", FIRST_REACTION, ("R03", "R04"))

    _, adapter = send(participant, situation_id, "Костя, сможешь сегодня проверить ссылку?",
                      recipients=("KOSTYA",), rules={"R08": speakers("KOSTYA")},
                      replies={"KOSTYA": "Ссылку могу проверить сегодня."})
    history = adapter.character_input["KOSTYA"][3]["dialogue_history"]
    assert not {turn["content_text"] for turn in history} & {FIRST_TRIAL, FIRST_REACTION}

    revision, _ = send(participant, situation_id, REVISION, recipients=("NIKA",),
                       rules={"R06": speakers("NIKA")}, replies={"NIKA": SECOND_REACTION})
    second_reply = check_reply(revision, "NIKA", SECOND_REACTION, ("R06",))
    confirmation, _ = send(participant, situation_id, OBSERVATION, recipients=("NIKA",))
    _, adapter = send(participant, situation_id, "Костя, ссылка открывается?",
                      recipients=("KOSTYA",), rules={"R08": speakers("KOSTYA")},
                      replies={"KOSTYA": "Да, ссылка открывается."})
    assert not any(SHARE_EXCERPT in turn["content_text"]
                   for turn in adapter.character_input["KOSTYA"][3]["dialogue_history"])
    shared, adapter = send(participant, situation_id, MATERIAL_SHARE, recipients=("KOSTYA",),
                           rules={"R08": speakers("KOSTYA")},
                           replies={"KOSTYA": "Теперь вижу три поля общей формы."})
    current, _, _, context = adapter.character_input["KOSTYA"]
    assert SHARE_EXCERPT in current
    assert not {turn["content_text"] for turn in context["dialogue_history"]} & {
        FIRST_TRIAL, FIRST_REACTION, REVISION, SECOND_REACTION, OBSERVATION,
    }

    final, _ = send(participant, situation_id,
                    "Костя, итог: общий образец согласован для пробной отправки. Личные детали остаются закрытыми.",
                    recipients=("KOSTYA",), control="FINAL")
    assert (initial["turn"]["sequence_no"] < first_reply["sequence_no"] < revision["turn"]["sequence_no"]
            < second_reply["sequence_no"] < confirmation["turn"]["sequence_no"] < shared["turn"]["sequence_no"]
            < final["turn"]["sequence_no"])
    return final, {}


def _brief_final(participant, situation_id):
    result, _ = send(participant, situation_id, "Передаю окончательный вывод и указываю пределы проверки.", control="FINAL")
    return result, {}


def _ref(kind, identifier, meaning):
    return {"kind": kind, "id": identifier, "meaning": meaning}


class FinalEvidence(EvidenceGateway):
    def __init__(self, variant, cases):
        self.variant = variant
        self.cases = cases
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        material = json.loads(messages[1]["content"])
        output = json.loads(super().chat(messages, **kwargs))
        turns = {turn["content"]: turn for turn in material["turns"] if turn["speaker_type"] == "assessee"}
        events = material["events"]
        case = self.cases[material["as_id"]]
        if case == "CASE.STUD.03" and self.variant == "full":
            indicator = TRANSFER
            applied, = [event for event in events if event["event_type"] == "information_transferred"
                        and event["payload"]["scenario_event_id"] == "R05"]
            issue, = [item for item in material["materials"] if item["material_id"] == "M06"]
            participant_turn = turns[FIGURE_WITH_BASIS]
            assert applied["payload"]["sender_id"] == "assessee"
            assert applied["payload"]["recipient_ids"] == ["DASHA"]
            assert applied["cause"]["message_turn_id"] == participant_turn["turn_id"]
            assert issue["available_sequence"] < participant_turn["sequence_no"] < applied["sequence_no"]
            fragments = [(participant_turn, FIGURE_WITH_BASIS)]
            context = [_ref("material", "M06", "Личная версия была предъявлена участнику до пересылки."),
                       _ref("event", applied["event_id"], "Участник передал эту цитату Даше.")]
            observation = "Передал Даше исправленную цифру вместе с основанием пересчёта."
        elif case == "CASE.STUD.04" and self.variant == "full":
            indicator = REWORK
            first, = [event for event in events if event["event_type"] == "character_response"
                      and "R04" in event["payload"]["scenario_event_ids"]]
            repeat, = [event for event in events if event["event_type"] == "character_response"
                       and "R06" in event["payload"]["scenario_event_ids"]]
            fragments = [(turns[text], text) for text in (FIRST_TRIAL, REVISION, OBSERVATION)]
            context = [_ref("event", first["event_id"], "Первая проба выявила неясность разрешения на передачу."),
                       _ref("event", repeat["event_id"], "В повторной пробе Ника применила изменённую форму.")]
            observation = "Участник уточнил разрешение на передачу и попросил повторить пробу."
        else:
            return json.dumps(output, ensure_ascii=False)
        criterion = next(item for item in material["criteria"] if item["id"] == indicator)
        for number, (turn, quote) in enumerate(fragments, 1):
            fragment = {"id": f"f{number}", "turn_id": turn["turn_id"], "quote": quote}
            if material["schema_version"] == 1:
                fragment.update(start=0, end=len(quote))
            output["fragments"].append(fragment)
            output["signals"].append({"id": f"bs{number}", "fragment_id": fragment["id"],
                                      "observation": quote, "form_description": "Реплика участника",
                                      "context_refs": []})
        item = {
            "id": "p4k11-evidence", "indicator_id": indicator, "m2_version": criterion["m2_version"],
            "type": "Composite" if len(fragments) > 1 else "Simple",
            "interpretation": observation, "bs_ids": [signal["id"] for signal in output["signals"]],
            "fragment_ids": [part["id"] for part in output["fragments"]],
            "ordered_turn_ids": [turn["turn_id"] for turn, _ in fragments],
            "context_refs": context, "limitations": ["Управляемая синтетическая проверка связности."],
        }
        if item["type"] == "Composite":
            item["composite_basis"] = "Первоначальный образец, изменение по отклику и объяснение повторной пробы."
        if material["schema_version"] < 3:
            item["attribution"] = {field: criterion[key] for field, key in (
                ("function", "function"), ("product", "product"),
                ("evidence_pattern", "evidence_pattern"), ("boundaries", "boundary"),
            )}
        output["evidence"] = [item]
        bundle = next(row for row in output["bundles"] if row["indicator_id"] == indicator)
        bundle["evidence_ids"] = [item["id"]]
        return json.dumps(output, ensure_ascii=False)


class FinalAssessment(AssessmentGateway):
    def __init__(self, opportunities):
        self.opportunities = opportunities
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        body = json.loads(messages[1]["content"])
        material = body["material"]
        output = json.loads(super().chat(messages, **kwargs))
        observed = {item["indicator_id"]: item for item in body["evidence_analysis"]["evidence"]}
        available = self.opportunities[material["handoff_ref"]["id"]]
        for target in output["targets"]:
            indicator = target["indicator_id"]
            if item := observed.get(indicator):
                assert indicator in available
                criterion = next(row for row in material["criteria"] if row["id"] == indicator)
                target.update(outcome="L1", descriptor_basis=criterion["levels"]["L1"],
                              rationale=item["interpretation"],
                              refs=[_ref("evidence", item["id"], "Сохранённое действие участника.")])
            else:
                delivered = indicator in available
                reason = "В этой проверке не выделено действие для оценки." if delivered else "Условие возможности не возникло."
                target.update(status="ASSESSED" if delivered else "NO_ASSESSMENT",
                              outcome="INSUFFICIENT_EVIDENCE" if delivered else None,
                              descriptor_basis=None, opportunity="PRESENT" if delivered else "ABSENT",
                              opportunity_basis=reason, rationale=reason, refs=[], uncertainty={
                                  "missing_or_conflicting_feature": reason,
                                  "impact": "Уровень не установлен.",
                                  "clarification_needed": "В закрытой ситуации нового хода нет.",
                                  "resolution_information": [], "requires_new_independent_action": True,
                              })
        return json.dumps(output, ensure_ascii=False)


def _assert_finished(connection, table, request):
    # Table names are fixed test-only constants.
    saved = connection.execute(f"SELECT status, error_code, trace_json FROM {table} WHERE request_id=%s",
                               (request,)).fetchall()
    diagnostics = [{key: row[key] for key in ("status", "error_code")}
                   | {"validation": row["trace_json"].get("validation_attempts", [])} for row in saved]
    assert len(saved) == 1 and saved[0]["status"] == "succeeded", diagnostics


def _drain(cycle_id, evidence_gateway, assessment_gateway, admission):
    for _ in range(35):
        changed = orchestration.advance_once(connection_factory=get_connection, gateway=admission)
        with get_connection() as db:
            pipeline = db.execute("""SELECT p.stage, p.error_code FROM m10_pipeline_runs p
                JOIN m5_cycles c ON p.cycle_db_id=c.id WHERE c.cycle_id=%s""", (cycle_id,)).fetchone()
            evidence_jobs = db.execute("SELECT id FROM m6_processing_requests WHERE status='queued'").fetchall()
            assessment_jobs = db.execute("SELECT id FROM m6_assessment_requests WHERE status='queued'").fetchall()
        for job in evidence_jobs:
            run_evidence(job["id"], connection_factory=get_connection, gateway=evidence_gateway)
            with get_connection() as db:
                _assert_finished(db, "m6_processing_attempts", job["id"])
        for job in assessment_jobs:
            run_assessment(job["id"], connection_factory=get_connection, gateway=assessment_gateway)
            with get_connection() as db:
                _assert_finished(db, "m6_assessment_attempts", job["id"])
        if pipeline and pipeline["stage"] == "report_ready":
            return
        if not (changed or evidence_jobs or assessment_jobs):
            break
    pytest.fail(f"Student cycle did not reach report_ready: {pipeline}")


def _read_chain(db, handoff_id, cycle_id, calculation):
    request, = db.execute("SELECT id FROM m6_processing_requests WHERE handoff_id=%s", (handoff_id,)).fetchall()
    extracted = evidence.read_request(db, request["id"])
    analysis = evidence.read_analysis(db, extracted["analysis_revision_id"])
    job, = db.execute("SELECT id FROM m6_assessment_requests WHERE evidence_revision_id=%s",
                      (analysis["id"],)).fetchall()
    reviewed = assessments.read_request(db, job["id"])
    assessment = assessments.read_result(db, reviewed["assessment_revision_id"])
    _, material = resolve(db, handoff_id)
    assert extracted["status"] == reviewed["status"] == "succeeded"
    assert assessment["c54"]["payload"]["handoff_id"] == handoff_id
    assert assessment["c54"]["payload"]["evidence_revision_id"] == str(analysis["id"])
    assert analysis["material"] == material
    assert analysis["material"]["cycle_id"] == cycle_id
    assert calculation["c56"]["cycle_id"] == cycle_id
    return request["id"], job["id"], analysis, assessment


def _run_route(participant, *, cycle_id, situation_id, user_id):
    variant = os.environ[MODE_ENV]
    checks = (check_stud01, _brief_final, check_stud03,
              _full_stud04 if variant == "full" else check_stud04, check_stud05)
    case_ids = {}
    for case_number, check in enumerate(checks, 1):
        case_ids[situation_id] = f"CASE.STUD.{case_number:02}"
        situation_id = compare_and_export(participant, cycle_id, situation_id, check, case_number, user_id)
    with get_connection() as db:
        final_handoffs = db.execute("""SELECT h.handoff_id, h.boundary_sequence, h.envelope_json, h.envelope_checksum
            FROM m5_c45_handoffs h JOIN m5_assessment_situations s ON s.id=h.assessment_situation_db_id
            JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.cycle_id=%s AND h.mode='final'""", (cycle_id,)).fetchall()
    assert len(final_handoffs) == len(case_ids)
    opportunities = {str(row["handoff_id"]): {target["indicator_id"]
                     for target in row["envelope_json"]["conditional_opportunities"] if target["status"] == "DELIVERED"}
                     for row in final_handoffs}
    evidence_gateway, assessment_gateway = FinalEvidence(variant, case_ids), FinalAssessment(opportunities)
    admission = RecordedAdmissionGateway()
    _drain(cycle_id, evidence_gateway, assessment_gateway, admission)
    with get_connection() as db:
        calculation = calculations.read_latest_for_cycle(db, cycle_id)
        results = m8_results.read_latest_results(db, cycle_id)
        assert results["results"]["c56_ref"]["calculation_id"] == str(calculation["id"])
    contributions = {item["indicator_id"]: item for item in calculation["c56"]["indicator_contributions"]}
    checked = {TRANSFER, REWORK} if variant == "full" else set()
    assert set(contributions) == checked
    for handoff in final_handoffs:
        _verify_saved_and_replayed(handoff, cycle_id, user_id, calculation, contributions,
                                   evidence_gateway, assessment_gateway, variant)


def _verify_saved_and_replayed(handoff, cycle_id, user_id, calculation, contributions,
                               evidence_gateway, assessment_gateway, variant):
    handoff_id = str(handoff["handoff_id"])
    envelope = handoff["envelope_json"]
    as_id = envelope["assessment_situation_ref"]["id"]
    case = envelope["case_ref"]["id"]
    with get_connection() as db:
        row = runtime._as_row(db, as_id)
        assert row["snapshot_checksum"] == envelope["assessment_situation_ref"]["checksum"]
        trace = runtime.trace(db, as_id)
        assert [(str(row["turn_id"]), row["sequence_no"], row["speaker_id"], row["content_text"])
                for row in trace["turns"]] == [
            (turn["turn_id"], turn["sequence_no"], turn["speaker_id"], turn["content"])
            for turn in envelope["dialogue"]["turns"]
        ]
        assert [(str(row["event_id"]), row["sequence_no"], row["cause_json"], row["payload_json"])
                for row in trace["events"]] == [
            (event["event_id"], event["sequence_no"], event["cause"], event["payload"])
            for event in envelope["dialogue"]["events"]
        ]
        saved = _read_chain(db, handoff_id, cycle_id, calculation)
        replay = orchestration.enqueue_handoff(db, handoff_id=handoff_id, created_by=user_id)
        assert replay["id"] == saved[0]
        assert db.execute("SELECT COUNT(*) AS n FROM m6_analysis_revisions WHERE request_id=%s",
                          (saved[0],)).fetchone()["n"] == 1
        assert db.execute("SELECT COUNT(*) AS n FROM m6_assessment_revisions WHERE request_id=%s",
                          (saved[1],)).fetchone()["n"] == 1
        interim, = db.execute("""SELECT handoff_id, boundary_sequence, envelope_checksum FROM m5_c45_handoffs
            WHERE assessment_situation_db_id=%s AND mode='interim'""", (row["id"],)).fetchall()
        assert handoff["boundary_sequence"] == interim["boundary_sequence"] + 1
    calls = (evidence_gateway.calls, assessment_gateway.calls)
    run_evidence(saved[0], connection_factory=get_connection, gateway=evidence_gateway)
    run_assessment(saved[1], connection_factory=get_connection, gateway=assessment_gateway)
    assert calls == (evidence_gateway.calls, assessment_gateway.calls)
    with get_connection() as db:
        reread = _read_chain(db, handoff_id, cycle_id, calculation)
        assert reread == saved
        assert calculations.read_latest_for_cycle(db, cycle_id) == calculation
    _, _, analysis, assessment = reread
    actual = analysis["analysis"]
    by_turn = {turn["turn_id"]: turn for turn in envelope["dialogue"]["turns"]}
    for fragment in actual["fragments"]:
        turn = by_turn[fragment["turn_id"]]
        assert turn["speaker_type"] == "assessee"
        assert fragment["quote"] == turn["content"][fragment["start"]:fragment["end"]]
    ia = [{key: item[key] for key in ("indicator_id", "revision_id")}
          for item in assessment["indicator_assessments"]]
    relevant = {item["indicator_id"] for item in actual["evidence"]}
    if variant == "full" and case in {"CASE.STUD.03", "CASE.STUD.04"}:
        target = TRANSFER if case == "CASE.STUD.03" else REWORK
        assert relevant == {target}
        target_ia, = [item for item in ia if item["indicator_id"] == target]
        assert contributions[target]["included_revision_ids"] == [str(target_ia["revision_id"])]
        assert contributions[target]["score"]["value"] == 1
        observation, = [item for item in calculation["c56"]["observations"]
                        if item["revision_id"] == str(target_ia["revision_id"])]
        assert observation["assessment_situation_id"] == as_id
        assert observation["assessment_revision_id"] == str(assessment["id"])
        assert observation["evidence_revision_id"] == str(analysis["id"])
        assert observation["refs"] == [_ref("evidence", actual["evidence"][0]["id"], "Сохранённое действие участника.")]
    else:
        assert not relevant
    if variant == "early" and case == "CASE.STUD.04":
        assert REWORK not in {item["indicator_id"] for item in ia}
        target, = [item for item in assessment["output"]["targets"] if item["indicator_id"] == REWORK]
        assert (target["status"], target["outcome"], target["opportunity"]) == ("NO_ASSESSMENT", None, "ABSENT")
        assert REWORK in {item["indicator_id"] for item in assessment["no_assessments"]}
        assert not any("R06" in event["payload"].get("scenario_event_ids", [])
                       for event in envelope["dialogue"]["events"])
    negatives = _stud03_negative_contexts(actual, analysis["material"]) if TRANSFER in relevant else {}
    _print_receipt(handoff, interim, cycle_id, calculation, contributions, analysis, assessment, ia, variant, negatives)


def _stud03_negative_contexts(accepted, material):
    later, = [event for event in material["events"] if event["event_type"] == "information_transferred"
              and event["payload"]["sender_id"] == "ARTEM"]
    reply, = [turn for turn in material["turns"] if turn["turn_id"] == later["cause"]["message_turn_id"]]
    assert reply["speaker_type"] == "character" and reply["speaker_id"] == "ARTEM"
    foreign = deepcopy(accepted)
    foreign["fragments"][0].update(turn_id=reply["turn_id"], start=0, end=len(reply["content"]), quote=reply["content"])
    foreign["evidence"][0]["ordered_turn_ids"] = [reply["turn_id"]]
    future = deepcopy(accepted)
    future["evidence"][0]["context_refs"].append(_ref("event", later["event_id"], "Поздняя выдача."))
    profile = deepcopy(accepted)
    profile["evidence"][0]["context_refs"].append(_ref("material", "profile:F01", "Описание профиля."))
    controls = {"foreign_action": (foreign, "M6_FRAGMENT_AUTHOR"),
                "future_delivery": (future, "M6_CONTEXT_FUTURE"),
                "profile_material": (profile, "M6_CONTEXT_REFERENCE")}
    for candidate, code in controls.values():
        with pytest.raises(ValueError, match=rf"^{code}$"):
            validate_current_analysis(candidate, material)
    return {name: code for name, (_, code) in controls.items()}


def _print_receipt(handoff, interim, cycle_id, calculation, contributions, analysis, assessment, ia, variant, negatives):
    envelope = handoff["envelope_json"]
    case = envelope["case_ref"]["id"]
    events = []
    for event in envelope["dialogue"]["events"]:
        payload = event["payload"]
        if ((case == "CASE.STUD.03" and (event["material_id"] == "M06" or payload.get("scenario_event_id") == "R05"))
                or (case == "CASE.STUD.04" and {"R04", "R06"}.intersection(payload.get("scenario_event_ids", [])))):
            events.append({key: event[key] for key in ("event_id", "event_type", "material_id", "sequence_no", "cause")}
                          | {"payload": {key: payload[key] for key in (
                             "scenario_event_id", "scenario_event_ids", "speaker_id", "author_id", "sender_id",
                             "recipient_ids", "response", "text",
                          ) if key in payload}})
    relevant = {item["indicator_id"] for item in analysis["analysis"]["evidence"]}
    event_turn_ids = {event["cause"][key] for event in events
                      for key in ("turn_id", "trigger_turn_id", "character_turn_id", "message_turn_id")
                      if key in event["cause"]}
    fragment_turn_ids = {fragment["turn_id"] for fragment in analysis["analysis"]["fragments"]}
    material_source = None
    if case == "CASE.STUD.03":
        source, = [item for item in analysis["material"]["materials"] if item["material_id"] == "M06"]
        private, public = [event for event in events if event["material_id"] == "M06"]
        assert source["event_id"] == private["event_id"] and private["payload"]["recipient_ids"] == ["assessee"]
        assert public["payload"]["recipient_ids"] == ["assessee", "DASHA"] and public["payload"]["author_id"] == "ARTEM"
        text = source["content"]["Текст"]
        quote = "8 из 16, то есть 50%"
        start = text.index(quote)
        material_source = {key: source[key] for key in ("material_id", "event_id", "available_sequence")}
        material_source["fragment"] = {"field": "/Текст", "start": start, "end": start + len(quote), "quote": quote}
    print("P4K11_STUD_RECEIPT " + json.dumps({
        "variant": variant, "case": case, "cycle_id": cycle_id,
        "assessment_situation_id": envelope["assessment_situation_ref"]["id"],
        "snapshot_checksum": envelope["assessment_situation_ref"]["checksum"],
        "handoff_id": handoff["handoff_id"], "handoff_checksum": handoff["envelope_checksum"],
        "boundary_sequence": handoff["boundary_sequence"], "events": events,
        "interim": dict(interim), "material_source": material_source,
        "turns": [{"turn_id": turn["turn_id"], "sequence_no": turn["sequence_no"], "speaker_id": turn["speaker_id"],
                   "speaker_type": turn["speaker_type"], "content": turn["content"],
                   "audience_fragments": envelope["runtime_state"]["battery_fragments"].get(turn["turn_id"]),
                   "audience": envelope["runtime_state"]["battery_audiences"].get(turn["turn_id"])}
                  for turn in envelope["dialogue"]["turns"]
                  if turn["turn_id"] in event_turn_ids | fragment_turn_ids or turn["content"] == MATERIAL_SHARE],
        "analysis_revision_id": analysis["id"], "assessment_revision_id": assessment["id"],
        "c54_id": assessment["c54"]["id"],
        "fragments": analysis["analysis"]["fragments"], "evidence": analysis["analysis"]["evidence"],
        "indicator_assessments": ia,
        "no_assessments": [{key: item[key] for key in ("indicator_id", "revision_id")}
                           for item in assessment["no_assessments"]],
        "outcomes": [{key: item[key] for key in ("indicator_id", "status", "outcome", "opportunity")}
                     for item in assessment["output"]["targets"]],
        "calculation_id": calculation["id"],
        "contributions": [contributions[indicator] for indicator in sorted(relevant)],
        "negative_controls": negatives,
        "last_confirmed_step": "C56_CONTRIBUTION" if relevant else "C54_WITHOUT_SCORED_IA",
        "missing_contribution_reason": (
            None if relevant else "STUD04_EARLY_WITHOUT_REWORK" if case == "CASE.STUD.04" and variant == "early"
            else "CONTROLLED_EMPTY_EVIDENCE"
        ),
        "readback_equal_after_replay": True,
    }, ensure_ascii=False, default=str), flush=True)


if __name__ == "__main__" and sys.argv[1:] == ["--internal"]:
    _internal(check_dialogue=_run_route)
