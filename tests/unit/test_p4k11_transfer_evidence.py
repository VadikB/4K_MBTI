"""A saved effect belongs to its exact participant fragment."""

from copy import deepcopy

import pytest

from tests.legacy_execution.legacy_m6_evidence import validate_analysis
from tests.unit.test_legacy_m6_evidence import material, output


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
