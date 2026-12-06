"""Presentation of independent review receipts and saved participant results."""
from collections import Counter
from html.parser import HTMLParser
import json

from Api import cycle_review_html as html


class Anchors(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.ids = Counter()
        self.references = set()
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        node = dict(attrs)
        if "id" in node:
            self.ids[node["id"]] += 1
        if tag == "a" and (node.get("href") or "").startswith("#"):
            self.references.add(node["href"][1:])


def snapshot_fixture():
    check_id = "common.scenario_executability"
    candidate = {"Материалы": [{"MaterialID": "M01", "Название": "<em>Срок</em>", "Текст": "Статус к 13:30."},
                               {"MaterialID": "M03", "Текст": "Пересчёт завершается в 12:00."}]}
    scope = {"attempt_token": "attempt", "operation_id": "preparation", "operation_attempt": 1,
             "case_id": "CASE.SPEC.03", "case_version": "fixture", "decision_id": "decision"}
    protocol = {"version": "3.5.0"}
    role_input = {"protocol": protocol, "candidate_as": candidate,
                  "protected_checks": [{"check_id": check_id, "requirement": "Проверка хода сценария."}]}
    refs = [{"role": "user", "content_sha256": "requested"}]
    fail = {"check_id": check_id, "status": "FAIL", "reason": "Синтетическое замечание о ходе сценария.",
            "findings": [{"reason": "Недостаточно времени на подтверждение полномочий.",
                          "paths": ["candidate_as/Материалы"]}]}
    normalized = {"check_id": check_id, "status": "TECHNICAL_ERROR",
                  "reason": "Ответ проверки содержит противоречивую или нелокализованную находку.",
                  "protocol_errors": [{"code": "FINDING_BASIS_REQUIRED", "path": "findings/0/requirement_ref"}]}
    passed = {"check_id": check_id, "status": "PASS", "reason": "Подтверждена возможность выполнить сценарий.",
              "evidence_paths": ["/candidate_as/Материалы/M03/Текст"]}

    def event(ident, kind, body, **refs):
        return {"id": ident, "kind": kind, "body": body, "scope": {**scope, **refs}, "recorded_at": "fixture"}

    events = [
        event(1, "as_input", {}),
        event(2, "as_candidate", {"candidate_as": candidate, "candidate_checksum": "checked"}),
        event(3, "request_prepared", {}, role="tester", candidate_checksum="checked", messages=refs),
        event(4, "provider_result", {"status": "received", "response_content": json.dumps({"checks": [fail]})},
              attempt_id=3, messages=refs),
        event(5, "model_validation", {"kind": "normalized_review", "checks": [normalized]}, attempt_id=3),
        event(6, "request_prepared", {}, role="challenger", candidate_checksum="checked", messages=refs),
        event(7, "provider_result", {"status": "received", "response_content": json.dumps({"checks": [passed]})},
              attempt_id=6, messages=refs),
        event(8, "request_prepared", {}, role="context_review", stage="materials", candidate_checksum="checked", messages=refs),
        event(9, "model_validation", {"kind": "context_review", "receipt": {"stage": "materials",
              "status": "compatible", "input_checksum": "context-input", "candidate_checksum": "checked"}}, attempt_id=8),
        event(10, "as_prepared", {"candidate_as": candidate, "candidate_checksum": "checked",
              "admission_decision": {"rule": {"mode": "advisory", "version": "1"}, "checked_version": {"checksum": "checked"},
                                     "standard": {"review_status": "INCOMPLETE", "admitted": False},
                                     "actual": {"reason": "ADVISORY_REVIEW", "admitted": True}},
              "tester": {"protocol": protocol, "candidate_checksum": "checked",
                         "independent_checks": {"tester": [normalized], "challenger": [passed]}}}),
        event(11, "context_review_selection", {"checksum": "checked", "verified": True, "situation_id": "situation"}),
    ]
    skills = [{"skill_id": skill_id, "skill_name": name, "score": None if value is None else {"value": value},
               "skill_description": f"Описание навыка {name}", "presentation": {"label": "Сохранённое пояснение"},
               "components": [{"required_indicator_ids": [skill_id]}]}
              for skill_id, name, value in [("s1", "Навык один", 0), ("s2", "Навык два", 0),
                                            ("s3", "Навык три", 1.5), ("s4", "Навык четыре", None)]]
    c67 = {"skills": skills, "competencies": [{"competency_id": "c1", "competency_name": "Компетенция",
                                                "skill_ids": [skill["skill_id"] for skill in skills]}],
           "descriptive": {"summary": ["Итог", "Итог"],
                          "claims": [{"kind": "explanation", "text": "Содержательное объяснение", "skill_ids": ["s1"]}]},
           "limitations": ["Ограничение результата"],
           "recommendations": [{"goal": "Цель практики", "practice": "Сопоставить новый пример."}]}
    evidence = [{"indicator_id": skill["skill_id"], "in_calculation": True, "ia_id": f'ia-{skill["skill_id"]}',
                 "ia": {"status": "interpretable", "refs": [{"kind": "turn", "id": f'turn-{skill["skill_id"]}'}]},
                 "evidence": {}} for skill in skills]
    situation = {"id": 1, "assessment_situation_id": "situation", "position_no": 1, "decision_id": "decision",
                 "status": "closed", "ordinal": 1, "presented_at": "fixture", "participant_payload": {"title": "Ситуация"},
                 "case_id": scope["case_id"], "case_version": scope["case_version"], "preparation": {"candidate_checksum": "checked"},
                 "characters": [], "audiences": {}, "turns": [{"turn_id": f'turn-{skill["skill_id"]}', "speaker_type": "assessee",
                   "speaker_id": "assessee", "sequence_no": index, "content_text": f'Реплика {skill["skill_id"]}'}
                   for index, skill in enumerate(skills)], "events": [], "decisions": []}
    return {"events": events, "message_content": {"requested": json.dumps(role_input, ensure_ascii=False)},
            "state": {"status": "completed", "step": "M8"}, "run_no": "P4K-RUN-fixture", "cycle": {},
            "registration": {"documents": [], "assignment": {"id": "assignment"}, "release": "fixture",
                             "review_rule": {"mode": "advisory", "version": "1"}},
            "context": {"profile": None, "questionnaire": None, "confirmations": []},
            "situations": [situation], "plan": {"route": [{"case_id": scope["case_id"], "case_version": scope["case_version"]}]},
            "operations": [], "route_decisions": [], "report": {"id": "report", "results_revision_id": "revision", "c67": c67},
            "assessment_evidence": evidence, "calculation": {"c56_json": {
                "planned_target_set": [{"indicator_id": skill["skill_id"]} for skill in skills]}}}


def test_preparation_links_role_sources_exact_validator_and_outcome():
    markup = html.render(snapshot_fixture(), version=1).decode()
    graph = Anchors(markup)
    assert graph.references <= graph.ids.keys()
    assert graph.ids.most_common(1)[0][1] == 1
    assert "Ответ роли · FAIL" in markup and "Ответ роли · PASS" in markup
    assert "Синтетическое замечание о ходе сценария." in markup
    assert "Недостаточно времени на подтверждение полномочий." in markup
    assert "Оценка серверного валидатора" in markup
    assert "FINDING_BASIS_REQUIRED</code> · поле <code>findings/0/requirement_ref" in markup
    assert "Конкретный фрагмент не уточнён." in markup
    assert "&lt;em&gt;Срок&lt;/em&gt;" in markup
    assert "Пересчёт завершается в 12:00." in markup
    assert "Контрольная сумма входа <code>context-input</code>" in markup
    assert "Выбранная версия после проверки материалов" in markup
    assert "ADVISORY_REVIEW" in markup and "Предъявление подтверждено" in markup
    assert html.anchor("call", 3) in graph.references
    assert html.anchor("call-input", 3) in graph.references
    assert html.anchor("preparation-decision", 10) in graph.references


def test_participant_report_and_radar_keep_each_evidence_path():
    markup = html.render(snapshot_fixture(), version=1).decode()
    graph = Anchors(markup)
    assert "Компетенция" in markup and "Содержательное объяснение" in markup
    assert "Сохранённые рекомендации" in markup and "Сопоставить новый пример." in markup
    assert markup.count("<p>Итог</p>") == 1
    assert markup.count('class="point shared-point"') == 1
    assert 'aria-label="Навык три · 1.5 из 3"' in markup
    assert 'aria-label="Навык четыре · Нет показателя"' in markup
    for skill_id in ("s1", "s2", "s3", "s4"):
        assert html.anchor("skill", skill_id) in graph.references
        assert html.anchor("turn", f"turn-{skill_id}") in graph.references


def test_completed_dialogue_shows_refusal_and_exact_retry_on_the_participant_turn():
    snapshot = snapshot_fixture()
    scope = {"phase": "dialogue", "assessment_situation_id": "situation", "operation_id": "dialogue-request",
             "turn_id": "turn-s1", "operation_attempt": 1, "attempt_token": "failed-attempt"}
    retry = {**scope, "operation_attempt": 2, "previous_attempt_token": scope["attempt_token"],
             "attempt_token": "retried-attempt"}
    call = {"role": "m5-semantic", "rule_id": "SCENARIO_CONTROL", "call_attempt": 1}

    def event(ident, kind, body, **refs):
        return {"id": ident, "kind": kind, "body": body, "scope": refs, "recorded_at": "fixture"}

    snapshot["events"] += [
        event(12, "request_prepared", {}, **scope, **call),
        event(13, "provider_result", {"status": "received", "response_content": "{"}, attempt_id=12),
        event(14, "model_validation", {"kind": "dialogue_decision", "status": "rejected",
              "code": "SEMANTIC_OUTPUT_INVALID", "rule_id": "SCENARIO_CONTROL", "basis": "Ошибка разбора ответа."},
              attempt_id=12),
        event(15, "dialogue_attempt_outcome", {"status": "failed", "code": "SEMANTIC_OUTPUT_INVALID",
              "rule_id": "SCENARIO_CONTROL", "basis": "Ошибка разбора ответа.", "sequence_no": 0}, **scope),
        event(16, "request_prepared", {}, **retry, **call),
        event(17, "provider_result", {"status": "received", "response_content": '{"code":"FINAL"}'}, attempt_id=16),
        event(18, "model_validation", {"kind": "dialogue_decision", "status": "accepted",
              "code": "FINAL", "rule_id": "SCENARIO_CONTROL", "basis": "Вызов проверен."}, attempt_id=16),
        event(19, "dialogue_attempt_outcome", {"status": "applied", "sequence_no": 0}, **retry),
    ]
    markup = html.render(snapshot, version=3).decode()
    graph = Anchors(markup)
    assert graph.references <= graph.ids.keys()
    assert graph.ids.most_common(1)[0][1] == 1
    thread = markup.split('class="dialogue-attempts"', 1)[1].split('Реплика s2', 1)[0]
    assert 'data-status="failed"' in thread and 'data-status="applied"' in thread
    assert "SEMANTIC_OUTPUT_INVALID" in thread and "Ошибка разбора ответа." in thread
    assert "<blockquote>{</blockquote>" in thread and "<code>FINAL</code>" in thread
    assert "Следующая попытка хода" in thread and "Предыдущая попытка хода" in thread
    assert "Реплика, с которой продолжился диалог" in thread
    assert "попытка хода 2 · вызов модели 1" in thread
    assert 'Предыдущая попытка</a>' in markup and 'Следующая попытка</a>' in markup


def test_processing_notes_show_exact_checks_before_technical_receipts():
    role = {"scope": {"role": "m8-description"}}
    refusal = html._processing_notes(role, [{"status": "rejected", "code": "M8_DESCRIPTION_SUMMARY_INVALID"}],
                                      relations=[(3, "Следующая попытка")])
    plain = refusal.split("<details", 1)[0]
    assert "Ответ отклонён" in plain and "M8_DESCRIPTION_SUMMARY_INVALID" in plain
    assert "Сводка не прошла проверку" in plain and "Открыть следующую попытку обработки" in plain
    corrected = html._processing_notes(role, [{"status": "accepted", "kind": "m8_validation"}],
                                        relations=[(1, "Предыдущая попытка")])
    assert "Исправленное описание прошло проверку." in corrected.split("<details", 1)[0]

    for mode, label in (("interim", "Промежуточное"), ("final", "Итоговое")):
        assessment = html._processing_notes({"scope": {"role": "m6-assessment"}}, [
            {"kind": "indicator_assessment", "status": "stored", "mode": mode, "result_event_id": 25,
             "targets": [{"indicator_id": "K2.I07", "status": "INTERIM" if mode == "interim" else "ASSESSED",
                          "rationale": "Сохранённое основание оценивания."}]},
        ])
        plain = assessment.split("<details", 1)[0]
        assert f"{label} оценивание · Сохранён результат C-54" in plain
        assert "K2.I07" in plain and "Сохранённое основание оценивания." in plain
        assert html.anchor("event", 25) in plain

    profile = html._processing_notes({"scope": {"role": "profile_fit"}}, [
        {"kind": "profile_fit", "status": "accepted", "assessments": [{"case_id": "CASE.SPEC.02",
         "status": "clarification_required", "message": "Что входит в ваши полномочия?"}]},
    ])
    assert "Что входит в ваши полномочия?" in profile.split("<details", 1)[0]
    assert "итог проверки установить нельзя" in html._processing_notes(role, [])
