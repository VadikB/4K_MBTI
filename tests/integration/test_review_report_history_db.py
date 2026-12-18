"""История отчётов принадлежит точным Assessment и их владельцам."""

import pytest

from Api.m8_results import list_owned_reports, read_report
from tests.assessment_assignment_fixtures import release_db  # noqa: F401
from tests.assessment_report_fixture import insert_legacy_crosslinks
from tests.integration.test_assessment_recovery_db import scenario, s02_open_first  # noqa: F401
from tests.integration.test_completed_assessment_cabinets_db import published_report  # noqa: F401


pytestmark = pytest.mark.integration


def test_history_returns_selected_assessment_report_and_excludes_legacy(scenario, published_report):
    saved, report = published_report
    with scenario.connect() as connection:
        legacy_report = insert_legacy_crosslinks(connection, scenario, saved, report)
        card, = list_owned_reports(connection, scenario.participant)
        assert (card['assessment_id'], card['cycle_id'], card['assignment_id'], card['report_id']) == (
            scenario.identity, scenario.identity, scenario.assignment, report['id'],
        )
        assert card['versions'][0]['results_revision_id'] == saved['revision_id']
        assert not list_owned_reports(connection, scenario.operator)
        with pytest.raises(ValueError, match='M8_REPORT_NOT_FOUND'):
            read_report(connection, legacy_report)
