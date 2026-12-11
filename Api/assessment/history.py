"""Read the timing and sessions recorded in historical assessment data."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from math import ceil
from typing import Any
from uuid import UUID


def _remaining_collecting_seconds(connection, cycle: dict[str, Any]) -> Decimal:
    """Return the precise budget remainder for server-side decisions."""
    consumed = connection.execute(
        """
        SELECT COALESCE(SUM(EXTRACT(EPOCH FROM (COALESCE(ended_at,clock_timestamp())-started_at))),0) AS value
        FROM m5_cycle_time_intervals WHERE cycle_db_id=%s AND interval_type='collecting'
        """,
        (cycle["id"],),
    ).fetchone()["value"]
    return int(cycle["time_budget_seconds"]) - consumed



def read_cycle(connection, cycle_id: str) -> dict[str, Any]:
    cycle = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s", (UUID(cycle_id),)).fetchone()
    if not cycle:
        raise ValueError("M7_CYCLE_NOT_FOUND")
    sessions = connection.execute(
        "SELECT * FROM m5_cycle_sessions WHERE cycle_db_id=%s ORDER BY ordinal", (cycle["id"],)
    ).fetchall()
    result = dict(cycle)
    result["sessions"] = [dict(x) for x in sessions]
    remaining_exact = _remaining_collecting_seconds(connection, cycle)
    result["consumed_seconds"] = int(cycle["time_budget_seconds"] - remaining_exact)
    # Keep the public integer projection positive until the exact budget is spent.
    # Admission compares the precise sum in _can_continue, never this UI value.
    result["remaining_seconds"] = max(0, ceil(remaining_exact))
    result["calendar_deadline"] = (
        cycle["started_at"] + timedelta(seconds=int(cycle["calendar_window_seconds"]))
        if cycle["started_at"] else None
    )
    return result



def read_cycle_record(connection, cycle_id: str) -> dict:
    row = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s", (UUID(str(cycle_id)),)).fetchone()
    if row is None:
        raise ValueError("M7_CYCLE_NOT_FOUND")
    return dict(row)


def read_c46(connection, cycle_id: str) -> dict:
    from Api.m7_completion_repository import read_c46 as read_saved_c46

    cycle = read_cycle_record(connection, cycle_id)
    return read_saved_c46(connection, cycle["id"])
