"""Controlled SPEC.02 replies and replay of receipts for scoped M5 clarification."""
from copy import deepcopy
import json
from threading import Event, Lock
from time import sleep
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import (
    BATTERY_V04_SCENARIO_CURRENT, M5_BATTERY_PILOT_REVIEW_PACKAGES, M5_REVIEW_RESPONSE_PACKAGE, ROOT,
)
from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import OperationBudget
from Api.m5_functional_generation_service import build_passport_snapshot, build_persistence_trace, checksum, prepare
from Api.m5_review_clarification import CLARIFICATION_SUFFIX
from tests.integration.test_m5_battery_v04_db import V04Gateway
from tests.unit.test_m5_student_battery_runtime import StudentGateway, student_snapshot
from tests.unit.test_m5_v7_start_review import pilot_cases

CLARITY = "quality.clarity"
AUTHORITY = "common.authority"
ROLE_TRACE = {"tester": "provider_operation", "challenger": "challenger_operation"}
MATERIAL_TEXT = (
    "Срок поставки A меняется с 45 на 70 календарных дней. "
    "Быстрее ли A, чем B (60 дней)? Нет, 70 дней больше 60 дней."
)
FINDING = {
    "code": "EDITORIAL_AWKWARD_PHRASING", "severity": "non_blocking", "requirement_ref": CLARITY,
    "reason": "Риторический вопрос усложняет чтение, хотя единица и смысл ясны.",
}
PASS_REASON = "Текст сразу отвечает на вопрос и однозначно сообщает, что 70 календарных дней больше 60."
WARNING_REASON = "Вопрос и следующий за ним ответ однозначны, но редакционно избыточны."


class ClarifyingGateway(V04Gateway):
    def __init__(self, role="tester", outcome="pass", *, blocker=False, attempts=2, wait=0):
        super().__init__()
        self.role = role
        self.outcome = outcome
        self.blocker = blocker
        self.attempts = attempts
        self.wait = wait
        self.budgets = {}
        self.dispatched_budgets = {}
        self.responses = {}

    def operation_budget(self, operation_id):
        assert operation_id not in self.budgets
        budget = OperationBudget(self.attempts, 60)
        self.budgets[operation_id] = budget
        return budget

    def chat_with_trace(self, messages, **kwargs):
        route = kwargs["routing_key"]
        budget = kwargs["operation_budget"]
        self.dispatched_budgets[route] = budget
        budget.reserve()
        if route.endswith(CLARIFICATION_SUFFIX):
            payload = json.loads(messages[-1]["content"])
            self.calls.append((route, deepcopy(messages), payload))
            row = deepcopy(payload["previous_rows"][0]["original_row"])
            if self.outcome == "pass":
                row.update(status="PASS", findings=[], reason=PASS_REASON)
            elif self.outcome == "warning":
                row.update(status="FAIL", reason=WARNING_REASON)
            elif self.outcome == "json":
                return SimpleNamespace(content="{", sent={"messages": messages}, provider={})
            token = payload["clarification_id"]
            if self.outcome in {"foreign-role", "foreign-candidate", "foreign-round"}:
                first_route = route.removesuffix(CLARIFICATION_SUFFIX)
                first_payload = next(body for key, _, body in self.calls if key == first_route)
                dispatch = deepcopy(first_payload["review_dispatch"])
                dispatch.update({
                    "candidate_sha256": checksum(first_payload["candidate_as"]),
                    "package": first_payload["review_package"],
                    "request_id": first_route, "request_sha256": checksum(next(
                        sent for key, sent, _ in self.calls if key == first_route
                    )), "attempt": 1,
                })
                key, value = {"foreign-role": ("reviewer", "challenger"),
                              "foreign-candidate": ("candidate_sha256", "0" * 64),
                              "foreign-round": ("round", 2)}[self.outcome]
                dispatch[key] = value
                # Keep the initial response fingerprint and change only the tested dispatch field.
                token = checksum({"dispatch": dispatch, "response_sha256": checksum(self.responses[first_route].encode()),
                                  "check_ids": [CLARITY]})
                row.update(status="PASS", findings=[], reason=PASS_REASON)
            sleep(self.wait)
            return SimpleNamespace(content=json.dumps({"clarification_id": token, "checks": [row]}, ensure_ascii=False),
                                   sent={"messages": messages}, provider={})
        if self.outcome == "budget-json" and f":{self.role}:01:" in route and not route.endswith(":json-retry"):
            self.calls.append((route, deepcopy(messages), json.loads(messages[-1]["content"])))
            return SimpleNamespace(content="{", sent={"messages": messages}, provider={})
        retry = route.endswith(":json-retry")
        response = super().chat_with_trace(messages[:-1] if retry else messages, **kwargs)
        _, _, payload = self.calls[-1]
        if retry:
            self.calls[-1] = (route, deepcopy(messages), payload)
            response.sent["messages"] = messages
        if ":generation:" in route:
            candidate = json.loads(response.content)
            case_id = payload["case"]["CaseID"]
            candidate["AssessmentSituationID"] = str(uuid5(NAMESPACE_URL, "task10:" + case_id))
            if case_id == "CASE.SPEC.02":
                material = next(row for row in candidate["Материалы"] if row["MaterialID"] == "M03")
                material["Текст"] = MATERIAL_TEXT
            response.content = json.dumps(candidate, ensure_ascii=False)
        self.responses[route] = response.content
        return response

    def review_response(self, routing, payload, checks):
        role = payload["review_dispatch"]["reviewer"]
        candidate = payload["candidate_as"]
        for row in checks:
            if role == self.role and row["check_id"] == CLARITY:
                path = row["evidence_paths"][0]
                if payload["case"]["CaseID"] == "CASE.SPEC.02":
                    index = next(i for i, material in enumerate(candidate["Материалы"]) if material["MaterialID"] == "M03")
                    path = f"/candidate_as/Материалы/{index}/Текст"
                row.update(status="PASS", reason=WARNING_REASON, evidence_paths=[path],
                           findings=[{**FINDING, "paths": [path]}])
            if self.blocker and role == "tester" and row["check_id"] == AUTHORITY:
                row.update(status="FAIL", reason="Синтетический подтверждённый блокер полномочий.", findings=[{
                    "code": "AUTHORITY_BLOCKER", "severity": "blocking", "requirement_ref": AUTHORITY,
                    "reason": "Ролевой мандат в этой ситуации отсутствует.", "paths": row["evidence_paths"],
                }])
        return super().review_response(routing, payload, checks)


@pytest.fixture
def fixed_spec02(pilot_cases):
    cases, bank = pilot_cases
    return build_passport_snapshot(
        case_version=cases[2], operation_id="task10-fixed-spec02", synthetic=True, battery_pilot=True,
        as_package=ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"],
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        battery_scenario_package=ROOT / BATTERY_V04_SCENARIO_CURRENT,
        package_ref={"id": bank["id"], "version": bank["version"]},
        profile={"user_context": {"regular_tasks": ["Сверяю рабочие предложения."]}},
    )


def _no_contract(snapshot):
    older = deepcopy(snapshot)
    older["refs"].pop("review_response")
    return older


@pytest.mark.parametrize(("role", "outcome", "terminal"), [
    ("tester", "pass", "PASS"), ("challenger", "warning", "PASS_WITH_WARNINGS"),
])
def test_only_affected_rows_are_clarified(fixed_spec02, role, outcome, terminal):
    previous = prepare(_no_contract(fixed_spec02), ClarifyingGateway(role, outcome))
    assert previous["tester"]["aggregation"]["status"] == "INCOMPLETE"
    gateway = ClarifyingGateway(role, outcome, wait=0.008)
    result = prepare(fixed_spec02, gateway)
    assert result["tester"]["aggregation"]["status"] == terminal
    assert result["candidate_checksum"] == previous["candidate_checksum"]
    assert result["repair"] is None
    assert len([key for key, _, _ in gateway.calls if ":generation:" in key]) == 1
    other = "tester" if role == "challenger" else "challenger"
    tester = result["tester"]
    batch = tester[ROLE_TRACE[role]]["batches"][0]
    first, second = batch["calls"]
    assert sum(len(row["calls"]) for row in tester[ROLE_TRACE[role]]["batches"]) == 4
    assert sum(len(row["calls"]) for row in tester[ROLE_TRACE[other]]["batches"]) == 3
    assert first["review_dispatch"]["candidate_sha256"] == second["review_dispatch"]["candidate_sha256"] == result["candidate_checksum"]
    assert second["review_dispatch"]["check_ids"] == [CLARITY]
    assert second["elapsed_ms"] >= 8
    assert gateway.dispatched_budgets[batch["operation_id"]] is gateway.dispatched_budgets[batch["operation_id"] + CLARIFICATION_SUFFIX]
    request = next(body for path, _, body in gateway.calls if path.endswith(CLARIFICATION_SUFFIX))
    original = next(row for row in json.loads(first["response_content"])["checks"] if row["check_id"] == CLARITY)
    assert request["previous_rows"][0]["original_row"] == original and original["status"] == "PASS"
    assert request["previous_rows"][0]["related_materials"][original["evidence_paths"][0]] == MATERIAL_TEXT
    assert request["previous_rows"][0]["protocol_errors"][0]["code"] == "STATUS_FINDINGS_CONFLICT"
    assert batch["clarification"]["accepted_check_ids"] == [CLARITY]
    for name in ROLE_TRACE:
        before_rows, after_rows = (value["tester"]["independent_checks"][name] for value in (previous, result))
        assert [{k: v for k, v in row.items() if k != "operation_id"} for row in before_rows if row["check_id"] != CLARITY or name != role] == [
            {k: v for k, v in row.items() if k != "operation_id"} for row in after_rows if row["check_id"] != CLARITY or name != role
        ]
    trace = json.loads(json.dumps(build_persistence_trace(fixed_spec02, result), sort_keys=True))
    functional_gate(trace, operation_id=fixed_spec02["operation_id"])
    functional_gate(trace, operation_id=fixed_spec02["operation_id"])
    assert [warning["check_id"] for warning in tester["aggregation"]["warnings"]] == ([] if outcome == "pass" else [CLARITY])


@pytest.mark.parametrize("outcome", ["repeat", "json", "foreign-role", "foreign-candidate", "foreign-round", "budget-json"])
def test_bad_clarification_remains_incomplete(fixed_spec02, outcome):
    gateway = ClarifyingGateway("tester", outcome)
    result = prepare(fixed_spec02, gateway)
    batch = result["tester"]["provider_operation"]["batches"][0]
    assert result["tester"]["aggregation"]["status"] == "INCOMPLETE"
    assert result["repair"] is None
    assert len(batch["calls"]) == 2
    assert [error["code"] for error in result["tester"]["aggregation"]["verification_errors"]] == ["STATUS_FINDINGS_CONFLICT"]
    if outcome == "budget-json":
        assert "clarification" not in batch and batch["parse_failures"][0]["attempt"] == 1
        request_id = batch["operation_id"]
        assert [key for key, _, _ in gateway.calls if key.startswith(request_id)] == [
            request_id, request_id + ":json-retry",
        ]
    else:
        assert batch["clarification"]["accepted_check_ids"] == []


def test_confirmed_blocker_still_uses_addressed_candidate_repair(fixed_spec02):
    gateway = ClarifyingGateway("challenger", "repeat", blocker=True)
    result = prepare(fixed_spec02, gateway)
    assert result["tester"]["aggregation"]["status"] == "FAIL"
    assert result["repair"]["outcome"] == "UNCHANGED_CANDIDATE"
    repair = next(body for path, _, body in gateway.calls if ":generation:repair:" in path)
    assert [row["check_id"] for row in repair["blocking_failures"]] == [AUTHORITY]
    assert repair["rejected_candidate_checksum"] == result["candidate_checksum"]


STUDENT_LINKS = {
    4: (
        "indicator:K3.I11",
        ["/candidate_as/IndicatorObservability/6/Кондиция"],
        ["/candidate_as/IndicatorObservability/6/Конкретное условие"],
    ),
    5: (
        "common.confidentiality",
        [f"/candidate_as/Материалы/{index}/Кому известно до начала" for index in range(3)],
        [f"/candidate_as/Материалы/{index}/Текст" for index in range(3)],
    ),
}


class StudentEvidenceGateway(StudentGateway):
    def __init__(self, number, outcome, *, blocker=False):
        super().__init__()
        self.check_id, self.invalid, self.actual = STUDENT_LINKS[number]
        self.outcome = outcome
        self.blocker = blocker

    def chat_with_trace(self, messages, **kwargs):
        route = kwargs["routing_key"]
        payload = json.loads(messages[-1]["content"])
        if route.endswith(CLARIFICATION_SUFFIX):
            self.calls.append((route, deepcopy(messages), payload))
            row = deepcopy(payload["previous_rows"][0]["original_row"])
            if self.outcome == "pass":
                row.update(reason="Повторная сверка по полям с этими адресами.", evidence_paths=self.actual)
            elif self.outcome == "unrelated":
                row["evidence_paths"] = ["/candidate_as/Version"]
            elif self.outcome == "fail":
                row.update(status="FAIL", reason="Повторная сверка подтвердила содержательный дефект.",
                           findings=[{"code": "STUDENT_RULE_BROKEN", "severity": "blocking",
                                      "requirement_ref": self.check_id, "paths": self.actual,
                                      "reason": "Сверка с паспортом выявила разглашение."}])
            content = json.dumps({"clarification_id": payload["clarification_id"], "checks": [row]}, ensure_ascii=False)
            return SimpleNamespace(content=content, sent={"messages": messages}, provider={})

        reply = super().chat_with_trace(messages, **kwargs)
        if payload.get("review_dispatch", {}).get("reviewer") != "challenger":
            return reply
        result = json.loads(reply.content)
        target = next((row for row in result["checks"] if row["check_id"] == self.check_id), None)
        if target is None:
            return reply
        target["evidence_paths"].extend(self.invalid)
        if self.blocker:
            authority = next(row for row in result["checks"] if row["check_id"] == AUTHORITY)
            authority.update(status="FAIL", reason="Обнаружено нарушение полномочий.", findings=[{
                "code": "AUTHORITY_BLOCKER", "severity": "blocking", "requirement_ref": AUTHORITY,
                "reason": "Участнику приписаны полномочия, которых у него нет.", "paths": authority["evidence_paths"],
            }])
        reply.content = json.dumps(result, ensure_ascii=False)
        return reply


@pytest.mark.parametrize("number", [4, 5])
def test_student_challenger_rechecks_links_against_the_same_candidate_and_replays(number):
    snapshot = student_snapshot(number)
    gateway = StudentEvidenceGateway(number, "pass")
    result = prepare(snapshot, gateway)
    assert result["admitted_for_participant"]
    assert result["repair"] is None
    tested = result["tester"]
    batch, = [row for row in tested["challenger_operation"]["batches"] if row.get("clarification")]
    first, corrected = (call["review_dispatch"] for call in batch["calls"])
    assert {key: first[key] for key in ("round", "reviewer", "batch_no", "candidate_sha256")} == {
        key: corrected[key] for key in ("round", "reviewer", "batch_no", "candidate_sha256")
    }
    assert corrected["check_ids"] == batch["clarification"]["accepted_check_ids"] == [gateway.check_id]
    request, = [body for route, _, body in gateway.calls if route.endswith(CLARIFICATION_SUFFIX)]
    row, = request["previous_rows"]
    assert row["evidence_path_correction"]["unresolved_paths"] == gateway.invalid
    assert all(path in row["related_materials"] for path in gateway.actual)
    assert all(path not in row["related_materials"] for path in gateway.invalid)
    assert not any("clarification" in row for row in tested["provider_operation"]["batches"])
    trace = json.loads(json.dumps(build_persistence_trace(snapshot, result), sort_keys=True))
    functional_gate(trace, operation_id=snapshot["operation_id"])


@pytest.mark.parametrize("outcome", ["repeat", "unrelated", "fail"])
def test_student_challenger_correction_preserves_strict_admission(outcome):
    snapshot = student_snapshot(5)
    gateway = StudentEvidenceGateway(5, outcome)
    result = prepare(snapshot, gateway)
    assert not result["admitted_for_participant"]
    aggregation = result["tester"]["aggregation"]
    if outcome == "fail":
        assert aggregation["status"] == "FAIL"
        blocker, = aggregation["blocking_failures"]
        assert blocker["check_id"] == gateway.check_id
    else:
        assert aggregation["status"] == "INCOMPLETE"
        assert [error["code"] for error in aggregation["verification_errors"]] == ["REVIEW_EVIDENCE_REQUIRED"]
        batch, = [row for row in result["tester"]["challenger_operation"]["batches"] if row.get("clarification")]
        assert len(batch["calls"]) == 2
        assert batch["clarification"]["accepted_check_ids"] == []


def test_student_does_not_retry_links_in_batch_with_confirmed_substantive_failure():
    gateway = StudentEvidenceGateway(5, "pass", blocker=True)
    result = prepare(student_snapshot(5), gateway)
    assert not result["admitted_for_participant"]
    assert result["tester"]["aggregation"]["status"] == "FAIL"
    assert not any(route.endswith(CLARIFICATION_SUFFIX) for route, _, _ in gateway.calls)
    assert [row["check_id"] for row in result["tester"]["aggregation"]["blocking_failures"]] == [AUTHORITY]


def test_exhausted_transport_keeps_the_initial_conflict(fixed_spec02):
    result = prepare(fixed_spec02, ClarifyingGateway("tester", "pass", attempts=1))
    assert result["tester"]["aggregation"]["status"] == "INCOMPLETE"
    batch = result["tester"]["provider_operation"]["batches"][0]
    assert len(batch["calls"]) == 1
    assert batch["clarification"]["error"] == "REVIEW_CLARIFICATION_UNAVAILABLE"


@pytest.mark.parametrize("timeout", [False, True])
def test_two_slots_include_clarification_and_collect_in_plan_order(fixed_spec02, timeout):
    class OverlappingGateway(ClarifyingGateway):
        def __init__(self):
            super().__init__("tester", "pass")
            self.challenger_batch_two = Event()
            self.clarification = Event()
            self.lock = Lock()
            self.active = set()
            self.finished = []
            self.peak = 0

        def chat_with_trace(self, messages, **kwargs):
            if ":generation:" in kwargs["routing_key"]:
                return super().chat_with_trace(messages, **kwargs)
            payload = json.loads(messages[-1]["content"])
            dispatch = payload["review_dispatch"]
            clarifying = kwargs["routing_key"].endswith(CLARIFICATION_SUFFIX)
            call = (dispatch["reviewer"], dispatch["batch_no"], clarifying)
            with self.lock:
                assert call not in self.active and call not in self.finished
                self.active.add(call)
                self.peak = max(self.peak, len(self.active))
            try:
                if call == ("tester", 1, False):
                    assert self.challenger_batch_two.wait(5)
                if call == ("challenger", 2, False):
                    self.challenger_batch_two.set()
                    assert self.clarification.wait(5)
                if clarifying:
                    with self.lock:
                        assert self.active == {call, ("challenger", 2, False)}
                        self.clarification.set()
                    if timeout:
                        raise LlmGatewayError("Синтетический тайм-аут", sent={"messages": messages},
                                              provider={"transport_attempts": [{"outcome": "timeout"}]})
                return super().chat_with_trace(messages, **kwargs)
            finally:
                with self.lock:
                    self.active.remove(call)
                    self.finished.append(call)

    gateway = OverlappingGateway()
    prepared = prepare(fixed_spec02, gateway)
    tested = prepared["tester"]
    assert gateway.peak == 2
    assert not gateway.active
    assert gateway.finished[0] == ("challenger", 1, False)
    assert len(gateway.finished) == len(set(gateway.finished)) == 7
    for role, trace_key in ROLE_TRACE.items():
        batches = tested[trace_key]["batches"]
        assert [batch["batch_no"] for batch in batches] == [1, 2, 3]
        assert [row["check_id"] for row in tested["independent_checks"][role]] == [
            check_id for batch in batches for check_id in batch["required_check_ids"]
        ]
    clarification = tested["provider_operation"]["batches"][0]["clarification"]
    if timeout:
        assert clarification["error"] == "REVIEW_CLARIFICATION_UNAVAILABLE"
        assert tested["aggregation"]["status"] == "INCOMPLETE"
        assert not prepared["admitted_for_participant"]
    else:
        assert clarification["accepted_check_ids"] == [CLARITY]
        functional_gate(build_persistence_trace(fixed_spec02, prepared), operation_id=fixed_spec02["operation_id"])


def test_late_reply_from_original_round_cannot_admit_repaired_candidate(fixed_spec02):
    class LateReplyGateway(ClarifyingGateway):
        def __init__(self):
            super().__init__(role=None)
            self.old_reply = None

        def chat_with_trace(self, messages, **kwargs):
            reply = super().chat_with_trace(messages, **kwargs)
            route = kwargs["routing_key"]
            if ":generation:repair:" in route:
                candidate = json.loads(reply.content)
                candidate["Название"] += " · исправленная редакция"
                reply.content = json.dumps(candidate, ensure_ascii=False)
            elif ":challenger:01:" in route:
                dispatch = json.loads(messages[-1]["content"])["review_dispatch"]
                if dispatch["round"] == 2:
                    return self.old_reply
                self.old_reply = reply
            return reply

        def review_response(self, routing, payload, checks):
            if payload["review_dispatch"]["round"] == 1 and ":tester:01:" in routing:
                row = next(row for row in checks if row["check_id"] == AUTHORITY)
                row.update(status="FAIL", reason="Синтетический блокер полномочий.", findings=[{
                    "code": "AUTHORITY_BLOCKER", "severity": "blocking", "requirement_ref": AUTHORITY,
                    "reason": "Ролевой мандат в этой ситуации отсутствует.", "paths": row["evidence_paths"],
                }])
            return super().review_response(routing, payload, checks)

    result = prepare(fixed_spec02, LateReplyGateway())
    assert result["candidate_checksum"] != result["repair"]["original_candidate_checksum"]
    assert result["repair"]["original_tester"]["aggregation"]["status"] == "FAIL"
    assert result["tester"]["aggregation"]["status"] == "INCOMPLETE"
    assert not result["admitted_for_participant"]
    first_batch = result["tester"]["challenger_operation"]["batches"][0]
    call, = first_batch["calls"]
    assert call["review_dispatch"]["round"] == 2
    assert call["review_dispatch"]["candidate_sha256"] == result["candidate_checksum"]
    assert call["review_binding_matches"] is False
    assert {problem["code"] for problem in result["tester"]["aggregation"]["verification_errors"]} == {
        "REVIEW_DISPATCH_MISMATCH",
    }


@pytest.mark.parametrize("field", ["reviewer", "candidate_sha256", "round", "response"])
def test_m7_replays_both_receipts(fixed_spec02, field):
    trace = build_persistence_trace(fixed_spec02, prepare(fixed_spec02, ClarifyingGateway()))
    first, second = trace["tester"]["provider_operation"]["batches"][0]["calls"]
    if field == "response":
        first["response_content"] += " "
    else:
        second["review_dispatch"][field] = "foreign"
    with pytest.raises(ValueError, match="PILOT_PLAN_REVIEW_DISPATCH_MISMATCH"):
        functional_gate(trace, operation_id=fixed_spec02["operation_id"])


def test_both_roles_receive_explicit_response_forms_on_one_call_per_batch(fixed_spec02):
    previous_gateway = ClarifyingGateway(role=None)
    current_gateway = ClarifyingGateway(role=None)
    old = _no_contract(fixed_spec02)
    previous = build_persistence_trace(old, prepare(old, previous_gateway))
    current = build_persistence_trace(fixed_spec02, prepare(fixed_spec02, current_gateway))
    operation_id = fixed_spec02["operation_id"]
    assert len(previous_gateway.calls) == len(current_gateway.calls) == 7
    assert previous["candidate_checksum"] == current["candidate_checksum"]
    for role in ROLE_TRACE:
        _, old_sent, old_payload = next(entry for entry in previous_gateway.calls if f":{role}:" in entry[0])
        _, sent, payload = next(entry for entry in current_gateway.calls if f":{role}:" in entry[0])
        assert old_payload["required_output"]["checks"][0]["findings"]
        assert len(sent) == len(old_sent) + 1
        assert "findings" not in payload["required_output"]["checks"][0]
        forms = payload["required_output"]["findings_by_status"]
        assert set(forms) == {"FAIL", "PASS|NOT_RUN|INDETERMINATE|TECHNICAL_ERROR"}
        assert forms["FAIL"][0]["severity"] == "blocking|non_blocking" and not forms["PASS|NOT_RUN|INDETERMINATE|TECHNICAL_ERROR"]
        assert '"status":"PASS"' in sent[-2]["content"] and '"severity":"non_blocking"' in sent[-2]["content"]
    functional_gate(previous, operation_id=operation_id)
    functional_gate(current, operation_id=operation_id)
