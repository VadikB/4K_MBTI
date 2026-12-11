"""The TEST operator reuses №03 publication and verifies persisted immutable definitions."""
import pytest
from scripts.release_specialist_test import publish,preview
from tests.assessment_assignment_fixtures import release_db,seed_baseline

pytestmark=pytest.mark.integration


def test_specialist_operator_readback_and_repetition_preserve_definition(release_db):
    with release_db() as c:
        publisher,*_=seed_baseline(c)
        first=publish(c,publisher=publisher,principal='owned-synthetic-contract')
        second=publish(c,publisher=publisher,principal='owned-synthetic-contract')
        assert first==second and first['readback']=='PASS'
        assert first['route']==preview()['route']
        assert c.execute('SELECT count(*) AS n FROM assessment_program_definitions WHERE code=%s AND version=%s',
            ('specialist_pilot','2.3')).fetchone()['n']==1
