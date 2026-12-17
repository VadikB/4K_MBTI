-- P4K-ADM-PATH-01. Использовать на согласованной БД с правами чтения.
-- Результат включает подтверждённые стадии до отзыва и ambiguous_history для разбора.
-- Отзывы до принятия старта исключены. Cycle без assignment_id не атрибутируется.
BEGIN TRANSACTION READ ONLY;

WITH revoked AS (
    SELECT id, organization_id, recipient_user_id, revoked_at
    FROM organization_assessment_assignments
    WHERE status = 'revoked'
), evidence AS (
    SELECT revoked.id AS assignment_id, revoked.organization_id, revoked.revoked_at AS revoked_at_utc,
           'assessment' AS runtime_kind, assessment.assessment_id::text AS runtime_id,
           assessment.status AS runtime_status,
           LEAST(assessment.started_at, (
               SELECT MIN(situation.presented_at)
               FROM assessment_situations situation
               WHERE situation.assessment_id = assessment.assessment_id
           )) AT TIME ZONE 'UTC' AS started_at_utc,
           -- start и next на позиции 0 принимают переход к первой ситуации.
           (SELECT MIN(action.created_at)
            FROM assessment_actions action
            WHERE action.assessment_id = assessment.assessment_id
              AND action.request_json->>'kind' IN ('start', 'next')
              AND action.request_json->>'expected_position' = '0'
           ) AT TIME ZONE 'UTC' AS start_accepted_at_utc,
           assessment.closed_at AT TIME ZONE 'UTC' AS closed_at_utc,
           assessment.close_reason,
           assessment.owner_user_id = revoked.recipient_user_id AS scope_confirmed,
           assessment.position = 0 AND NOT assessment.continue_requested AND (
               (assessment.status IN ('awaiting_profile', 'planned', 'preparing', 'ready')
                AND assessment.closed_at IS NULL)
               OR (assessment.status = 'collection_closed' AND assessment.close_reason = 'assignment_revoked'
                   AND (assessment.closed_at AT TIME ZONE 'UTC') >= revoked.revoked_at)
           ) AS preparation_only
    FROM revoked
    JOIN assessments assessment ON assessment.assignment_id = revoked.id

    UNION ALL

    SELECT revoked.id, revoked.organization_id, revoked.revoked_at,
           'legacy_cycle', cycle.cycle_id::text, cycle.status, cycle.started_at AT TIME ZONE 'UTC',
           NULL::timestamp, cycle.collection_closed_at AT TIME ZONE 'UTC', cycle.close_reason,
           cycle.owner_user_id = revoked.recipient_user_id AND cycle.organization_id = revoked.organization_id,
           cycle.status = 'prepared' AND cycle.collection_closed_at IS NULL
    FROM revoked
    JOIN m5_cycles cycle ON cycle.assignment_id = revoked.id
    WHERE cycle.usage_scope = 'assessment'
), classified AS (
    SELECT evidence.*,
           CASE
               WHEN scope_confirmed IS NOT TRUE OR revoked_at_utc IS NULL
                    OR started_at_utc >= revoked_at_utc
                    OR (close_reason = 'assignment_revoked' AND closed_at_utc < revoked_at_utc)
                   THEN 'ambiguous_history'
               WHEN closed_at_utc < revoked_at_utc AND close_reason IS DISTINCT FROM 'assignment_revoked'
                    AND COALESCE(started_at_utc, start_accepted_at_utc) <= closed_at_utc
                   THEN 'completed_before_revocation'
               WHEN started_at_utc < revoked_at_utc
                   THEN 'started_before_revocation'
               WHEN start_accepted_at_utc < revoked_at_utc
                   THEN 'start_accepted_before_presentation'
               WHEN preparation_only AND start_accepted_at_utc IS NULL
                   THEN 'before_start'
               ELSE 'ambiguous_history'
           END AS revocation_phase
    FROM evidence
)
SELECT assignment_id, organization_id, revoked_at_utc, runtime_kind, runtime_id, runtime_status, started_at_utc,
       revocation_phase, start_accepted_at_utc, closed_at_utc, close_reason
FROM classified
WHERE revocation_phase <> 'before_start'
ORDER BY revoked_at_utc DESC NULLS LAST, assignment_id, runtime_kind, runtime_id;

COMMIT;
