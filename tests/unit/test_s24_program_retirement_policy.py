"""Education protection is enforced before the retirement workflow can write."""
from unittest.mock import Mock

import pytest

from Api import assessment_program_retirement as service


@pytest.mark.parametrize("action", [
    "retire_pre_24_specialist", "retire_early_specialist_24", "retire_older_student",
])
def test_education_id_is_never_retirable_even_with_a_legacy_label(action):
    row = {"id": 8, "code": "specialist_pilot", "version": "2.3", "assignment_ref": "specialist-pilot"}
    assert not service._retirable(row, action)
    if action == "retire_pre_24_specialist":
        assert service._retirable({**row, "id": 7}, action)


def test_old_two_program_plan_stops_before_locking(monkeypatch):
    connection = Mock()
    monkeypatch.setattr(service, "require_operator", lambda *_: None)
    reviewed = {"scope": [{"action": "keep_specialist"}, {"action": "keep_student"}]}

    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED"):
        service.apply(connection, reviewed=reviewed, actor_user_id=1)
    assert not connection.mock_calls
