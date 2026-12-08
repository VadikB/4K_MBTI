"""Numeric limits retain their comparison, object and multiplicity in source binding."""

import pytest

from Api import m5_specialist_supplements as supplements
from tests.unit.test_m5_specialist_supplements import (
    candidate, row, snapshot, strict_candidate, strict_snapshot,  # noqa: F401
)


@pytest.mark.parametrize(("first", "second", "quote"), [
    pytest.param("Сушку проводят по технологической карте при температуре более 18 градусов.",
                 "Сушку проводят по технологической карте при температуре менее 18 градусов.",
                 "по технологической карте", id="strict-comparison"),
    pytest.param("По рабочему наряду фильтр заменяют не позднее 09:00 и клапан не позднее 14:00.",
                 "По рабочему наряду фильтр заменяют не позднее 14:00 и клапан не позднее 09:00.",
                 "По рабочему наряду", id="deadlines-govern-distinct-objects"),
    pytest.param("По карте замеров проверяют не более 3 проб на плотность и не более 12 проб на влажность.",
                 "По карте замеров проверяют не более 12 проб на плотность и не более 3 проб на влажность.",
                 "По карте замеров", id="amounts-govern-distinct-actions"),
    pytest.param("По карте хранения опилки взвешивают не более 2 кг, стружку не более 2 кг и крошку не более 6 кг.",
                 "По карте хранения опилки взвешивают не более 2 кг, стружку и крошку не более 6 кг.",
                 "По карте хранения", id="repeated-bound"),
    pytest.param("По плану поставок предусмотрено более 12 месяцев хранения на участке.",
                 "По плану поставок предусмотрено менее 12 месяцев хранения на участке.",
                 "12 месяцев хранения", id="comparator-precedes-the-citation"),
])
def test_source_binding_preserves_each_numeric_condition(strict_snapshot, strict_candidate, first, second, quote):
    for correct, wrong in ((first, second), (second, first)):
        strict_snapshot["profile"]["user_context"]["regular_tasks"] = [correct, wrong]
        strict_candidate["Материалы"][0]["Текст"] = correct
        source = {"kind": "participant_answer", "path": "/user_context/regular_tasks/0", "quote": quote}
        receipt = {**row(source), "quote": correct}
        assert supplements.bind_sources(strict_snapshot, strict_candidate, [receipt]) == [receipt]

        source["path"] = "/user_context/regular_tasks/1"
        with pytest.raises(supplements.SupplementReceiptError) as fault:
            supplements.bind_sources(strict_snapshot, strict_candidate, [receipt])
        assert (fault.value.path, fault.value.reason) == ("/supplements/0/source/quote", "SOURCE_FACT_MISMATCH")
