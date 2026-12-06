import json
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from Api import m5_battery_profile as battery, m5_profile_references as references, m5_specialist_policy
from Api.llm.deepseek_gateway import OperationBudget
from tests.unit.test_m5_specialist_profile import CATALOG, PROGRAM, case_design


pytestmark = pytest.mark.unit
SPEC02 = "CASE.SPEC.02"
SPEC09 = "CASE.SPEC.09"
SHORT = "При повторяющихся увольнениях техников в подразделении"
LONG = SHORT + " я сам сравниваю наставничество и стабильные смены по графикам."
AUTHORITY = "Вправе анализировать данные, предлагать пробу и рекомендовать условия. Бюджет утверждает руководитель."
DECISION = "Рекомендовал руководителю стабильные смены с проверкой увольнений за первые 90 дней."
SCOPE = references.preparation_scope(47, "reconstruction-47", {"id": "assessment_personalized_profiles:37",
    "version": "1", "checksum": "a" * 64})
PROFILE = {"user_context": {"regular_tasks": ["🛠 " + LONG, "Другой пример. " + LONG],
                            "decision_situations": DECISION, "constraints_and_interactions": AUTHORITY}}
TASK = {"object": "Ранняя текучесть техников", "object_source": "Сводки увольнений и графики подразделения",
        "stage": "Выбор меры снижения текучести", "participant_action": "Сравнить наставничество и стабильные смены",
        "authority": "Предложить проверку и условия", "result": "Обоснованная рекомендация по сменам",
        "recipient": "Руководитель подразделения", "decision_owners": "Решение и бюджет утверждает руководитель"}


def load_policy(version="1.2"):
    return m5_specialist_policy.load(m5_specialist_policy.binding_ref(PROGRAM, CATALOG, version=version))


def proof(path, quote):
    return {"field": path.split("/")[1], "path": path, "quote": quote}


def spec02_proofs():
    return {"work": {"object": [proof("user_context/regular_tasks/0", SHORT),
                                proof("user_context/regular_tasks/1", SHORT)],
                     "personal_comparison": [proof("user_context/regular_tasks/0", LONG)],
                     "comparison_inputs": [proof("user_context/regular_tasks/0", "по графикам")],
                     "contradiction": []},
            "decision": {"recommendation": [proof("user_context/decision_situations", DECISION)], "contradiction": []},
            "authority": {"recommendation_authority": [proof("user_context/constraints_and_interactions", AUTHORITY)],
                          "decision_owner": [proof("user_context/constraints_and_interactions", "Бюджет утверждает руководитель.")],
                          "contradiction": []}}


class Gateway:
    def __init__(self, *, selection=None, retry="valid", invalid_first=False, semantic=None,
                 extraction=None, initial_verdict=None, attempts=2):
        self.budget = OperationBudget(attempts, 60)
        self.calls = []
        self.selection = selection or TASK
        self.retry = retry
        self.invalid_first = invalid_first
        self.semantic = semantic or {}
        self.extraction = extraction or spec02_proofs()
        self.initial_verdict = initial_verdict or {}
        self.ids = {}

    def operation_budget(self, key):
        assert key == "m5-work-task:" + SCOPE["operation_id"]
        return self.budget

    def chat_with_trace(self, messages, *, operation_budget, **kwargs):
        assert operation_budget is self.budget
        operation_budget.reserve()
        return SimpleNamespace(content=self.chat(messages, **kwargs))

    def chat(self, messages, *, routing_key, **kwargs):
        request = json.loads(messages[-1]["content"])
        self.calls.append((routing_key, request))
        if routing_key.startswith("m5-specialist-profile-evidence:"):
            response = {"cases": dict.fromkeys(request["cases"], self.extraction)}
        elif routing_key.startswith("m5-specialist-profile-verification:"):
            response = {"cases": {key: {"same_example": self.initial_verdict.get("same_example", True),
                "criteria": {criterion: {part: self.initial_verdict.get((criterion, part),
                    self.initial_verdict.get(part, list(range(len(evidence)))))
                    for part, evidence in groups.items()} for criterion, groups in proof.items()}}
                    for key, proof in request["evidence"].items()}}
        elif routing_key.endswith(":reference-retry"):
            assert request["task"] == self.selection and request["invalid_evidence_fields"] == ["object"]
            response = {"evidence": {"object": self.ids["object"] if self.retry == "valid" else "unknown"}}
        elif routing_key.startswith("m5-work-task:"):
            self.ids = {field: next(iter(rows)) for field, rows in request["allowed_evidence"].items()}
            object_id = "unknown" if self.invalid_first else self.ids["object"]
            return json.dumps({"status": "selected", "task": {**self.selection,
                "evidence": {**self.ids, "object": object_id}}}, ensure_ascii=False)
        else:
            assert routing_key.startswith("m5-work-task-verification:")
            response = {"checks": {key: self.semantic.get(key, "supported") for key in request["criteria"]}}
        return json.dumps(response, ensure_ascii=False)


def review(gateway=None, *, case=SPEC02, profile=PROFILE):
    return battery.review(profile, [case_design(case)], gateway or Gateway(), operation_id=SCOPE["operation_id"],
                          policy=load_policy(), evidence_scope=SCOPE)[case]


def test_reconstructed_47_and_exact_unicode_reference():
    legacy = {"candidate_evidence": spec02_proofs()}
    with pytest.raises(ValueError, match="M5_BATTERY_WORK_TASK_EVIDENCE_INVALID"):
        battery._bind_work_task(legacy, {}, PROFILE, {"status": "selected", "task": {**TASK, "evidence": {
            "object": {"path": "user_context/regular_tasks/0", "quote": LONG},
            "authority": {"path": "user_context/constraints_and_interactions", "quote": AUTHORITY},
        }}}, specialist_policy=load_policy("1.1"))
    gate = Gateway()
    fit = review(gate)
    assert fit["status"] == "applicable"
    selected = fit["work_task_review"]["task"]["evidence"]["object"]
    address = selected["reference"]
    schema = json.loads(Path("docs/evc/tasks/p4k-03/references.schema.json").read_bytes())["$defs"]
    assert set(address) == set(schema["preparation"]["required"])
    assert set(address["source"]) == set(schema["source"]["required"])
    assert set(address["fragment"]) == set(schema["fragment"]["required"])
    assert address["fragment"] == {"field": "/user_context/regular_tasks/0", "start": 2, "end": 2 + len(SHORT)}
    assert references.resolve(PROFILE, address, SCOPE) == selected["quote"] == SHORT
    assert battery.verified_receipt(PROFILE, case_design(), fit, policy=load_policy(), evidence_scope=SCOPE) == fit
    stored = json.loads(json.dumps(fit, sort_keys=True))
    assert battery.verified_receipt(PROFILE, case_design(), stored, policy=load_policy(), evidence_scope=SCOPE) == fit
    available = gate.calls[-2][1]["allowed_evidence"]["object"]
    assert len(available) == 2 and list(available) == [key for key, value in fit["profile_evidence"].items()
                                                    if value["component"] == "object"]
    assert {row["quote"] for row in available.values()} == {SHORT}
    assert {row["fragment"]["field"] for row in available.values()} == {
        "/user_context/regular_tasks/0", "/user_context/regular_tasks/1"}
    assert address != fit["profile_evidence"][list(available)[1]]["reference"]


@pytest.mark.parametrize("mutation", ["assignment", "operation", "id", "version", "sha256", "character", "bounds", "float", "offset"])
def test_foreign_and_malformed_references_fail(mutation):
    fit = review()
    stored = fit["work_task_review"]["task"]["evidence"]["object"]["reference"]
    reference = deepcopy(stored)
    if mutation == "assignment":
        reference["assignment_id"] += 1
    elif mutation == "operation":
        reference["operation_id"] += "-second"
    elif mutation in {"id", "version", "sha256"}:
        reference["source"][mutation] = "0" * 64
    elif mutation == "character":
        reference["kind"] = "assessment"
        reference["source"].update(kind="as_material", id="F01")
    elif mutation == "bounds":
        reference["fragment"]["end"] += 1000
    elif mutation == "float":
        reference["fragment"]["start"] = 2.0
    else:
        reference["fragment"]["end"] = reference["fragment"]["start"]
    with pytest.raises(references.ProfileReferenceError):
        references.resolve(PROFILE, reference, SCOPE)
    wrong_scope = {**SCOPE, "operation_id": "other-operation"}
    with pytest.raises(ValueError):
        battery.verified_receipt(PROFILE, case_design(), fit, policy=load_policy(), evidence_scope=wrong_scope)


def test_same_text_inside_one_field_requires_an_explicit_occurrence():
    text = "🛠 abc; abc"
    with pytest.raises(references.ProfileReferenceError):
        references.span(text, "abc")
    assert references.span(text, "abc", 0) == (2, 5)
    assert references.span(text, "abc", 1) == (7, 10)


def test_initial_review_rejects_another_operation_before_any_model_call():
    gate = Gateway()
    with pytest.raises(references.ProfileReferenceError):
        battery.review(PROFILE, [case_design()], gate, operation_id="another-operation", policy=load_policy(),
                       evidence_scope=SCOPE)
    assert gate.calls == []


@pytest.mark.parametrize("where", ["registry", "task"])
@pytest.mark.parametrize("malformed", ["schema_bool", "offset_float", "assignment_bool"])
def test_replay_validates_original_references_before_dictionary_comparison(where, malformed):
    fit = review()
    proof = (next(iter(fit["profile_evidence"].values())) if where == "registry"
             else fit["work_task_review"]["task"]["evidence"]["object"])
    reference = proof["reference"]
    if malformed == "schema_bool":
        reference["schema_version"] = True
    elif malformed == "offset_float":
        reference["fragment"]["start"] = float(reference["fragment"]["start"])
    else:
        reference["assignment_id"] = True
    with pytest.raises(references.ProfileReferenceError):
        battery.verified_receipt(PROFILE, case_design(), fit, policy=load_policy(), evidence_scope=SCOPE)


def test_wrong_id_repairs_only_the_reference_under_the_same_budget():
    gateway = Gateway(invalid_first=True)
    fit = review(gateway)
    assert fit["status"] == "applicable" and gateway.budget.used == 2
    task = fit["work_task_review"]["task"]
    assert {key: task[key] for key in TASK} == TASK
    verification = gateway.calls[-1][1]
    assert verification["task"] == task
    assert verification["source_context"]["confirmed_answers"]["user_context/constraints_and_interactions"] == AUTHORITY


@pytest.mark.parametrize(("attempts", "retry", "error"), [(1, "valid", "OPERATION_ATTEMPT_LIMIT"),
                                                        (2, "invalid", "M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")])
def test_exhausted_reference_repair_is_technical(attempts, retry, error):
    gateway = Gateway(attempts=attempts, invalid_first=True, retry=retry)
    with pytest.raises(ValueError, match=error) as failure:
        review(gateway)
    assert failure.value.m5_preparation_stage == "18/work_task"
    assert gateway.budget.used == attempts
    assert not any(key.startswith("m5-work-task-verification:") for key, _ in gateway.calls)


def test_valid_reference_cannot_authorize_approving_a_budget():
    gateway = Gateway(selection={**TASK, "participant_action": "Самостоятельно утвердить бюджет"},
                      semantic={"decision_owner": "contradicted"})
    fit = review(gateway)
    assert fit["status"] == "incompatible" and fit["issues"][0]["component"] == "decision_owner"
    assert fit["work_task_review"]["task"] is None
    assert fit["work_task_reference_selection"]["task"]["evidence"] == gateway.ids
    assert battery.verified_receipt(PROFILE, case_design(), fit, policy=load_policy(), evidence_scope=SCOPE) == fit
    assert gateway.budget.used == 1
    if target := os.getenv("P4K05_EVIDENCE"):
        receipt = {"status": fit["status"], "issues": fit["issues"], "rejected_task": gateway.calls[-1][1]["task"],
                   "checks": fit["work_task_semantic_review"]["checks"], "passed_to_generator": False}
        (Path(target) / "valid-reference-rejected.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.mark.parametrize(("opinion", "expected"), [("unspecified", "clarification_required"),
                                                  ("contradicted", "incompatible")])
def test_work_task_meaning_is_checked_independently(opinion, expected):
    fit = review(Gateway(semantic={"verification_and_conditions": opinion}))
    assert fit["status"] == expected and fit["issues"][0]["component"] == "verification_and_conditions"


def test_context_keeps_negation_and_foreign_action_with_repeated_phrase():
    profile = deepcopy(PROFILE)
    profile["user_context"]["regular_tasks"][1] = "Коллега сравнивает варианты. Я этого не делаю. " + SHORT
    gateway = Gateway(initial_verdict={"object": [0]}, semantic={"same_example": "unspecified"})
    fit = review(gateway, profile=profile)
    verify = gateway.calls[-1][1]
    assert "Я этого не делаю" in verify["source_context"]["confirmed_answers"]["user_context/regular_tasks/1"]
    assert verify["task"]["evidence"]["object"]["reference"]["fragment"]["field"].endswith("/0")
    unsupported, = [entry for entry in fit["profile_evidence"].values() if not entry["verified"]]
    assert unsupported["reference"]["fragment"]["field"].endswith("/1")
    assert fit["status"] == "clarification_required"


def test_unknown_review_fragment_index_never_authorizes_a_work_task():
    gateway = Gateway(initial_verdict={"object": [2]})
    with pytest.raises(ValueError, match="M5_BATTERY_PROFILE_REVIEW_INVALID"):
        review(gateway)
    assert not any(key.startswith("m5-work-task:") for key, _ in gateway.calls)


def test_spec09_recommendation_is_enough_and_job_title_alone_is_not():
    profile = {"user_context": {"position_or_status": "Специалист", "regular_tasks": "Проверяю пробный расчёт будущего коллеги.",
        "constraints_and_interactions": "Рекомендую руководителю кандидата. Руководитель сам решает вопрос найма."}}
    work = proof("user_context/regular_tasks", profile["user_context"]["regular_tasks"])
    authority = proof("user_context/constraints_and_interactions", profile["user_context"]["constraints_and_interactions"])
    evidence = {"work": {"object": [work], "selection_contribution": [work], "contradiction": []},
                "authority": {"recommendation_authority": [authority], "decision_owner": [authority], "contradiction": []}}
    fit = review(Gateway(extraction=evidence), case=SPEC09, profile=profile)
    assert fit["status"] == "applicable" and "work_task_review" not in fit
    assert fit["profile_evidence"] and battery.verified_receipt(profile, case_design(SPEC09), fit,
                                                               policy=load_policy(), evidence_scope=SCOPE) == fit
    only_title = review(case=SPEC09, profile={"user_context": {"position_or_status": "Руководитель кадров"}})
    assert only_title["status"] == "clarification_required" and not only_title["profile_evidence"]
    missing_owner = review(Gateway(extraction=evidence, initial_verdict={"decision_owner": []}),
                           case=SPEC09, profile=profile)
    assert missing_owner["status"] == "clarification_required"
    evidence["authority"]["contradiction"] = [authority]
    forbidden = review(Gateway(extraction=evidence, initial_verdict={"decision_owner": [], ("authority", "contradiction"): [0]}),
                       case=SPEC09, profile=profile)
    assert forbidden["status"] == "incompatible"
