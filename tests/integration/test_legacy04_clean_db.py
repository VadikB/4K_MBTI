"""The clean installation never needs the historical bootstrap or tables."""

import psycopg
from psycopg.rows import dict_row
import pytest

from Api import schema_bootstrap
from Api.assessment.legacy_cleanup import M8_RETIRED_TABLES, RETIRED_TABLES
from Api.assessment.legacy_cleanup_catalog import verify_target
from tests.legacy04_rehearsal import bootstrap_current, rehearsal_database, start_application


pytestmark = pytest.mark.integration


def test_fresh_assessment_schema_restarts_without_retired_relations(rehearsal_database):
    bootstrap_current(rehearsal_database)
    for _ in range(2):
        start_application(rehearsal_database)
        with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
            schema_bootstrap.check_schema(connection)
            verify_target(connection)
            relations = {row['tablename'] for row in connection.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
            assert not relations & (RETIRED_TABLES | M8_RETIRED_TABLES)
            assert {'assessments', 'm8_results'} <= relations
            assert {'web_user_sessions', 'educational_channel_operations', 'external_educational_contexts',
                    'telegram_assessment_subjects', 'm8_result_revisions', 'm8_reports', 'm8_report_access_events'} <= relations
