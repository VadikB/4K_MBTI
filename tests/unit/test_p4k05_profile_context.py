"""Independent profile review covers restrictions missed by extraction."""

import json

import pytest

from tests.unit import test_p4k05_profile_references as fixtures


pytestmark = pytest.mark.unit
WORK = "Проверяю пробный расчёт будущего коллеги."
RECOMMENDATION = "Рекомендую руководителю кандидата по итогам расчёта."
OWNER = "Руководитель самостоятельно принимает решение о найме."
DENIAL = "С 1 декабря рекомендовать кандидата по этому расчёту мне запрещено."
PATH = "user_context/constraints_and_interactions/1"


class ContextGateway(fixtures.Gateway):
    def __init__(self, *, positive=True, opposition=DENIAL):
        confirmed = "user_context/regular_tasks"
        work, recommendation, owner = ([fixtures.proof(confirmed, text)] if positive else []
                                       for text in (WORK, RECOMMENDATION, OWNER))
        super().__init__(extraction={"work": {"object": work, "selection_contribution": work, "contradiction": []},
            "authority": {"recommendation_authority": recommendation, "decision_owner": owner, "contradiction": []}})
        self.opposition = opposition

    def chat(self, messages, *, routing_key, **kwargs):
        response = super().chat(messages, routing_key=routing_key, **kwargs)
        if routing_key.startswith("m5-specialist-profile-verification:"):
            self.context = self.calls[-1][1]["source_context"]
            if DENIAL in self.context["user_context/constraints_and_interactions"]:
                result = json.loads(response)
                result["cases"][fixtures.SPEC09]["context_contradictions"] = {
                    "authority": [fixtures.proof(PATH, self.opposition)],
                }
                return json.dumps(result, ensure_ascii=False)
        return response


def profile(*, restrictions):
    return {"user_context": {"regular_tasks": " ".join((WORK, RECOMMENDATION, OWNER)),
                             "decision_situations": "Обсуждал этот расчёт заочно.",
                             "constraints_and_interactions": ["Рассматриваю этот пробный расчёт.", restrictions],
                             "position_or_status": "Специалист"}}


@pytest.mark.parametrize("positive_extraction", [True, False])
def test_contextual_prohibition_is_a_bound_contradiction(positive_extraction):
    gateway = ContextGateway(positive=positive_extraction)
    confirmed = profile(restrictions=DENIAL)
    fit = fixtures.review(gateway, case=fixtures.SPEC09, profile=confirmed)
    assert set(gateway.context) == {"user_context/regular_tasks", "user_context/decision_situations",
                                    "user_context/constraints_and_interactions"}
    assert gateway.context["user_context/constraints_and_interactions"][1] == DENIAL
    assert fit["status"] == "incompatible" and fit["criterion"] == "authority"
    assert fit["candidate_evidence"]["authority"]["contradiction"] == []
    contradiction, = [entry for entry in fit["profile_evidence"].values() if entry["component"] == "contradiction"]
    assert contradiction["verified"] and contradiction["reference"]["fragment"]["field"] == f"/{PATH}"
    assert fixtures.references.resolve(confirmed, contradiction["reference"], fixtures.SCOPE) == DENIAL
    assert fixtures.battery.verified_receipt(confirmed, fixtures.case_design(fixtures.SPEC09), fit,
        policy=fixtures.load_policy(), evidence_scope=fixtures.SCOPE) == fit


@pytest.mark.parametrize(("positive_extraction", "expected"), [(True, "applicable"), (False, "clarification_required")])
def test_context_alone_cannot_confirm_positive_components(positive_extraction, expected):
    gateway = ContextGateway(positive=positive_extraction)
    fit = fixtures.review(gateway, case=fixtures.SPEC09, profile=profile(restrictions="Контекст без прямого отказа."))
    assert fit["status"] == expected
    assert all(not issue["status"] == "contradicted" for issue in fit["issues"])


def test_contextual_prohibition_requires_an_exact_fragment():
    gateway = ContextGateway(opposition="Я не уполномочен утверждать бюджет.")
    with pytest.raises(ValueError, match="M5_BATTERY_PROFILE_REVIEW_EVIDENCE_INVALID"):
        fixtures.review(gateway, case=fixtures.SPEC09, profile=profile(restrictions=DENIAL))
