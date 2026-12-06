import json
from copy import deepcopy

import pytest

from Api import m5_specialist_policy
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_profile import review, verified_receipt
from tests.spec02_v010_fixture import CASE_ID, WorkTaskGateway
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


def run(profile, gateway, policy):
    return review(profile, [case_design()], gateway, operation_id="synthetic", policy=policy,
                  provider_ref={"version": "1.0.0", "checksum": "fixture", "model": "controlled"})[CASE_ID]


def test_equivalent_comparison_in_second_answer_and_repeated_list_item_have_exact_provenance(policy):
    profile = sources()
    gateway = Gateway(candidates())
    fit = run(profile, gateway, policy)
    assert fit["status"] == "applicable"
    assert fit["stage"] == "18/work_task"
    assert {key: row["status"] for key, row in fit["evidence"].items()} == {
        "work": "supported", "decision": "supported", "authority": "supported",
    }
    extraction, verification, selection = (value for _, value in gateway.calls)
    actual = {row["path"]: row for row in extraction["profile"]}
    assert actual["user_context/regular_tasks/0"]["text"] == actual["user_context/regular_tasks/2"]["text"] == WORK
    assert actual["user_context/decision_situations/0"]["text"] == COMPARE
    assert "user_context/regular_tasks/1" not in actual
    assert all(path.startswith("user_context/") for path in actual)
    assert set(verification) == {"evidence", "cases", "source_context"}
    assert verification["evidence"][CASE_ID]["work"]["personal_comparison"] == [
        proof("user_context/decision_situations/0", COMPARE),
    ]
    assert verification["source_context"]["user_context/decision_situations"] == [COMPARE, RECOMMEND]
    assert "user_context/regular_tasks/2" in selection["allowed_evidence_paths"]["object"]
    assert verified_receipt(profile, case_design(), fit, policy=policy) == fit
    stale = deepcopy(profile)
    stale["user_context"]["regular_tasks"][0] = "Другая запись"
    with pytest.raises(ValueError, match="REVIEW_SOURCE_MISMATCH"):
        verified_receipt(stale, case_design(), fit, policy=policy)


def test_authentic_unrelated_excerpt_does_not_prove_personal_comparison(policy):
    profile = sources()
    evidence = candidates()
    evidence["work"]["personal_comparison"] = [proof("user_context/regular_tasks/0", WORK)]
    gateway = Gateway(evidence, personal_comparison=False)
    fit = run(profile, gateway, policy)
    assert (fit["status"], fit["stage"], fit["criterion"]) == ("clarification_required", "18/profile_fit", "work")
    assert fit["evidence"]["decision"]["status"] == fit["evidence"]["authority"]["status"] == "supported"
    assert len(gateway.calls) == 2
    assert WORK not in fit["issues"][0]["label"]


def test_same_excerpt_is_verified_with_the_original_positive_or_negative_answer(policy):
    excerpt = "я сопоставляю два предложения по цене"
    positive = f"При оценке спецификаций {excerpt}."
    negative = f"Неверно было бы сказать, что {excerpt}. В действительности сравнивает клиент."
    evidence = candidates(comparison=excerpt)
    evidence["work"]["comparison_inputs"] = [proof("user_context/decision_situations/0", "по цене")]

    class ContextGateway(Gateway):
        def chat(self, messages, *, routing_key, **kwargs):
            if routing_key.startswith("m5-specialist-profile-verification:"):
                context = json.loads(messages[-1]["content"])["source_context"]
                self.personal_comparison = context["user_context/decision_situations"][0] == positive
            return super().chat(messages, routing_key=routing_key, **kwargs)

    affirmative, denial = ContextGateway(evidence), ContextGateway(evidence)
    fit_yes = run(sources(decision=positive), affirmative, policy)
    fit_no = run(sources(decision=negative), denial, policy)
    assert (fit_yes["status"], fit_yes["evidence"]["work"]["status"]) == ("applicable", "supported")
    assert (fit_no["status"], fit_no["evidence"]["work"]["status"]) == ("clarification_required", "unspecified")
    assert len(denial.calls) == 2
    verification_yes, verification_no = affirmative.calls[1][1], denial.calls[1][1]
    assert verification_yes["evidence"] == verification_no["evidence"]
    assert verification_yes["source_context"]["user_context/decision_situations"] == [positive, RECOMMEND]
    assert verification_no["source_context"]["user_context/decision_situations"] == [negative, RECOMMEND]
    assert verified_receipt(sources(decision=negative), case_design(), fit_no, policy=policy) == fit_no

    archive = m5_specialist_policy.load(m5_specialist_policy.binding_ref(PROGRAM, CATALOG, version="1.0"))
    archived_yes, archived_no = Gateway(evidence), Gateway(evidence)
    run(sources(decision=positive), archived_yes, archive)
    archived_fit = run(sources(decision=negative), archived_no, archive)
    assert archived_yes.calls[1][1] == archived_no.calls[1][1]
    assert verified_receipt(sources(decision=negative), case_design(), archived_fit, policy=archive) == archived_fit


def test_work_task_context_binds_the_object_but_cannot_supply_authority(policy):
    profile = sources()
    object_name = "заявки на монтаж подъёмных платформ"
    context_path = "organization_context/activity_description"
    profile["organization_context"].update(activity_description=f"Подразделение принимает {object_name}.",
                                           general_rules="Внутренний регламент")
    profile["role_profile"] = {"card": {"work_objects": ["Карточки заявок"],
                                        "independent_authority": ["Подписывает договор"]}}

    class ContextualObjectGateway(Gateway):
        def chat(self, messages, *, routing_key, **kwargs):
            response = super().chat(messages, routing_key=routing_key, **kwargs)
            if routing_key.startswith("m5-work-task:"):
                selection = json.loads(response)
                selection["task"]["object"] = object_name
                selection["task"]["evidence"]["object"] = {"path": context_path, "quote": object_name}
                return json.dumps(selection)
            return response

    gateway = ContextualObjectGateway(candidates())
    fit = run(profile, gateway, policy)
    assert fit["work_task_review"]["task"]["object"] == object_name
    selection = gateway.calls[-1][1]
    assert selection["work_object_context"] == {
        context_path: profile["organization_context"]["activity_description"],
        "role_profile/card/work_objects/0": "Карточки заявок",
    }
    assert context_path in selection["allowed_evidence_paths"]["object"]
    assert all(path.startswith("user_context/") for path in selection["allowed_evidence_paths"]["authority"])
    assert verified_receipt(profile, case_design(), fit, policy=policy) == fit
    invalid = deepcopy(fit)
    invalid["work_task_review"]["task"]["evidence"]["authority"] = {"path": context_path, "quote": object_name}
    with pytest.raises(ValueError, match="WORK_TASK_EVIDENCE_INVALID"):
        verified_receipt(profile, case_design(), invalid, policy=policy)
    changed = deepcopy(profile)
    changed["organization_context"]["activity_description"] += " Порядок уточняет диспетчер."
    with pytest.raises(ValueError, match="REVIEW_SOURCE_MISMATCH"):
        verified_receipt(changed, case_design(), fit, policy=policy)


def test_explicit_rejection_and_wrong_citation_have_distinct_outcomes(policy):
    profile = sources(decision=NEGATIVE)
    gateway = Gateway(candidates(comparison=NEGATIVE, contradiction=True), personal_comparison=False)
    fit = run(profile, gateway, policy)
    assert (fit["status"], fit["stage"], fit["criterion"]) == ("incompatible", "18/profile_fit", "work")
    assert fit["issues"][0]["status"] == "contradicted"
    assert verified_receipt(profile, case_design(), fit, policy=policy) == fit
    wrong = Gateway(candidates(comparison_path="user_context/regular_tasks/0"))
    with pytest.raises(ValueError, match="PROFILE_REVIEW_EVIDENCE_INVALID") as error:
        run(sources(), wrong, policy)
    assert error.value.m5_preparation_stage == "18/profile_fit"
    assert len(wrong.calls) == 1


def test_right_to_recommend_does_not_establish_owner_of_external_commitment(policy):
    fit = run(sources(), Gateway(candidates(), owner=False), policy)
    assert fit["evidence"]["decision"]["status"] == "supported"
    assert fit["evidence"]["authority"]["status"] == "unspecified"
    assert fit["criterion"] == "authority"


def test_empty_spec09_evidence_does_not_require_a_semantic_guess(policy):
    spec09 = "CASE.SPEC.09"
    gateway = WorkTaskGateway("sales")
    profile = PROFILES["sales"]
    designs = [case_design(), case_design(spec09)]
    fits = review(profile, designs, gateway, operation_id="synthetic-pair", policy=policy)
    assert fits[CASE_ID]["status"] == "applicable"
    assert fits[spec09]["status"] == "clarification_required"
    assert all(row["status"] == "unspecified" for row in fits[spec09]["evidence"].values())
    assert spec09 in gateway.profile_calls[0]["cases"]
    assert spec09 not in gateway.profile_calls[1]["cases"]
    assert verified_receipt(profile, designs[1], fits[spec09], policy=policy) == fits[spec09]


@pytest.mark.parametrize("status", ["clarification_required", "incompatible"])
def test_work_task_decision_records_exact_stage_and_replays(policy, status):
    profile = sources()
    fit = run(profile, Gateway(candidates(), work_task=status), policy)
    assert fit["status"] == status
    assert fit["stage"] == "18/work_task"
    assert fit["criterion"] == "work_task"
    assert fit["evidence"]["work"]["status"] == "supported"
    assert verified_receipt(profile, case_design(), fit, policy=policy) == fit


def test_provider_unavailability_keeps_technical_failure_type(policy):
    class Unavailable:
        def chat(self, *_, **__):
            raise TimeoutError("provider unavailable")

    with pytest.raises(TimeoutError, match="provider unavailable") as error:
        run(sources(), Unavailable(), policy)
    assert error.value.m5_preparation_stage == "18/profile_fit"


def test_policy_is_scoped_to_new_binding_and_detects_ref_tampering(policy):
    assert policy["ref"]["version"] == "1.1"
    assert m5_specialist_policy.binding_ref({"code": "specialist_pilot", "version": "2.1"}, {}) is None
    with pytest.raises(ValueError, match="POLICY_INVALID"):
        m5_specialist_policy.load({**policy["ref"], "checksum": "different"})
