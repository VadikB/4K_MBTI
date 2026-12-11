import json
from copy import deepcopy

import pytest

from Api import m5_specialist_policy
from Api.m5_battery_contract import load_scenario
from tests.spec02_v010_fixture import CASE_ID
from tests.spec02_v010_profiles import PROFILES


pytestmark = pytest.mark.unit
BANK = m5_specialist_policy.ROOT / "assessment_definitions/cases/competencies_4k"
SCENARIO = BANK / "functional-personalization-runtime/1.11.1"
WORK = "Веду сделки и заношу спецификации покупателей в карточки CRM."
COMPARE = "По спецификации и прайсу при выборе шаблона и сборки из CRM проверяю стоимость каждой заготовки."
RECOMMEND = "Рекомендовал менеджеру сборку из CRM, потому что она давала актуальную цену по заявке."
AUTHORITY = "Вправе изучать спецификации, предлагать проверку и условия и рекомендовать вариант."
OWNER = "Цену утверждает коммерческий директор, срок и внешнее обязательство подтверждает менеджер сделки."
NEGATIVE = "Решения между шаблоном и сборкой принимает другой сотрудник. Я лично варианты не сопоставляю."
PROGRAM = {"code": "specialist_pilot", "version": "2.2"}
CATALOG = {"id": "specialist-pilot", "version": "1.4.6", "package_version": "0.10-pilot.1"}


def sources(*, decision=COMPARE, limits=AUTHORITY):
    return {
        "user_context": {"regular_tasks": [WORK, "", WORK],
                         "decision_situations": [decision, RECOMMEND],
                         "constraints_and_interactions": [limits, OWNER]},
        "organization_context": {"activity_description": "Каталог коммерческих услуг"},
    }


def proof(path, quote):
    return {"field": path.split("/")[1], "path": path, "quote": quote}


def case_design(case_id=CASE_ID):
    case = next(row for row in json.loads((BANK / "functional-personalization/0.10/case-package.json").read_bytes())["cases"]
                if row["case_id"] == case_id)
    return load_scenario(case, SCENARIO)


@pytest.fixture
def policy():
    return m5_specialist_policy.load(m5_specialist_policy.binding_ref(PROGRAM, CATALOG, version="1.1"))


def candidates(*, comparison=COMPARE, comparison_path="user_context/decision_situations/0", contradiction=False,
               authority=True):
    return {
        "work": {"object": [proof("user_context/regular_tasks/2", "спецификации покупателей")],
                 "personal_comparison": [proof(comparison_path, comparison)],
                 "comparison_inputs": [proof("user_context/decision_situations/0", "спецификации и прайсу")]
                 if comparison == COMPARE else [],
                 "contradiction": [proof("user_context/decision_situations/0", comparison)] if contradiction else []},
        "decision": {"recommendation": [proof("user_context/decision_situations/1", RECOMMEND)],
                     "contradiction": []},
        "authority": {"recommendation_authority": [proof("user_context/constraints_and_interactions/0", AUTHORITY)]
                      if authority else [],
                      "decision_owner": [proof("user_context/constraints_and_interactions/1", OWNER)],
                      "contradiction": []},
    }


class Gateway:
    def __init__(self, evidence, *, personal_comparison=True, owner=True, work_task="selected"):
        self.evidence = evidence
        self.personal_comparison = personal_comparison
        self.owner = owner
        self.work_task = work_task
        self.calls = []

    def chat(self, messages, *, routing_key, **_):
        request = json.loads(messages[-1]["content"])
        self.calls.append((routing_key, request))
        if routing_key.startswith("m5-specialist-profile-evidence:"):
            return json.dumps({"cases": {CASE_ID: self.evidence}})
        if routing_key.startswith("m5-specialist-profile-verification:"):
            checks = {criterion: {key: bool(proofs) for key, proofs in parts.items()}
                      for criterion, parts in self.evidence.items()}
            checks["work"]["personal_comparison"] = self.personal_comparison
            checks["authority"]["decision_owner"] = self.owner
            return json.dumps({"cases": {CASE_ID: {"same_example": True, "criteria": checks}}})
        if self.work_task != "selected":
            return json.dumps({"status": self.work_task, "task": None})
        return json.dumps({
            "status": "selected",
            "task": {
                "object": "спецификации покупателей", "object_source": "карточки CRM", "stage": "подготовка расчёта",
                "participant_action": "сопоставляю способы подготовки", "authority": AUTHORITY,
                "result": "расчёт", "recipient": "менеджер сделки", "decision_owners": OWNER,
                "evidence": {"object": {"path": "user_context/regular_tasks/2", "quote": "спецификации покупателей"},
                             "authority": {"path": "user_context/constraints_and_interactions/0", "quote": AUTHORITY}},
            },
        })






















def test_policy_is_scoped_to_new_binding_and_detects_ref_tampering(policy):
    assert policy["ref"]["version"] == "1.1"
    assert m5_specialist_policy.binding_ref({"code": "specialist_pilot", "version": "2.1"}, {}) is None
    with pytest.raises(ValueError, match="POLICY_INVALID"):
        m5_specialist_policy.load({**policy["ref"], "checksum": "different"})
