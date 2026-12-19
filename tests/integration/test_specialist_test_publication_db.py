"""The TEST operator reuses №03 publication and verifies persisted immutable definitions."""
import pytest
from scripts.release_specialist_test import publish,preview
from tests.assessment_assignment_fixtures import release_db,seed_baseline

pytestmark=pytest.mark.integration


def test_specialist_operator_readback_and_repetition_preserve_definition(release_db, monkeypatch):
    from tests.historical_specialist import before_retirement
    with release_db() as c:
        publisher,*_=seed_baseline(c)
        from Api import assessment_programs
        baseline=c.execute("SELECT * FROM assessment_program_definitions WHERE code='specialist_pilot' AND version='1.2'").fetchone()
        roles=[r['role_profile_version_id'] for r in c.execute('SELECT role_profile_version_id FROM assessment_program_allowed_roles WHERE program_definition_id=%s',(baseline['id'],)).fetchall()]
        assessment_programs.publish_definition(c,program={**baseline,'version':'2.2'},role_ids=roles,publisher_user_id=publisher)
        with pytest.raises(ValueError, match="SPECIALIST_DIALOGUE_RETIRED"):
            publish(c, publisher=publisher, principal='owned-synthetic-contract')
        with monkeypatch.context() as legacy:
            before_retirement(legacy)
            first=publish(c,publisher=publisher,principal='owned-synthetic-contract')
            second=publish(c,publisher=publisher,principal='owned-synthetic-contract')
            assert first==second and first['readback']=='PASS'
            assert first['route']==preview()['route']
        with pytest.raises(ValueError, match="SPECIALIST_DIALOGUE_RETIRED"):
            publish(c, publisher=publisher, principal='owned-synthetic-contract')
        assert not any(row["id"] == first["program_id"] for row in assessment_programs.list_assignable(c))
        assert c.execute('SELECT count(*) AS n FROM assessment_program_definitions WHERE code=%s AND version=%s',
            ('specialist_pilot','2.3')).fetchone()['n']==1
