"""Exercise the shared gateway budget and validate the selected repair receipt."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.llm.deepseek_gateway import OperationBudget
from Api.m5_situation_review_policy import rule
from Api.m5_specialist_supplements import SupplementReceiptError
from tests import p4k06_fixture as fixture
from tests.spec02_v010_fixture import MUTATIONS


pytestmark = pytest.mark.unit
SERVICE = fixture.generation


class BudgetGateway(fixture.MatrixGateway):
    def __init__(self, number, *answers, transport_attempts=2):
        super().__init__(number, *answers)
        self.budgets = {}
        self.transport_attempts = transport_attempts
        self.dispatched_budgets = []

    def operation_budget(self, operation_id):
        if operation_id not in self.budgets:
            self.budgets[operation_id] = OperationBudget(self.transport_attempts, 60)
        return self.budgets[operation_id]

    def chat_with_trace(self, messages, **options):
        routing = options["routing_key"]
        if ":generation:" in routing:
            budget = options["operation_budget"]
            budget.reserve()
            self.dispatched_budgets.append(budget)
        elif routing.startswith(("m5-work-task:", "m5-work-task-verification:")):
            options["operation_budget"].reserve()
            return SimpleNamespace(content=self.chat(messages, **options), sent={"messages": deepcopy(messages)}, provider={})
        return super().chat_with_trace(messages, **options)


def invalid_json(_candidate):
    return '{"candidate_as":'


def invalid_frame(candidate):
    return {"candidate_as": candidate}


@pytest.mark.parametrize("answers,reasons,final_path", [
    ((invalid_json, invalid_frame), ("PROVIDER_JSON_INVALID", "SUPPLEMENTS_ARRAY_REQUIRED"), "/supplements"),
    ((invalid_frame, invalid_json), ("SUPPLEMENTS_ARRAY_REQUIRED", "PROVIDER_JSON_INVALID"), ""),
    ((invalid_frame, invalid_frame), ("SUPPLEMENTS_ARRAY_REQUIRED", "SUPPLEMENTS_ARRAY_REQUIRED"), "/supplements"),
])
def test_syntax_and_envelope_errors_use_the_same_correction(answers, reasons, final_path):
    gateway = BudgetGateway(1, *answers)
    source = fixture.snapshot(1, gateway, version="1.3")
    with pytest.raises(SupplementReceiptError) as error:
        SERVICE.prepare(source, gateway)
    first, second = gateway.generation_calls
    assert second[0] == first[0] + ":json-retry"
    assert second[2]["technical_correction"]["reason"] == reasons[0]
    assert error.value.reason == reasons[1] and error.value.path == final_path
    assert gateway.dispatched_budgets == [gateway.budgets[first[0]]] * 2
    assert len(gateway.calls) == 0


@pytest.mark.parametrize("expired,reason", [(False, "OPERATION_ATTEMPT_LIMIT"), (True, "OPERATION_DEADLINE_EXCEEDED")])
def test_transport_limit_cannot_be_renewed_by_a_technical_correction(expired, reason):
    def failed_first_reply(candidate):
        if expired:
            gateway.dispatched_budgets[0].deadline = 0
        return invalid_frame(candidate)

    gateway = BudgetGateway(1, failed_first_reply, transport_attempts=2 if expired else 1)
    source = fixture.snapshot(1, gateway, version="1.3")
    with pytest.raises(SupplementReceiptError) as error:
        SERVICE.prepare(source, gateway)
    assert (error.value.reason, error.value.path) == (reason, "/supplements")
    assert len(gateway.generation_calls) == len(gateway.dispatched_budgets) == 1
    assert gateway.dispatched_budgets[0].used == 1
    assert len(gateway.calls) == 0


def test_syntax_error_can_use_the_one_correction_to_recover():
    gateway = BudgetGateway(1, invalid_json, fixture.correct_reply(1))
    source = fixture.snapshot(1, gateway, version="1.3")
    prepared = SERVICE.prepare(source, gateway)
    assert prepared["admitted_for_participant"]
    assert len(gateway.generation_calls) == 2
    correction = gateway.generation_calls[1][2]["technical_correction"]
    assert correction["reason"] == "PROVIDER_JSON_INVALID" and "candidate_as" not in correction


def test_duplicate_json_keys_are_rejected_before_review():
    def duplicate(candidate):
        return json.dumps(fixture.package_reply(candidate))[:-1] + ', "supplements": []}'

    gateway = BudgetGateway(1, duplicate, duplicate)
    source = fixture.snapshot(1, gateway, version="1.3")
    with pytest.raises(SupplementReceiptError, match="DUPLICATE_JSON_KEY"):
        SERVICE.prepare(source, gateway)
    assert len(gateway.generation_calls) == 2 and not gateway.calls


def test_wrong_nested_envelope_can_be_corrected_without_losing_its_receipt():
    correct = fixture.correct_reply(1)
    gateway = BudgetGateway(1, lambda candidate: {"candidate_as": correct(candidate)}, correct)
    source = fixture.snapshot(1, gateway, version="1.3")
    prepared = SERVICE.prepare(source, gateway)
    assert prepared["admitted_for_participant"]
    sent = gateway.generation_calls[1][2]["technical_correction"]
    assert sent["candidate_as"] == gateway.raw_candidate
    assert sent["supplements"] == prepared["situation_supplements"] == correct(gateway.raw_candidate)["supplements"]


@pytest.mark.parametrize("rewrite", [False, True])
@pytest.mark.parametrize("defect", ["deep", "duplicate", "row_object"])
def test_recognizable_as_and_receipt_are_frozen_in_a_malformed_response(rewrite, defect):
    correct = fixture.correct_reply(1)

    def malformed(candidate):
        envelope = correct(candidate)
        if defect == "deep":
            for _ in range(5):
                envelope = {"candidate_as": envelope, "supplements": []}
            return envelope
        if defect == "duplicate":
            return json.dumps(envelope, ensure_ascii=False)[:-1] + ', "supplements": []}'
        return {**envelope, "supplements": envelope["supplements"][0]}

    def corrected(candidate):
        if rewrite:
            candidate["Название"] = "Новая задача"
        return correct(candidate)

    gateway = BudgetGateway(1, malformed, corrected)
    source = fixture.snapshot(1, gateway, version="1.3")
    if rewrite:
        with pytest.raises(SupplementReceiptError, match="TECHNICAL_CORRECTION_CHANGED_AS"):
            SERVICE.prepare(source, gateway)
        assert not gateway.calls
    else:
        assert SERVICE.prepare(source, gateway)["admitted_for_participant"]
    correction = gateway.generation_calls[1][2]["technical_correction"]
    assert correction["candidate_as"] == gateway.raw_candidate
    assert correction["supplements"] == correct(gateway.raw_candidate)["supplements"]


def test_recover_both_material_marker_and_source_key_in_one_attempt():
    def malformed(candidate):
        row = fixture.supplement(9, source_key="type", material_quote=f"{fixture.MARKER}\n\n{fixture.FACT_09}")
        return fixture.package_reply(candidate, row)

    gateway = BudgetGateway(9, malformed, fixture.correct_reply(9))
    source = fixture.snapshot(9, gateway, version="1.3")
    prepared = SERVICE.prepare(source, gateway)
    assert prepared["admitted_for_participant"]
    assert gateway.dispatched_budgets[0] is gateway.dispatched_budgets[1]
    assert prepared["situation_supplements"] == fixture.correct_reply(9)(gateway.raw_candidate)["supplements"]
    assert "независимые нарушения" in gateway.generation_calls[1][2]["technical_correction"]["validation_scope"]


def set_material(candidate, material_id, update):
    material = next(row for row in candidate["Материалы"] if row["MaterialID"] == material_id)
    material["Текст"] = update(material["Текст"])


def training(key, quote):
    return {"key": key, "label": "Параметр рабочего примера", "material_id": "M01",
            "quote": quote, "source": {"kind": "training_condition"}}


FIRST_CONDITION = training("working_window", "В учебном примере окно проверки — пять дней.")
SECOND_CONDITION = training("working_size", "В учебном примере в выборке десять строк.")


@pytest.mark.parametrize("mutation,reason,path", [
    (None, None, None),
    ("candidate", "TECHNICAL_CORRECTION_CHANGED_AS", "/candidate_as"),
    ("other-row", "TECHNICAL_CORRECTION_CHANGED_VALID_ROW", "/supplements/1"),
    ("source-kind", "TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND", "/supplements/0/source/kind"),
    ("drop-row", "TECHNICAL_CORRECTION_CHANGED_ROW_COUNT", "/supplements"),
])
def test_reference_correction_freezes_the_raw_as_and_existing_valid_supplements(mutation, reason, path):
    def reply(candidate, *, initial):
        fixed = deepcopy(FIRST_CONDITION)
        set_material(candidate, "M01", lambda text: f"{text}\n{fixed['quote']}")
        if initial:
            return fixture.package_reply(candidate, fixture.supplement(1, source_key="type"), fixed)
        row = fixture.supplement(1)
        if mutation == "candidate":
            candidate["Название"] = "Другая задача"
        elif mutation == "other-row":
            fixed["label"] = "Другое название"
        elif mutation == "source-kind":
            row["source"] = {"kind": "training_condition"}
        elif mutation == "drop-row":
            return fixture.package_reply(candidate, fixed)
        return fixture.package_reply(candidate, row, fixed)

    gateway = BudgetGateway(1, lambda candidate: reply(candidate, initial=True),
                            lambda candidate: reply(candidate, initial=False))
    source = fixture.snapshot(1, gateway, version="1.3")
    if reason is None:
        result = SERVICE.prepare(source, gateway)
        assert result["admitted_for_participant"]
        assert result["situation_supplements"] == [fixture.supplement(1), FIRST_CONDITION]
        assert result["generation_operation"]["parse_failures"][0]["path"] == "/supplements/0/source/kind"
    else:
        with pytest.raises(SupplementReceiptError) as error:
            SERVICE.prepare(source, gateway)
        assert (error.value.reason, error.value.path) == (reason, path)
        assert len(gateway.calls) == 0
    initial = reply(deepcopy(gateway.raw_candidate), initial=True)
    correction = gateway.generation_calls[1][2]["technical_correction"]
    assert correction["candidate_as"] == initial["candidate_as"]
    assert correction["candidate_as_checksum"] == SERVICE.checksum(initial["candidate_as"])
    assert correction["supplements"] == initial["supplements"]
    assert correction["bound_material"]["Текст"] == fixture.SECOND_PERSON_01


def repair_first(candidate):
    _, material, original, changed = MUTATIONS["object"]
    set_material(candidate, material, lambda text: text.replace(original, changed))
    set_material(candidate, "M01", lambda text: f"{text}\n{FIRST_CONDITION['quote']}\n{SECOND_CONDITION['quote']}")
    return fixture.package_reply(candidate, FIRST_CONDITION, SECOND_CONDITION)


def repair_reply(candidate, mode):
    updated = {**FIRST_CONDITION, "quote": "В учебном примере окно проверки — четыре дня."}
    set_material(candidate, "M01", lambda text: f"{text}\n{updated['quote']}\n{SECOND_CONDITION['quote']}")
    if mode == "stale":
        return fixture.package_reply(candidate, FIRST_CONDITION, SECOND_CONDITION)
    if mode == "missing":
        return fixture.package_reply(candidate, updated)
    if mode == "repurposed":
        set_material(candidate, "M01", lambda text: f"{text}\n{FIRST_CONDITION['quote']}")
    if mode == "server-failure":
        candidate["IndicatorObservability"][0]["Форма проявления"] = ""
    return fixture.package_reply(candidate, SECOND_CONDITION, updated)


class RepairReviewGateway(BudgetGateway):
    def review_response(self, routing, request, checks):
        response = super().review_response(routing, request, checks)
        if request["review_dispatch"]["reviewer"] == "challenger":
            raw = json.loads(response.content)
            for check in raw["checks"]:
                if check["check_id"] == MUTATIONS["object"][0] and check["status"] == "FAIL":
                    check.update(status="PASS", reason="Наблюдаемость рабочего действия сохранена.", findings=[])
            response.content = json.dumps(raw, ensure_ascii=False)
        return response


@pytest.mark.parametrize("mode", ["standard", "advisory"])
@pytest.mark.parametrize("scenario", ["updated", "stale", "missing", "repurposed", "invalid", "server-failure"])
def test_repair_rebinds_new_quotes_or_applies_existing_admission_to_the_original(mode, scenario):
    repair = invalid_json if scenario == "invalid" else lambda candidate: repair_reply(candidate, scenario)
    gateway = RepairReviewGateway(2, repair_first, repair, repair)
    gateway.mutation = "object"
    source = fixture.snapshot(2, gateway, version="1.3")
    observed = []
    prepared = SERVICE.prepare(source, gateway, admission_rule=rule(mode), observe_supplements=observed.append)
    first, request = [call[2] for call in gateway.generation_calls[:2]]
    shape = {"required_top_level_fields_exact", "required_candidate_as_fields_exact"}
    assert {key: first["requirements"][key] for key in shape} == {key: request["requirements"][key] for key in shape}
    for _, messages, payload in gateway.generation_calls[:2]:
        declared = next(json.loads(message["content"]) for message in messages
                        if message["role"] == "system" and message["content"].startswith("{"))
        assert declared["required_top_level_fields_exact"] == payload["requirements"]["required_top_level_fields_exact"]
        assert list(declared["candidate_as"]["fields"]) == payload["requirements"]["required_candidate_as_fields_exact"]
        assert declared["supplements"] == {"type": "array"}
    assert request["previous_supplements"] == [FIRST_CONDITION, SECOND_CONDITION]
    assert ":generation:repair:" in gateway.generation_calls[1][0]
    checked = prepared["repair"]
    assert checked["original_tester"]["review_statuses"] == {"tester": "FAIL", "challenger": "PASS"}
    if scenario == "updated":
        expected = repair(deepcopy(gateway.raw_candidate))["supplements"]
        assert len(gateway.generation_calls) == 2
        assert checked["outcome"] == "PASS"
        assert prepared["admitted_for_participant"]
        assert prepared["candidate_checksum"] != checked["original_candidate_checksum"]
        assert prepared["situation_supplements"] == expected
        assert observed == [[FIRST_CONDITION, SECOND_CONDITION], expected]
        trace = SERVICE.build_persistence_trace(source, prepared)
        assert trace["situation_supplements"] == expected
        functional_gate(trace, operation_id=source["operation_id"], evidence_scope=source["refs"]["profile_evidence_scope"])
    else:
        assert len(gateway.generation_calls) == (2 if scenario == "server-failure" else 3)
        assert checked["outcome"] == "INVALID_REPAIR_RESPONSE"
        assert prepared["candidate_checksum"] == checked["original_candidate_checksum"]
        assert prepared["tester"] == checked["original_tester"]
        assert prepared["situation_supplements"] == checked["original_situation_supplements"] == [FIRST_CONDITION, SECOND_CONDITION]
        assert observed == [[FIRST_CONDITION, SECOND_CONDITION]]
        assert prepared["admission_decision"]["actual"] == ({"admitted": True, "reason": "ADVISORY_REVIEW"} if mode == "advisory"
            else {"admitted": False, "reason": "STANDARD_REVIEW_BLOCKED"})
        if scenario == "server-failure":
            assert checked["invalid_reason"] == "SERVER_CHECK_FAILED"
            assert checked["repaired_deterministic_validation"]["status"] == "FAIL"
            assert checked["repaired_candidate_checksum"] != prepared["candidate_checksum"]
        else:
            required_reason = {"stale": "MATERIAL_QUOTE_NOT_VERBATIM", "missing": "REPAIR_REMOVED_PRESENT_FACT",
                               "repurposed": "REPAIR_REASSIGNED_PRESENT_FACT", "invalid": "PROVIDER_JSON_INVALID"}[scenario]
            calls = checked["repair_generation_operation"]["parse_failures"]
            assert [row["reason"] for row in calls] == [required_reason, required_reason]
            if scenario == "missing":
                correction = gateway.generation_calls[2][2]["technical_correction"]
                assert correction["path"] == "/previous_supplements/1/key"
                assert SECOND_CONDITION["quote"] in correction["bound_material"]["Текст"]
                assert correction["restore_missing_keys"] == [SECOND_CONDITION["key"]]
        dispatched = [call[2]["review_dispatch"] for call in gateway.calls if "review_dispatch" in call[2]]
        assert {record["round"] for record in dispatched} == {1}
        if mode == "advisory":
            trace = SERVICE.build_persistence_trace(source, prepared)
            assert trace["situation_supplements"] == [FIRST_CONDITION, SECOND_CONDITION]
            functional_gate(trace, operation_id=source["operation_id"], evidence_scope=source["refs"]["profile_evidence_scope"])


@pytest.mark.parametrize("mode", ["standard", "advisory"])
def test_server_validation_failure_blocks_both_modes_after_invalid_repair(mode):
    def malformed_observability(candidate):
        candidate["IndicatorObservability"][0]["Форма проявления"] = ""
        return fixture.package_reply(candidate)

    gateway = BudgetGateway(2, malformed_observability, invalid_json, invalid_json)
    source = fixture.snapshot(2, gateway, version="1.3")
    prepared = SERVICE.prepare(source, gateway, admission_rule=rule(mode))
    assert prepared["admission_decision"]["actual"] == {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
    assert prepared["admission_decision"]["server_failures"]
    assert prepared["compiled_case"] is None
    assert prepared["repair"]["outcome"] == "INVALID_REPAIR_RESPONSE"
    assert prepared["repair"]["original_candidate_checksum"] == prepared["candidate_checksum"]
    assert len(gateway.generation_calls) == 3
