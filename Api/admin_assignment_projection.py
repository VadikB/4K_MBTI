"""Assignment metadata for admin history independently of the execution runtime."""

from Api.assessment import research


def unbound_admin_rows(connection, organization_ids):
    return connection.execute("""
        SELECT assignment.organization_id, assignment.recipient_user_id,
               assignment.id AS assignment_id, assignment.assignment_ref,
               assignment.status AS assignment_status, assignment.created_at AS assignment_created_at,
               assignment.revoked_at
        FROM organization_assessment_assignments assignment
        WHERE assignment.organization_id=ANY(%s) AND assignment.assignment_ref<>%s
          AND EXISTS (
              SELECT 1 FROM organization_assessment_source_bindings binding
              WHERE binding.assignment_id=assignment.id
          )
          AND NOT EXISTS (SELECT 1 FROM assessments a WHERE a.assignment_id=assignment.id)
        ORDER BY assignment.id DESC
    """, (organization_ids, research.ASSIGNMENT_REF)).fetchall()
