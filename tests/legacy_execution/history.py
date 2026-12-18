"""Проверка сохранённого плана исторического Cycle."""

from . import m7_planning_repository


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
