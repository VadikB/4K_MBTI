"""Verify that technical correction cannot replace an identifiable AS."""

import json
from copy import deepcopy

import pytest

from tests import p4k06_fixture as fixture
from tests.unit.test_p4k06_correction_anchors import run
from tests.unit.test_p4k06_generation_retry import set_material


pytestmark = pytest.mark.unit


@pytest.mark.parametrize("rewrite", [False, True])
@pytest.mark.parametrize("wrapper", ["as", "nested", "trailing-comma", "trailing-comma-in-array"])
def test_identifiable_as_is_immutable_even_when_the_response_cannot_be_accepted(wrapper, rewrite):
    correct = fixture.correct_reply(1)

    def reply(candidate):
        set_material(candidate, "P00", lambda text: text + ' Маркировка строки «,}» и записи «,]».')
        return correct(candidate)

    def first(candidate):
        response = reply(candidate)
        if wrapper == "as":
            return {"as": response["candidate_as"], "supplements": response["supplements"]}
        if wrapper == "nested":
            return {"reply": [{"value": response}]}
        if wrapper == "trailing-comma-in-array":
            encoded = json.dumps(response, ensure_ascii=False)
            return encoded[:-2] + ",]}"
        return json.dumps(response, ensure_ascii=False)[:-1] + ",}"

    def second(candidate):
        response = reply(candidate)
        if rewrite:
            set_material(candidate, "P00", lambda text: text + " Отдельно сверьте журнал обращений.")
        return response

    correction, prepared = run(first, second, reason="TECHNICAL_CORRECTION_CHANGED_AS" if rewrite else None,
                               path="/candidate_as")
    assert correction["reason"] == ("PROVIDER_JSON_INVALID" if wrapper.startswith("trailing-comma")
                                   else "CANDIDATE_OBJECT_REQUIRED")
    p00, = [item["Текст"] for item in correction["candidate_as"]["Материалы"] if item["MaterialID"] == "P00"]
    assert '«,}»' in p00 and '«,]»' in p00
    assert correction["candidate_as_checksum"] == fixture.generation.checksum(correction["candidate_as"])
    assert correction["supplements"] == correct(deepcopy(correction["candidate_as"]))["supplements"]
    if prepared is not None:
        assert prepared["generation_operation"]["parse_failures"][0]["reason"] == correction["reason"]


@pytest.mark.parametrize("duplicate_key", [False, True])
def test_competing_complete_objects_in_malformed_wrappers_do_not_choose_a_candidate(duplicate_key):
    correct = fixture.correct_reply(1)

    def first(candidate):
        other = deepcopy(candidate)
        set_material(other, "P00", lambda text: text + " Отдельно сверьте журнал обращений.")
        if duplicate_key:
            left = json.dumps(candidate, ensure_ascii=False)
            right = json.dumps(other, ensure_ascii=False)
            return f'{{"as": {left}, "as": {right}}}'
        return {"as": candidate, "result": [{"value": other}]}

    run(first, correct, reason="TECHNICAL_CORRECTION_AMBIGUOUS_AS", path="/candidate_as")
