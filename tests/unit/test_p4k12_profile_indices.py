"""SPEC.09 review uses indices local to each group of profile fragments."""

import json

import pytest

from Api import m5_specialist_policy
from tests.unit import test_p4k05_profile_references as fixtures


pytestmark = pytest.mark.unit
OTHER = "Подготавливаю бланк для пробного расчёта."
WORK = "Проверяю пробный расчёт будущего коллеги."
AUTHORITY = "Рекомендую руководителю кандидата. Руководитель сам решает вопрос найма."
PRIVATE = "Поле вне проекции проверки"
FIRST = fixtures.proof("user_context/regular_tasks/0", OTHER)
SECOND = fixtures.proof("user_context/regular_tasks/2", WORK)
AUTHORITY_PROOF = fixtures.proof("user_context/constraints_and_interactions", AUTHORITY)
PROFILE = {
    "user_context": {
        "regular_tasks": [OTHER, "", WORK],
        "constraints_and_interactions": AUTHORITY,
        "position_or_status": PRIVATE,
    },
    "organization_context": {"activity_description": PRIVATE},
}


class ProfileGateway(fixtures.Gateway):
    def __init__(self, fragments, verdict):
        super().__init__(
            extraction={
                "work": {"object": [SECOND], "selection_contribution": fragments, "contradiction": []},
                "authority": {"recommendation_authority": [AUTHORITY_PROOF],
                              "decision_owner": [AUTHORITY_PROOF], "contradiction": []},
            },
            initial_verdict=verdict,
        )

    def chat(self, messages, *, routing_key, **kwargs):
        if routing_key.startswith("m5-specialist-profile-verification:"):
            self.verification_messages = messages
        return super().chat(messages, routing_key=routing_key, **kwargs)


def review(gateway, *, version=None):
    design = fixtures.case_design(fixtures.SPEC09)
    policy = fixtures.load_policy(version or m5_specialist_policy.POLICY_VERSION)
    fit = fixtures.battery.review(PROFILE, [design], gateway, operation_id=fixtures.SCOPE["operation_id"],
                                  policy=policy, evidence_scope=fixtures.SCOPE)[fixtures.SPEC09]
    assert fixtures.battery.verified_receipt(PROFILE, design, fit, policy=policy,
                                             evidence_scope=fixtures.SCOPE) == fit
    return fit


@pytest.mark.parametrize(("version", "explicit"), [(None, True), ("1.3", False)], ids=["current", "pinned-1.3"])
def test_verification_request_labels_fragments_without_expanding_profile(version, explicit):
    gateway = ProfileGateway([FIRST, SECOND], {"selection_contribution": [1]})
    fit = review(gateway, version=version)
    system, user = gateway.verification_messages
    request = json.loads(user["content"])
    work = request["evidence"][fixtures.SPEC09]["work"]
    assert request["fragment_selection"] == "zero_based_indices"
    assert set(request["source_context"]) == {"user_context/regular_tasks", "user_context/constraints_and_interactions"}
    assert PRIVATE not in user["content"]
    if explicit:
        assert work == {"object": [{**SECOND, "fragment_index": 0}],
                        "selection_contribution": [{**FIRST, "fragment_index": 0}, {**SECOND, "fragment_index": 1}],
                        "contradiction": []}
        assert "fragment_index" in system["content"]
    else:
        assert work == fit["candidate_evidence"]["work"]
        assert "fragment_index" not in system["content"]
    assert fit["candidate_evidence"] == gateway.extraction


@pytest.mark.parametrize(("fragments", "index"), [([SECOND], 0), ([FIRST, SECOND], 1)], ids=["one", "two"])
def test_selected_index_binds_its_own_fragment(fragments, index):
    fit = review(ProfileGateway(fragments, {"selection_contribution": [index]}))
    assert fit["status"] == "applicable"
    selected, = [row for row in fit["profile_evidence"].values()
                 if row["component"] == "selection_contribution" and row["verified"]]
    assert selected["reference"]["fragment"]["field"] == "/user_context/regular_tasks/2"
    assert fixtures.references.resolve(PROFILE, selected["reference"], fixtures.SCOPE) == WORK


@pytest.mark.parametrize(("fragments", "verdict"), [
    ([SECOND], {"selection_contribution": [1]}),
    ([], {"selection_contribution": [0]}),
    ([SECOND], {"selection_contribution": [-1]}),
    ([SECOND], {"selection_contribution": "0"}),
    ([SECOND], {"selection_contribution": [True]}),
    ([SECOND], {"selection_contribution": [0.0]}),
    ([SECOND], {"selection_contribution": [0, 0]}),
    ([FIRST, SECOND], {"selection_contribution": [1], "object": [1]}),
], ids=["past-end", "empty-group", "negative", "string", "boolean", "float", "duplicate", "other-group"])
def test_invalid_indices_stop_preparation(fragments, verdict):
    gateway = ProfileGateway(fragments, verdict)
    with pytest.raises(ValueError, match="^M5_BATTERY_PROFILE_REVIEW_INVALID$") as failure:
        review(gateway)
    assert failure.value.m5_preparation_stage == "18/profile_fit"
    assert [key.split(":", 1)[0] for key, _ in gateway.calls] == [
        "m5-specialist-profile-evidence", "m5-specialist-profile-verification",
    ]


def test_empty_group_accepts_empty_selection():
    fit = review(ProfileGateway([], {"selection_contribution": []}))
    assert fit["status"] == "clarification_required"
    assert not any(row["component"] == "selection_contribution" for row in fit["profile_evidence"].values())
