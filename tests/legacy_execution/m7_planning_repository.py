"""Чтение плана исторического Cycle для контрактных проверок."""

from uuid import UUID

from Api.m5_case_runtime import checksum


def read_plan(connection, cycle_id: str) -> dict:
    row=connection.execute("""SELECT p.*,c.cycle_id,c.status AS cycle_status,c.time_budget_seconds,c.calendar_window_seconds,
        r.id AS revision_id,r.revision_no,r.content_json,r.content_checksum
        FROM m7_cycle_plans p JOIN m5_cycles c ON c.id=p.cycle_db_id
        JOIN LATERAL (SELECT * FROM m7_plan_revisions WHERE plan_id=p.id ORDER BY revision_no DESC LIMIT 1) r ON TRUE
        WHERE c.cycle_id=%s""",(UUID(cycle_id),)).fetchone()
    if not row: raise ValueError("M7_PLAN_NOT_FOUND")
    if checksum(row["content_json"]) != row["content_checksum"]: raise ValueError("CHECKSUM_MISMATCH")
    return dict(row)
