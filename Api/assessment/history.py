"""Read the timing and sessions recorded in historical assessment data."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from math import ceil
from typing import Any
from uuid import UUID
from Api import m7_planning_repository
from Api.m5_case_runtime import checksum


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


def _composition(connection,cycle):
    from Api.m7_route_replacement import replacement_metadata
    sessions=[dict(x) for x in connection.execute('SELECT * FROM m5_cycle_sessions WHERE cycle_db_id=%s ORDER BY ordinal',(cycle['id'],)).fetchall()]
    situations=[dict(x) for x in connection.execute("""SELECT s.id,s.assessment_situation_id,s.session_db_id,s.status,s.snapshot_json,s.scenario_ended_at,s.closed_at,
        h.handoff_id,h.envelope_checksum,h.boundary_sequence FROM m5_assessment_situations s
        LEFT JOIN LATERAL(SELECT * FROM m5_c45_handoffs x WHERE x.assessment_situation_db_id=s.id AND x.mode='final' ORDER BY x.created_at DESC LIMIT 1) h ON TRUE
        WHERE s.cycle_db_id=%s ORDER BY s.id""",(cycle['id'],)).fetchall()]
    replacement = replacement_metadata(connection, cycle['id'])
    dispositions = {item['assessment_situation_id']: item['disposition']
        for position in replacement['positions'] for item in position['history']}
    has_route = bool(replacement['positions'])
    for situation in situations:
        situation['route_disposition'] = dispositions.get(
            str(situation['assessment_situation_id']),
            'unattached_candidate' if has_route else 'legacy_current',
        )
    identity={'cycle_id':str(cycle['cycle_id']),'target_set_checksum':cycle['target_set_checksum'],
        'sessions':[{'session_id':str(x['session_id']),'ordinal':x['ordinal']} for x in sessions],
        'situations':[{'assessment_situation_id':str(x['assessment_situation_id']),'session_db_id':x['session_db_id'],
            'handoff_id':str(x['handoff_id']) if x['handoff_id'] else None,'handoff_checksum':x['envelope_checksum'],
            'route_disposition':x['route_disposition']} for x in situations], 'route': replacement}
    return sessions,situations,identity,checksum(identity)


def saved_cycle_plan(connection, cycle: dict) -> tuple[dict, list[dict]] | None:
    try:
        saved = m7_planning_repository.read_plan(connection, str(cycle["cycle_id"]))
    except ValueError:
        # A missing/invalid saved plan is unknown, never a materialized-AS fallback.
        return None
    content = saved["content_json"]
    route = content.get("route") if isinstance(content, dict) else None
    if (saved["cycle_db_id"] != cycle["id"] or not isinstance(route, list) or not route
            or not all(isinstance(item, dict) for item in route)
            or saved["profile_ref_json"] != cycle["profile_ref_json"]):
        return None
    return saved, route


def read_status(connection,cycle_id):
    cycle=read_cycle_record(connection,cycle_id);state=read_cycle(connection,cycle_id)
    latest=connection.execute('SELECT status FROM m7_c46_revisions WHERE cycle_db_id=%s ORDER BY revision_no DESC LIMIT 1',(cycle['id'],)).fetchone()
    plan = saved_cycle_plan(connection, cycle)
    completed, total = None, None
    if plan is not None:
        _, route = plan
        total = len(route)
        completed = connection.execute("""SELECT COUNT(*) AS completed FROM m7_route_positions
            WHERE cycle_db_id=%s AND state='completed'""", (cycle['id'],)).fetchone()['completed']
    return {'cycle_id':cycle_id,'collection_status':cycle['status'],'processing_status':('processing' if cycle['status']=='collection_closed' else cycle['status']),
        'remaining_seconds':state['remaining_seconds'],'calendar_deadline':state['calendar_deadline'],'close_reason':cycle['close_reason'],
        'c46_status':latest['status'] if latest else None,'can_continue':False,
        'route_progress':{'completed':completed,'total':total}}


def read_return_state(connection, *, cycle_id: str, owner_user_id: int) -> dict:
    cycle = read_cycle_record(connection, cycle_id)
    if int(cycle["owner_user_id"]) != int(owner_user_id):
        raise ValueError("M7_CYCLE_NOT_FOUND")
    return {"cycle_id": cycle_id, "collection_status": cycle["status"],
            "allowed_action": "historical", "next_action": None}
