"""Exercise receipt recovery without accepting a malformed wire response."""

from copy import deepcopy

import pytest

from tests import p4k06_fixture as fixture
from tests.unit.test_p4k06_correction_anchors import run
from tests.unit.test_p4k06_generation_retry import FIRST_CONDITION, set_material


pytestmark = pytest.mark.unit


def _packet(candidate):
    set_material(candidate, "M01", lambda text: f"{text}\n{FIRST_CONDITION['quote']}")
    return fixture.package_reply(candidate, deepcopy(FIRST_CONDITION))


@pytest.mark.parametrize("drop", [False, True], ids=["preserve", "drop"])
@pytest.mark.parametrize("missing_source", [False, True], ids=["complete", "incomplete"])
def test_recognisable_alias_is_recovered_even_when_the_canonical_list_is_empty(drop, missing_source):
    original_row = {key: value for key, value in FIRST_CONDITION.items() if not missing_source or key != "source"}

    def first(candidate):
        value = _packet(candidate)
        return {**value, "supplements": [], "other_collection": {"entries": [original_row]}}

    def second(candidate):
        value = _packet(candidate)
        return {**value, "supplements": []} if drop else value

    correction, prepared = run(first, second, reason="TECHNICAL_CORRECTION_CHANGED_ROW_COUNT" if drop else None,
                               path="/supplements")
    assert correction["supplements"] == [original_row]
    if prepared is not None:
        assert prepared["situation_supplements"] == [FIRST_CONDITION]


def test_unidentified_explicit_container_is_distinct_from_absent_or_empty_receipts():
    def first(candidate):
        return {**_packet(candidate), "supplements": {"items": ["Формат записей не распознан"]}}

    def second(candidate):
        return {**_packet(candidate), "supplements": []}

    run(first, second, reason="TECHNICAL_CORRECTION_UNIDENTIFIED_SUPPLEMENTS", path="/supplements")


def test_recovering_exterior_key_does_not_authorise_renaming_it():
    def first(candidate):
        value = _packet(candidate)
        row, = value["supplements"]
        key = row.pop("key")
        return {**value, "supplements": {key: row}}

    def second(candidate):
        value = _packet(candidate)
        value["supplements"][0]["key"] = "renamed_fact"
        return value

    correction, _ = run(first, second, reason="TECHNICAL_CORRECTION_CHANGED_KEY", path="/supplements/0/key")
    assert correction["supplements"] == [FIRST_CONDITION]
