"""Availability of a withdrawn execution path, independent of stored publication status."""

ERROR = "SPECIALIST_DIALOGUE_RETIRED"
_CODE = "specialist_pilot"
_VERSION = "2.3"


def retired(program):
    if not program:
        return False
    return (program.get("program_code", program.get("code")),
            program.get("program_version", program.get("version"))) == (_CODE, _VERSION)


def require_available(program):
    if retired(program):
        raise ValueError(ERROR)


def unavailable(row):
    """Only unfinished collections are suspended. Results retain their original binding."""
    program = (row.get("plan_json") or {}).get("program") or row
    return row.get("status") != "collection_closed" and retired(program)


def retired_sql(alias):
    """Predicate for an assessments row, including the period before plan freeze."""
    if not alias.isidentifier():
        raise ValueError("ASSESSMENT_SQL_ALIAS_INVALID")
    return f"""EXISTS (SELECT 1 FROM assessment_program_definitions retired_program
        WHERE retired_program.id={alias}.program_definition_id
          AND retired_program.code='{_CODE}' AND retired_program.version='{_VERSION}')"""


def active_sql(alias):
    from Api.assessment.one_reply import permitted_sql
    return f"(({alias}.status='collection_closed' OR NOT {retired_sql(alias)}) AND {permitted_sql(alias)})"
