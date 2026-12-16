"""Доступ к сохранённым данным исследовательского назначения на TEST."""
from Api import config

ASSIGNMENT_REF = 'specialist-23-research-06'


def test_contour():
    return (config.DEPLOYMENT_PUBLIC_ORIGIN == 'https://test.4k-assistant.ru'
            and config.settings.db_name == 'agent4k_test')


def marked(row):
    return (row.get('plan_json') or {}).get('test_research') == ASSIGNMENT_REF


def closed_owner_entry(connection, owner_id):
    if not test_contour():
        return None
    row = connection.execute("""SELECT a.assessment_id,a.closed_at
        FROM assessments a JOIN organization_assessment_assignments q ON q.id=a.assignment_id
        WHERE a.owner_user_id=%s AND q.recipient_user_id=%s AND q.assignment_ref=%s
          AND q.status='active' AND q.revoked_at IS NULL AND a.plan_json->>'test_research'=%s
          AND a.status='collection_closed'
        ORDER BY a.created_at DESC LIMIT 1""", (owner_id, owner_id, ASSIGNMENT_REF, ASSIGNMENT_REF)).fetchone()
    return dict(row, assessment_id=str(row['assessment_id'])) if row else None
