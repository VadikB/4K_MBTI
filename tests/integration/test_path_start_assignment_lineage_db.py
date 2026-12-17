"""Assignment history and M4 confirmation lineage on PostgreSQL."""
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from Api.admin_assignment_projection import unbound_admin_rows
from Api.assessment_assignment_sources import confirmation_assignment_scope_sql

pytestmark = pytest.mark.integration


@pytest.fixture
def lineage_db(test_database_url):
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        schema = "path_start_lineage_pytest_" + uuid4().hex
        connection.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(psycopg.sql.Identifier(schema)))
        connection.execute(psycopg.sql.SQL("SET LOCAL search_path TO {}").format(psycopg.sql.Identifier(schema)))
        connection.execute("""
            CREATE TABLE organization_assessment_assignments (
                id BIGINT PRIMARY KEY, organization_id BIGINT, recipient_user_id BIGINT,
                assignment_ref TEXT, status TEXT, created_at TIMESTAMP, revoked_at TIMESTAMP);
            CREATE TABLE organization_assessment_source_bindings (
                assignment_id BIGINT, questionnaire_revision_id BIGINT, created_at TIMESTAMP);
            CREATE TABLE participant_acquaintance_confirmations (
                id BIGINT PRIMARY KEY, user_id BIGINT, organization_id BIGINT, assignment_ref TEXT,
                questionnaire_revision_id BIGINT, personalized_profile_id BIGINT, confirmed_at TIMESTAMP, answers_json JSONB);
            CREATE TABLE assessments (assignment_id BIGINT UNIQUE, owner_user_id BIGINT, profile_id BIGINT);
            CREATE TABLE m5_cycles (assignment_id BIGINT, owner_user_id BIGINT, organization_id BIGINT,
                personalized_profile_id BIGINT, usage_scope TEXT);
            INSERT INTO organization_assessment_assignments VALUES
                (41,10,1,'A','revoked',NOW()-INTERVAL '3 hours',NOW()-INTERVAL '1 hour'),
                (42,10,1,'A','active',NOW(),NULL),
                (43,10,1,'B','active',NOW(),NULL),
                (44,20,1,'A','active',NOW(),NULL);
            INSERT INTO organization_assessment_source_bindings VALUES
                (41,21,NOW()-INTERVAL '2 hours'), (42,21,NOW()), (43,22,NOW()), (44,21,NOW());
            INSERT INTO participant_acquaintance_confirmations VALUES
                (1,1,10,'A',21,101,NOW()-INTERVAL '1 hour','{}'),
                (2,1,10,'A',21,102,NOW()-INTERVAL '1 hour','{}'),
                (3,1,20,'A',21,103,NOW(),'{"assignment_id":44}'),
                (4,1,10,'A',21,104,NOW(),'{"assignment_id":41}'),
                (5,1,10,'A',21,NULL,NOW(),'{"assignment_id":42}');
            INSERT INTO m5_cycles VALUES (42,1,10,102,'assessment');
        """)
        yield connection
        connection.rollback()


def _confirmation_ids(connection, assignment_id):
    return [row["id"] for row in connection.execute(f"""
        SELECT confirmation.id FROM participant_acquaintance_confirmations confirmation
        JOIN organization_assessment_source_bindings binding
            ON binding.questionnaire_revision_id=confirmation.questionnaire_revision_id
        JOIN organization_assessment_assignments assignment ON assignment.id=binding.assignment_id
        WHERE assignment.id=%s AND assignment.recipient_user_id=confirmation.user_id
          AND assignment.organization_id=confirmation.organization_id
          AND assignment.assignment_ref=confirmation.assignment_ref
          AND ({confirmation_assignment_scope_sql(connection)})
        ORDER BY confirmation.id
    """, (assignment_id,)).fetchall()]


def test_admin_history_uses_assignment_metadata_for_only_the_selected_organization(lineage_db):
    lineage_db.execute("INSERT INTO assessments VALUES (43,1,100)")
    rows = unbound_admin_rows(lineage_db, [10])
    assert [row["assignment_id"] for row in rows] == [42, 41]
    assert rows[0]["assignment_status"] == "active"
    assert rows[1]["assignment_status"] == "revoked" and rows[1]["revoked_at"]
    assert all("cycle_id" not in row and "assessment_id" not in row for row in rows)
    assert [row["assignment_id"] for row in unbound_admin_rows(lineage_db, [20])] == [44]


def test_old_cycle_cannot_prove_scope_when_confirmation_precedes_the_binding(lineage_db):
    assert _confirmation_ids(lineage_db, 42) == [5]
    assert _confirmation_ids(lineage_db, 41) == [1, 2, 4]
    assert _confirmation_ids(lineage_db, 44) == [3]
    assert lineage_db.execute("SELECT COUNT(*) AS n FROM m5_cycles").fetchone()["n"] == 1


def test_only_the_exact_assessment_can_prove_the_previous_confirmation(lineage_db):
    lineage_db.execute("INSERT INTO assessments VALUES (41,1,101), (42,7,102)")
    assert _confirmation_ids(lineage_db, 42) == [5]
    lineage_db.execute("UPDATE assessments SET owner_user_id=1 WHERE assignment_id=42")
    assert _confirmation_ids(lineage_db, 42) == [2, 5]
    assert _confirmation_ids(lineage_db, 44) == [3]
