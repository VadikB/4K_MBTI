"""A saved effect belongs to its exact participant fragment."""

from copy import deepcopy

import pytest

from Api.m6_contracts import validate_analysis
from Api.m6_evidence_service_v2 import validate_current_analysis
from tests.unit.test_m6_evidence import material, output


pytestmark = pytest.mark.unit


def _action():
    source = material()
    source["events"] = [{
        "event_type": "information_transferred", "event_id": "transfer", "sequence_no": 2, "material_id": None,
        "cause": {"turn_id": "t1", "message_turn_id": "t1", "decision_id": "decision"},
        "payload": {"sender_id": "assessee", "recipient_ids": ["C1"], "text": "🙂"},
    }]
    result = output()
    result["evidence"][0]["context_refs"] = [{"kind": "event", "id": "transfer", "meaning": "Saved effect."}]
    return source, result


def test_evidence_accepts_its_own_saved_transfer_after_the_source_turn():
    source, result = _action()
    assert validate_current_analysis(result, source)["evidence"][0]["context_refs"] == result["evidence"][0]["context_refs"]


@pytest.mark.parametrize("event_field, change", [
    ("event_type", "character_response"),
    ("cause", {"turn_id": "t1", "message_turn_id": "different", "decision_id": "decision"}),
    ("cause", {"turn_id": "different", "message_turn_id": "t1", "decision_id": "decision"}),
    ("payload", {"sender_id": "C1", "recipient_ids": ["assessee"], "text": "🙂"}),
    ("payload", {"sender_id": "assessee", "recipient_ids": ["C1"], "text": "нет"}),
    ("payload", {"sender_id": "assessee", "recipient_ids": [], "text": "🙂"}),
])
def test_other_or_incomplete_later_event_is_outside_evidence_boundary(event_field, change):
    source, result = _action()
    source["events"][0][event_field] = change
    with pytest.raises(ValueError, match="M6_CONTEXT_FUTURE"):
        validate_current_analysis(result, source)


def test_transfer_does_not_make_later_context_available_to_signal():
    source, result = _action()
    result["signals"][0]["context_refs"] = result["evidence"][0]["context_refs"]
    with pytest.raises(ValueError, match="M6_CONTEXT_FUTURE"):
        validate_current_analysis(result, source)


@pytest.mark.parametrize("available_sequence", [1, 2])
def test_transfer_cannot_use_an_undelivered_or_future_material(available_sequence):
    source, result = _action()
    source["events"][0]["material_id"] = "private"
    source["materials"] = [{"material_id": "private", "available_sequence": available_sequence}]
    with pytest.raises(ValueError, match="M6_CONTEXT_FUTURE"):
        validate_current_analysis(result, source)


def test_transfer_cannot_be_applied_before_its_own_turn():
    source, result = _action()
    source["turns"][0]["sequence_no"] = 3
    with pytest.raises(ValueError, match="M6_CONTEXT_REFERENCE"):
        validate_current_analysis(result, source)


@pytest.mark.parametrize("later_action", [False, True])
def test_same_effect_cannot_create_a_second_evidence_for_same_indicator(later_action):
    source, result = _action()
    duplicate = {**deepcopy(result["evidence"][0]), "id": "second-evidence"}
    if later_action:
        source["turns"].append({"turn_id": "later", "speaker_type": "assessee", "sequence_no": 3, "content": "Итог."})
        result["fragments"].append({"id": "f2", "turn_id": "later", "start": 0, "end": 5, "quote": "Итог."})
        result["signals"].append({**result["signals"][0], "id": "s2", "fragment_id": "f2"})
        duplicate.update(type="Composite", bs_ids=["s1", "s2"], fragment_ids=["f1", "f2"],
                         ordered_turn_ids=["t1", "later"], composite_basis="Два самостоятельных хода.")
    result["evidence"].append(duplicate)
    result["bundles"][0]["evidence_ids"].append(duplicate["id"])
    with pytest.raises(ValueError, match="M6_DUPLICATE_REFERENCE"):
        validate_current_analysis(result, source)


@pytest.mark.parametrize("copy_first", [False, True])
@pytest.mark.parametrize("relabeled", ["none", "signal", "fragment-and-signal"])
def test_same_transfer_basis_without_event_ref_cannot_count_again(copy_first, relabeled):
    source, result = _action()
    copied = {**deepcopy(result["evidence"][0]), "id": "copy", "context_refs": []}
    if relabeled != "none":
        signal = {**deepcopy(result["signals"][0]), "id": "copied-signal"}
        if relabeled == "fragment-and-signal":
            result["fragments"].append({**deepcopy(result["fragments"][0]), "id": "copied-fragment"})
            signal["fragment_id"] = "copied-fragment"
        result["signals"].append(signal)
        copied.update(bs_ids=[signal["id"]], fragment_ids=[signal["fragment_id"]])
    copied_index = 0 if copy_first else 1
    result["evidence"].insert(copied_index, copied)
    result["bundles"][0]["evidence_ids"].insert(copied_index, copied["id"])

    with pytest.raises(ValueError, match="M6_DUPLICATE_REFERENCE") as failure:
        validate_current_analysis(result, source)

    assert failure.value.validation_issues == [{
        "code": "M6_DUPLICATE_REFERENCE", "path": f"evidence.{copied_index}.bs_ids",
    }]
    reread = validate_analysis(result, source)
    assert reread["bundles"] == result["bundles"]
    assert reread["evidence"][copied_index]["context_refs"] == []


def test_same_basis_for_another_indicator_is_still_available_with_a_transfer():
    source, result = _action()
    another_indicator = "K1.I02"
    source["indicator_targets"].append({**source["indicator_targets"][0], "indicator_id": another_indicator})
    source["criteria"].append({**source["criteria"][0], "id": another_indicator})
    result["evidence"].append({**deepcopy(result["evidence"][0]), "id": "different", "indicator_id": another_indicator})
    result["bundles"].append({**result["bundles"][0], "indicator_id": another_indicator, "evidence_ids": ["different"]})

    assert validate_current_analysis(result, source)["bundles"][1]["evidence_ids"] == ["different"]


@pytest.mark.parametrize("different_span", [False, True])
def test_distinct_signal_is_still_available_with_a_transfer(different_span):
    source, result = _action()
    fragment_id = "f1"
    signal = {**result["signals"][0], "id": "s2"}
    if different_span:
        fragment_id = "f2"
        result["fragments"].append({"id": fragment_id, "turn_id": "t1", "start": 0, "end": 2, "quote": "Да"})
    else:
        signal["observation"] = "Отдельное наблюдение."
    result["signals"].append({**signal, "fragment_id": fragment_id})
    result["evidence"].append({**result["evidence"][0], "id": "independent", "fragment_ids": [fragment_id],
                               "bs_ids": ["s2"], "context_refs": []})
    result["bundles"][0]["evidence_ids"].append("independent")

    assert validate_current_analysis(result, source)["bundles"][0]["evidence_ids"] == ["e1", "independent"]


def test_historical_read_preserves_an_already_saved_ordinary_context():
    source, result = _action()
    source["turns"].append({"turn_id": "later", "speaker_type": "assessee", "sequence_no": 3, "content": "Итог."})
    result["fragments"].append({"id": "f2", "turn_id": "later", "start": 0, "end": 5, "quote": "Итог."})
    result["signals"].append({**result["signals"][0], "id": "s2", "fragment_id": "f2"})
    item = result["evidence"][0]
    item.update(type="Composite", bs_ids=["s1", "s2"], fragment_ids=["f1", "f2"],
                ordered_turn_ids=["t1", "later"], composite_basis="Два самостоятельных хода.")
    result["evidence"].append({**deepcopy(item), "id": "historical"})
    result["bundles"][0]["evidence_ids"].append("historical")
    assert validate_analysis(result, source)["bundles"][0]["evidence_ids"] == ["e1", "historical"]
