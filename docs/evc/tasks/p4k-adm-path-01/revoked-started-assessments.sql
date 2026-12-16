-- P4K-ADM-PATH-01. Использовать на согласованной БД с правами чтения.
-- Точный assignment_id и согласованный владелец обязательны для обеих веток.
-- started_at может быть NULL, если команда старта была принята до предъявления.
-- Сопоставьте started_at_utc и revoked_at_utc при разборе последовательности.
BEGIN TRANSACTION READ ONLY;

WITH revoked AS (
    SELECT id, organization_id, recipient_user_id, revoked_at
    FROM organization_assessment_assignments
    WHERE status='revoked' AND revoked_at IS NOT NULL
)
SELECT revoked.id AS assignment_id, revoked.organization_id, revoked.revoked_at AS revoked_at_utc,
       'assessment' AS runtime_kind, assessment.assessment_id::text AS runtime_id,
       assessment.status AS runtime_status, assessment.started_at AT TIME ZONE 'UTC' AS started_at_utc
FROM revoked
JOIN assessments assessment ON assessment.assignment_id=revoked.id
    AND assessment.owner_user_id=revoked.recipient_user_id
WHERE assessment.started_at IS NOT NULL OR assessment.closed_at IS NOT NULL
   OR assessment.continue_requested
   OR assessment.status IN ('waiting','active','between','collection_closed')
UNION ALL
SELECT revoked.id, revoked.organization_id, revoked.revoked_at,
       'legacy_cycle', cycle.cycle_id::text, cycle.status, cycle.started_at AT TIME ZONE 'UTC'
FROM revoked
JOIN m5_cycles cycle ON cycle.assignment_id=revoked.id
    AND cycle.owner_user_id=revoked.recipient_user_id AND cycle.organization_id=revoked.organization_id
WHERE cycle.usage_scope='assessment'
  AND (cycle.started_at IS NOT NULL OR cycle.status IS DISTINCT FROM 'prepared')
ORDER BY revoked_at_utc DESC, assignment_id, runtime_kind, runtime_id;

COMMIT;
