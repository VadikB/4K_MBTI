from datetime import datetime, timezone
import json
from types import SimpleNamespace
from urllib.error import HTTPError
from uuid import uuid4

import pytest

from Api.assessment import llm_retry, one_reply_templates, passport, problems, recovery, runtime, substantive_review, worker
from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.llm.provider_contract import load_provider_contract
from tests.one_reply_support import provider_response, user_context
from tests.unit.test_one_reply_templates import make_plan


class RecoveryConnection:
    def __init__(self):
        self.failure = None
        self.writes = []

    def execute(self, query, parameters):
        if "FROM assessment_llm_attempts" in query:
            assert "attempt_token=%s" in query and "disposition='rejected'" in query
            assert "response_json->'sent'" in query and "messages_json" not in query
            row = self.failure
        elif "SELECT 1 FROM assessment_work" in query:
            row = None
        else:
            assert query.startswith("UPDATE assessment_"), query
            self.writes.append((query, parameters))
            row = None
        return SimpleNamespace(fetchone=lambda: row)


@pytest.fixture
def saved_review(monkeypatch):
    c = RecoveryConnection()
    identity, situation_id, work_id, attempt_token = (uuid4() for _ in range(4))
    contract = load_provider_contract()
    params = {"temperature": 0.3, **contract["defaults"], "thinking": contract["thinking"],
              "response_format": {"type": "json_object"}}
    source = passport.prepare_input(make_plan(user_context()), 0, situation_id)
    source.update(provider=contract, request_parameters=params)
    candidate = one_reply_templates.assemble(source, provider_response(passport.messages(source, "generation")))
    row = {"assessment_id": identity, "organization_id": 4, "assignment_id": 7, "position": 0, "continue_requested": False,
           "plan_json": {"program": {"code": "synthetic"}}}
    situation = {"situation_id": situation_id, "position": 0, "state": "failed", "presented_at": None,
                 "revision": 0, "input_json": source}
    work = {"id": work_id, "assessment_id": identity, "situation_id": situation_id, "action_id": None,
            "state": "failed", "kind": "review", "attempt": 4, "attempt_token": attempt_token,
            "payload": {"candidate": candidate, "generation": 1, "review_transport_retried": True}}
    scope = {"phase": "review", "incident_version": 1, "assessment_id": str(identity), "assignment_id": 7,
             "organization_id": 4, "situation_id": str(situation_id), "outcome": "failed",
             "finding": {"evidence": {"operation": str(work_id)}}}
    receipts = {}
    monkeypatch.setattr(recovery, "lock_purge", lambda _c: None)
    monkeypatch.setattr(recovery, "assignment_scope", lambda *_args, **_kwargs: {"id": 7})
    monkeypatch.setattr(recovery, "_active_scope", lambda *_args: None)
    monkeypatch.setattr(recovery, "_snapshot_valid", lambda *_args: True)
    monkeypatch.setattr(recovery, "_participant_work", lambda *_args, **_kwargs: work)
    monkeypatch.setattr(recovery, "_situation", lambda *_args: situation)
    monkeypatch.setattr(recovery, "_work", lambda *_args, **_kwargs: work)
    monkeypatch.setattr(problems, "read", lambda *_args: {"scope_json": scope})
    monkeypatch.setattr(runtime, "pending_turn", lambda *_args: None)
    monkeypatch.setattr(runtime, "project", lambda *_args: {})
    monkeypatch.setattr(recovery.db, "assessment", lambda *_args, **_kwargs: row)
    monkeypatch.setattr(recovery.db, "current", lambda *_args: situation)
    monkeypatch.setattr(recovery.db, "now", lambda _c: datetime(2026, 12, 21, tzinfo=timezone.utc))
    monkeypatch.setattr(recovery.db, "receipt", lambda *_args: None)
    monkeypatch.setattr(recovery.db, "latest_recovery_receipt", lambda *_args: None)
    monkeypatch.setattr(recovery.db, "recovery_receipt",
                        lambda _c, _id, actor, _user, key: receipts.get((actor, key)))
    monkeypatch.setattr(recovery.db, "save_recovery_receipt",
                        lambda _c, **value: receipts.update({(value["actor_kind"], value["request_id"]): {
                            "request_fingerprint": value["request_fingerprint"], "receipt_json": value["receipt"],
                        }}))
    monkeypatch.setattr(recovery.incidents, "work_state", lambda *_args, **_kwargs: None)
    return SimpleNamespace(connection=c, row=row, situation=situation, work=work, scope=scope,
                           source=source, receipts=receipts)


def _record_rejection(monkeypatch, scenario, status):
    source, work = scenario.source, scenario.work
    messages = worker.review_messages(scenario.connection, source, work)
    contract = source["provider"]
    captured = []

    def urlopen(request, timeout):
        captured.append(json.loads(request.data))
        raise HTTPError(request.full_url, status, "Синтетический отказ", {}, None)

    monkeypatch.setattr("Api.llm.deepseek_gateway.request.urlopen", urlopen)
    gateway = DeepSeekGateway(api_keys=["synthetic-control"], model=contract["model"],
                              base_url=contract["endpoint"].removesuffix("/chat/completions"))
    with pytest.raises(LlmGatewayError) as error:
        gateway.chat_with_trace(messages, **source["request_parameters"], transport_attempts_limit=1)
    sent = error.value.sent
    scenario.connection.failure = {"sent": sent, "provider": error.value.provider}
    assert captured == [{"model": sent["model"], "messages": sent["messages"],
                         **{key: source["request_parameters"][key] for key in (
                             "temperature", "thinking", "response_format", "max_tokens")}}]
    return captured


@pytest.mark.parametrize("operator", [False, True], ids=["participant", "superadmin"])
@pytest.mark.parametrize("corrective", [False, True], ids=["initial", "corrective"])
def test_review_recovery_checks_wire_request_and_preserves_delivery_receipt(saved_review, monkeypatch, operator, corrective):
    s = saved_review
    c, work, row = s.connection, s.work, s.row
    initial = worker.review_messages(c, s.source, work)
    if corrective:
        invalid = "{"
        with pytest.raises(json.JSONDecodeError) as error:
            json.loads(invalid)
        feedback = substantive_review.feedback(error.value, invalid, source=s.source, candidate=work["payload"]["candidate"])
        work["payload"], delayed = llm_retry.next_attempt(work["payload"], feedback, uuid4(), prefix="review")
        assert not delayed
    capture = _record_rejection(monkeypatch, s, 400)
    assert (capture[0]["messages"] != initial) is corrective
    command = {"work_id": str(work["id"]), "situation_id": str(work["situation_id"]), "failure_version": 4}
    if not operator:
        command = {**command, "expected_position": 0, "expected_revision": 0}
    options = {"problem_reference": "synthetic-reference", "path_work_id": work["id"]} if operator else {}

    def send():
        return recovery.retry(c, row["assessment_id"], 10, "stable-request", command, **options)

    assert recovery.participant_target(c, row, s.situation, None, recovery.db.now(c)) is None
    assert "operator_actions" not in recovery.operator_projection(c, s.scope, "synthetic-reference")
    with pytest.raises(recovery.Conflict, match=recovery.REVIEW_REQUEST_UNCHANGED):
        send()
    assert c.writes == [] and s.receipts == {} and len(capture) == 1

    original = worker.messages

    def corrected_messages(source, kind, **kwargs):
        messages = original(source, kind, **kwargs)
        content = json.loads(messages[0]["content"])
        content["instruction"] += " Соблюдай схему JSON."
        messages[0]["content"] = json.dumps(content, ensure_ascii=False)
        return messages

    monkeypatch.setattr(worker, "messages", corrected_messages)
    result = send()
    assert send() == result
    assert len(s.receipts) == 1 and len(c.writes) == 2 and len(capture) == 1
    keys, recorded_budget, work_id = c.writes[0][1]
    expected_keys = {"review_transport_retried"}
    if not corrective:
        expected_keys.update(("review_repair", "review_repair_attempt_token"))
    assert set(keys) == expected_keys
    assert json.loads(recorded_budget) == {"max_attempts": 7} and work_id == work["id"]
    assert result["recovery_receipt"]["failure_version"] == work["attempt"] == 4


@pytest.mark.parametrize("status", [429, 503])
def test_temporary_failure_keeps_the_same_outgoing_request_retryable(saved_review, monkeypatch, status):
    s = saved_review
    _record_rejection(monkeypatch, s, status)
    assert recovery.participant_target(s.connection, s.row, s.situation, None, recovery.db.now(s.connection))
    assert recovery.operator_projection(s.connection, s.scope, "synthetic-reference")["operator_actions"]


def test_missing_wire_receipt_cannot_authorize_another_send(saved_review, monkeypatch):
    s = saved_review
    _record_rejection(monkeypatch, s, 400)
    s.connection.failure["sent"] = {}
    assert recovery.participant_target(s.connection, s.row, s.situation, None, recovery.db.now(s.connection)) is None
    card = recovery.operator_projection(s.connection, s.scope, "synthetic-reference")
    assert card["recovery"]["reason"] == recovery._REASONS["ASSESSMENT_RECOVERY_SOURCE_MISSING"]


def test_changes_to_timeout_do_not_replace_a_change_in_outgoing_content(saved_review, monkeypatch):
    s = saved_review
    _record_rejection(monkeypatch, s, 400)
    at = recovery.db.now(s.connection)
    s.source["request_parameters"]["timeout_seconds"] += 10
    assert recovery.participant_target(s.connection, s.row, s.situation, None, at) is None
    s.source["request_parameters"]["max_tokens"] += 10
    assert recovery.participant_target(s.connection, s.row, s.situation, None, at)
