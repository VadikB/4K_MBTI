"""Exercise the independent roster requirement without opening PostgreSQL."""
from copy import deepcopy
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from Api import assessment_program_retirement as service
from scripts.retire_assessment_programs import _read_approved_roster


@pytest.fixture
def approved():
    def binding(ident, code, version, ref):
        return {"id": ident, "code": code, "version": version, "assignment_ref": ref,
                "assessment_configuration_id": ident + 20, "catalog_version_id": ident + 30,
                "methodology_version_id": 1, "scenario_version_id": 1, "role_version_ids": [2],
                "definition_checksum": "a" * 64, "catalog_checksum": "b" * 64, "prompt_bundle_checksum": "c" * 64}

    return {
        "keep_specialist": binding(12, "specialist_pilot", "2.4.1", "specialist-pilot"),
        "keep_specialist_edu": binding(9, "specialist_pilot", "2.3-edu", "specialist-pilot"),
        "keep_student": binding(17, "student_pilot", "1.0", "student-pilot"),
    }


def test_old_plan_stops_before_locking(monkeypatch, approved):
    connection = Mock()
    monkeypatch.setattr(service, "require_operator", lambda *_: None)
    reviewed = {"policy_version": 2, "scope": [{"action": "keep_specialist"}, {"action": "keep_student"}]}

    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED"):
        service.apply(connection, reviewed=reviewed, approved=approved, actor_user_id=1)
    assert not connection.mock_calls


def test_plan_cannot_supply_or_change_its_own_approved_roster(monkeypatch, approved):
    connection = Mock()
    monkeypatch.setattr(service, "require_operator", lambda *_: None)
    substituted = deepcopy(approved)
    substituted["keep_student"]["version"] = "0.9"
    reviewed = {"policy_version": 3, "scope": [], "approved": substituted}
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_APPROVED_ROSTER_REQUIRED"):
        service.apply(connection, reviewed=reviewed, approved=None, actor_user_id=1)
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED"):
        service.apply(connection, reviewed=reviewed, approved=approved, actor_user_id=1)
    assert not connection.mock_calls


def test_roster_file_must_match_independently_provided_checksum(tmp_path, approved):
    path = tmp_path / "roster.json"
    raw = json.dumps(approved).encode()
    path.write_bytes(raw)
    expected = sha256(raw).hexdigest()

    assert _read_approved_roster(path, expected) == approved
    path.write_bytes(raw.replace(b"1.0", b"0.9"))
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_ROSTER_CHECKSUM_MISMATCH"):
        _read_approved_roster(path, expected)
