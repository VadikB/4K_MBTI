import json
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from Api import m5_profile_references as references, m5_specialist_policy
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








def test_same_text_inside_one_field_requires_an_explicit_occurrence():
    text = "🛠 abc; abc"
    with pytest.raises(references.ProfileReferenceError):
        references.span(text, "abc")
    assert references.span(text, "abc", 0) == (2, 5)
    assert references.span(text, "abc", 1) == (7, 10)
