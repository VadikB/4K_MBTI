import json
from hashlib import sha256

import pytest

from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario, material_links
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE


pytestmark = pytest.mark.unit
CASE = "CASE.SPEC.08"
RECIPIENT = "R_RECIPIENT"
OLD_LINK = "m5-material://M02/v2"
CURRENT_LINK = "m5-material://M02/v3"
FRAGMENT = "Проверена только первая партия. Можно подготовить черновик. Выпуск после ответа владельца."


@pytest.mark.parametrize(("text", "expected"), [
    pytest.param(f"адрес:{CURRENT_LINK}?", CURRENT_LINK, id="colon-cyrillic"),
    pytest.param(f"(address:{CURRENT_LINK})", CURRENT_LINK, id="colon-latin"),
    pytest.param(f"https://example.test/a:{CURRENT_LINK}", None, id="nested-http"),
    pytest.param(f"https://[::1]:{CURRENT_LINK}", None, id="nested-ipv6"),
    pytest.param(f"https://example.test/?link=({CURRENT_LINK})", None, id="nested-wrapped"),
    pytest.param(f"data:text/plain,{CURRENT_LINK}", None, id="nested-data"),
    pytest.param(f"urn:example:{CURRENT_LINK}", None, id="nested-urn"),
    pytest.param(f"blob:{CURRENT_LINK}", None, id="nested-opaque"),
    pytest.param(f"local:record:{CURRENT_LINK}", None, id="nested-opaque-chain"),
    pytest.param(f"relative/path:{CURRENT_LINK}", None, id="colon-after-path"),
])
def test_internal_link_must_own_its_uri_span(text, expected):
    assert material_links(text) == ([(text.index(expected), expected)] if expected else [])
