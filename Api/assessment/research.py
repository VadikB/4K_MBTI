"""Изолированное исследовательское назначение №06 на TEST."""
import os

from Api import config

ASSIGNMENT_REF = 'specialist-23-research-06'


def test_contour():
    return (config.DEPLOYMENT_PUBLIC_ORIGIN == 'https://test.4k-assistant.ru'
            and config.settings.db_name == 'agent4k_test')


def marked(row):
    return (row.get('plan_json') or {}).get('test_research') == ASSIGNMENT_REF


def enabled(row):
    return marked(row) and test_contour() and os.getenv('P4K_DISABLE_RESEARCH_06') != '1'


def owner_entry(connection, owner_id):
    if not test_contour() or os.getenv('P4K_DISABLE_RESEARCH_06') == '1':
        return None
    row = connection.execute("""SELECT a.assessment_id,a.assignment_id,a.status
        FROM assessments a JOIN organization_assessment_assignments q ON q.id=a.assignment_id
        WHERE a.owner_user_id=%s AND q.recipient_user_id=%s AND q.assignment_ref=%s
          AND q.status='active' AND q.revoked_at IS NULL AND a.plan_json->>'test_research'=%s
        ORDER BY a.created_at DESC LIMIT 1""", (owner_id, owner_id, ASSIGNMENT_REF, ASSIGNMENT_REF)).fetchone()
    return dict(row, assessment_id=str(row['assessment_id'])) if row else None


def advisory(result):
    from Api.m5_situation_review_policy import rule

    issues = result.get('issues') or []
    if (result.get('unresolved') or not issues
            or any(issue.get('criterion') != 'materials' for issue in issues)):
        return result
    return {**result, 'admitted': True, 'status': 'admitted_with_context_issue',
            'research_review': rule('advisory'), 'standard_admitted': False}
