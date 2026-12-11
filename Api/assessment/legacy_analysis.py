"""Read-only статус прежнего итогового анализа Session."""
from Api.database import get_connection

def get_status(*, session_id: int, user_id: int) -> dict | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT
                job.operation_id,
                job.session_id,
                job.status,
                job.progress_percent,
                job.current_step,
                job.attempts,
                job.max_attempts,
                job.error_code,
                job.error_message,
                job.retryable,
                job.created_at,
                job.updated_at,
                job.completed_at,
                session.status AS session_status
            FROM assessment_analysis_jobs job
            JOIN user_sessions session ON session.id = job.session_id
            WHERE job.session_id = %s
              AND job.user_id = %s
            ORDER BY job.created_at DESC
            LIMIT 1
            """,
            (session_id, user_id),
        ).fetchone()
    return dict(row) if row is not None else None
