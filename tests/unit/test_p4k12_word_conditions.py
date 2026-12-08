"""A verbal comparison after a conjunction still restricts the quoted action."""

import pytest

from Api import m5_specialist_supplements as supplements
from tests.unit.test_m5_specialist_supplements import (
    candidate, row, snapshot, strict_candidate, strict_snapshot,  # noqa: F401
)


@pytest.mark.parametrize("index", [pytest.param(0, id="matching-source"), pytest.param(1, id="different-condition")])
def test_source_binding_retains_verbal_cutoff(strict_snapshot, strict_candidate, index):
    prefix = "Датчик подключают через испытательный стенд, но не раньше "
    claim = prefix + "завершения прогрева."
    other = prefix + "начала прогрева."
    strict_snapshot["profile"]["user_context"]["regular_tasks"] = [claim, other]
    strict_candidate["Материалы"][0]["Текст"] = claim
    source = {"kind": "participant_answer", "path": f"/user_context/regular_tasks/{index}",
              "quote": "через испытательный стенд"}
    receipt = {**row(source), "quote": claim}

    if index == 0:
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [receipt]) == [receipt]
    else:
        with pytest.raises(supplements.SupplementReceiptError) as fault:
            supplements.bind_sources(strict_snapshot, strict_candidate, [receipt])
        assert (fault.value.path, fault.value.reason) == ("/supplements/0/source/quote", "SOURCE_FACT_MISMATCH")
