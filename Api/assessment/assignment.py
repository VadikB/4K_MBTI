"""Assignment-owned assessment identity and immutable plan for PM-03/PM-04."""

from __future__ import annotations

import json
from uuid import uuid4

from Api import m5_one_reply_catalog
from Api.assessment import one_reply, one_reply_presentation, participant_opening, research, retirement
from Api.m5_case_runtime import checksum
from Api.pilot_plan_admission import PUBLISHER_CONTRACT


_ORDINARY_PROGRAMS = frozenset({"specialist_pilot", "student_pilot"})
_AS_VERSION = "2.7.1"
_AS_CHECKSUM = "3be97d28812b471dcbeeb8e161b7993e64509deef441e1b61ab88e86b5be2a4a"
_M6_VERSION = "3.8.3"
_M6_CHECKSUM = "f216d3c1d3558c8e4f70db8198e5c6103d5d8af0efa0a1b5f08b16def2bd3021"


# Shared identity check for cabinet reads. Current membership is a separate access decision.
CABINET_BINDING_JOINS_SQL = """JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
JOIN assessment_program_definitions program ON program.id=a.program_definition_id
LEFT JOIN assessment_personalized_profiles profile ON profile.id=a.profile_id"""
CABINET_BINDING_SQL = """a.owner_user_id=assignment.recipient_user_id
    AND program.status IN ('published','retired')
    AND program.assignment_ref=assignment.assignment_ref
    AND program.catalog_version_id=a.catalog_version_id
    AND program.definition_checksum=a.program_checksum
    AND CASE WHEN a.plan_json IS NULL THEN EXISTS (
        SELECT 1 FROM organization_assessment_source_bindings b
        WHERE b.assignment_id=a.assignment_id
          AND b.assessment_configuration_id=program.assessment_configuration_id
    ) ELSE a.plan_json->'program'->>'id'=program.id::text
        AND a.plan_json->'program'->>'checksum'=a.program_checksum
        AND a.plan_json->'program'->>'version'=program.version
        AND a.plan_json->'program'->>'code'=program.code
        AND a.plan_json->'catalog'->>'db_id'=a.catalog_version_id::text
        AND a.plan_json->'profile'->>'id'=a.profile_id::text
        AND a.plan_json->'profile'->>'checksum'=profile.checksum
        AND profile.user_id=a.owner_user_id AND profile.organization_id=assignment.organization_id
        AND profile.frozen_at IS NOT NULL END"""
PLAN_ROUTE_SQL = """CASE WHEN jsonb_typeof(a.plan_json->'route')='array'
    THEN a.plan_json->'route' END"""
PLAN_CASE_VALID_SQL = """COALESCE(item->'case'->>'id','') <> ''
    AND COALESCE(item->'case'->>'version','') <> ''"""


def ensure_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS assessments (
        assessment_id UUID PRIMARY KEY,
        assignment_id BIGINT NOT NULL UNIQUE REFERENCES organization_assessment_assignments(id) ON DELETE RESTRICT,
        owner_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        program_definition_id BIGINT NOT NULL REFERENCES assessment_program_definitions(id) ON DELETE RESTRICT,
        program_checksum TEXT NOT NULL,
        catalog_version_id BIGINT NOT NULL REFERENCES m5_catalogs(id) ON DELETE RESTRICT,
        profile_id BIGINT REFERENCES assessment_personalized_profiles(id) ON DELETE RESTRICT,
        plan_json JSONB,
        plan_checksum TEXT,
        position INTEGER NOT NULL DEFAULT 0 CHECK (position >= 0),
        status TEXT NOT NULL DEFAULT 'awaiting_profile',
        elapsed_seconds INTEGER NOT NULL DEFAULT 0 CHECK (elapsed_seconds >= 0),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT assessment_plan_state CHECK (
            (status = 'awaiting_profile' AND profile_id IS NULL AND plan_json IS NULL AND plan_checksum IS NULL)
            OR (status = 'planned' AND profile_id IS NOT NULL AND plan_json IS NOT NULL AND plan_checksum IS NOT NULL)
        )
    )""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_assessment_plan_change()
        RETURNS trigger AS $$ BEGIN
            IF (NEW.assessment_id,NEW.assignment_id,NEW.owner_user_id,NEW.program_definition_id,
                NEW.program_checksum,NEW.catalog_version_id,NEW.created_at) IS DISTINCT FROM
               (OLD.assessment_id,OLD.assignment_id,OLD.owner_user_id,OLD.program_definition_id,
                OLD.program_checksum,OLD.catalog_version_id,OLD.created_at)
                OR (OLD.plan_json IS NOT NULL AND (NEW.profile_id,NEW.plan_json,NEW.plan_checksum) IS DISTINCT FROM
                    (OLD.profile_id,OLD.plan_json,OLD.plan_checksum)) OR NEW.elapsed_seconds < OLD.elapsed_seconds THEN
                RAISE EXCEPTION 'Assessment identity, frozen plan and elapsed time are protected';
            END IF;
            RETURN NEW;
        END $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS assessment_plan_immutable ON assessments")
    connection.execute("""CREATE TRIGGER assessment_plan_immutable BEFORE UPDATE ON assessments
        FOR EACH ROW EXECUTE FUNCTION prevent_assessment_plan_change()""")

    from Api.assessment.storage import ensure_schema as ensure_runtime_schema
    ensure_runtime_schema(connection)


def schema_available(connection) -> bool:
    row = connection.execute("SELECT to_regclass(current_schema()||'.assessments') AS relation").fetchone()
    return bool(row and row.get("relation"))


def supports_program(program: dict) -> bool:
    refs = program.get("source_refs_json")
    if not isinstance(refs, dict):
        return False
    if "assessment_execution" not in refs:
        snapshot = refs.get("pilot_plan_admission")
        if (program.get("assignment_ref") != "student-pilot" or not isinstance(snapshot, dict)
                or snapshot.get("contract") != PUBLISHER_CONTRACT):
            return False
    try:
        execution = _execution(program)
        route = execution["route"]
        if not isinstance(route, list) or not route or not isinstance(execution["catalog_checksum"], str):
            return False
        if not execution["catalog_checksum"].strip() or not all(
            isinstance(item, dict) and all(isinstance(item.get(key), str) and item[key].strip()
                                          for key in ("id", "version", "checksum")) for item in route
        ):
            return False
        timing = execution["timing"]
        return (len({(item["id"], item["version"]) for item in route}) == len(route)
                and all(type(timing[key]) is int and timing[key] > 0
                        for key in ("time_budget_seconds", "calendar_window_seconds")))
    except (ValueError, KeyError, TypeError, OSError):
        return False


def record_assignment(connection, assignment: dict, program: dict | None) -> None:
    """Record the Assessment in the transaction that creates its assignment."""
    from Api.assessment_programs import assignable

    if assignment["assignment_ref"] == research.ASSIGNMENT_REF:
        raise ValueError("ASSESSMENT_RESEARCH_ASSIGNMENT_DISABLED")
    if not program or not assignable(program):
        raise ValueError("PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS")
    if one_reply.selected(program):
        one_reply.require_program_environment(connection, one_reply.package_version(program))
    connection.execute("""INSERT INTO assessments
        (assessment_id,assignment_id,owner_user_id,program_definition_id,program_checksum,catalog_version_id)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (uuid4(), assignment["id"], assignment["recipient_user_id"], program["program_definition_id"],
         program["definition_checksum"], program["catalog_version_id"]))


def _verified_program(connection, assessment: dict, binding: dict) -> dict:
    from Api.assessment_programs import definition_checksum

    program = connection.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                 (assessment["program_definition_id"],)).fetchone()
    roles = [row["role_profile_version_id"] for row in connection.execute("""SELECT role_profile_version_id
        FROM assessment_program_allowed_roles WHERE program_definition_id=%s""",
        (assessment["program_definition_id"],)).fetchall()]
    if not program or program["status"] not in ("published", "retired") or (
        program["assessment_configuration_id"] != binding["assessment_configuration_id"]
        or program["catalog_version_id"] != assessment["catalog_version_id"]
        or binding["role_profile_version_id"] not in roles
    ):
        raise ValueError("ASSESSMENT_PROGRAM_SCOPE_MISMATCH")
    actual = definition_checksum(code=program["code"], version=program["version"], name=program["name"],
        assignment_ref=program["assignment_ref"], mode=program["mode"],
        configuration_id=program["assessment_configuration_id"], role_version_ids=roles,
        catalog_version_id=program["catalog_version_id"], source_refs=program["source_refs_json"])
    if actual != program["definition_checksum"] or actual != assessment["program_checksum"]:
        raise ValueError("ASSESSMENT_PROGRAM_CHECKSUM_MISMATCH")
    return program


def _execution(program: dict) -> dict:
    refs = program["source_refs_json"]
    if "assessment_execution" in refs:
        execution = refs["assessment_execution"]
        if (not isinstance(execution, dict) or type(execution.get("schema_version")) is not int
                or execution["schema_version"] != 1):
            raise ValueError("ASSESSMENT_PLAN_VERSION_UNSUPPORTED")
        if one_reply.selected(program) or "execution" in execution or "admission" in execution:
            one_reply.validate(program, execution)
        return execution
    # The current Student publication already has an immutable ordered route
    # and effective timing. Project that data without changing the publication.
    from Api.pilot_plan_admission import validate_snapshot

    design = validate_snapshot(refs["pilot_plan_admission"])
    return {
        "route": [{"id": item["case_id"], "version": item["version"], "checksum": item["admitted_checksum"]}
                  for item in design["proposed_primary_route"]],
        "timing": design["timing_basis"],
        "catalog_checksum": design["catalog_ref"]["manifest_checksum"],
    }


def _route(connection, *, catalog: dict, execution: dict, role: dict,
           compiled: bool = False, student: bool = False) -> list[dict]:
    members = connection.execute("""SELECT member.id,member.case_id,member.case_version,member.base_role,
            member.content_json,member.content_checksum
        FROM m5_catalog_case_versions catalog_member
        JOIN m5_case_versions member ON member.id=catalog_member.case_version_id
        WHERE catalog_member.catalog_db_id=%s""", (catalog["id"],)).fetchall()
    bank = {(member["case_id"], member["case_version"]): member for member in members}
    entries = execution["route"]
    references = [(item["id"], item["version"]) for item in entries]
    if not references or len(set(references)) != len(references) or set(references) - bank.keys():
        raise ValueError("ASSESSMENT_ROUTE_INVALID")
    scenario_path = None
    if student:
        from Api.cycle_execution_manifest import ROOT, battery_scenario_path
        manifest = catalog["manifest"]
        scenario_ref = manifest.get("scenario_ref")
        if not scenario_ref:
            raise ValueError("ASSESSMENT_STUDENT_SCENARIO_REQUIRED")
        try:
            scenario_path = ROOT / battery_scenario_path(manifest["package_ref"]["version"], scenario_ref)
        except (KeyError, TypeError) as exc:
            raise ValueError("ASSESSMENT_STUDENT_SCENARIO_INVALID") from exc
    route = []
    for item in entries:
        case = bank[item["id"], item["version"]]
        source = case["content_json"]
        if checksum(source) != case["content_checksum"] or item["checksum"] != case["content_checksum"]:
            raise ValueError("ASSESSMENT_CASE_CHECKSUM_MISMATCH")
        if case["base_role"] != role["code"]:
            raise ValueError("ASSESSMENT_CASE_ROLE_MISMATCH")
        targets = connection.execute("""SELECT indicator_id,m2_version,skill_id,component_id,target_json
            FROM m5_case_targets WHERE case_version_id=%s ORDER BY display_order""", (case["id"],)).fetchall()
        if not targets:
            raise ValueError("ASSESSMENT_CASE_TARGETS_REQUIRED")
        entry = {"case": {**item, "db_id": case["id"]}, "source": source, "targets": targets}
        scenario = None
        if scenario_path:
            from Api.assessment.addressing import compile_policy
            from Api.m5_battery_contract import load_scenario
            try:
                scenario = load_scenario(source, scenario_path, pilot=True)
            except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("ASSESSMENT_STUDENT_SCENARIO_INVALID") from exc
            entry['material_addressing'] = compile_policy(scenario)
        if "execution" in execution:
            entry["reply"] = entry["case"].pop("reply")
            if [x["target_json"] for x in targets] != source["passport"]["Цели"]["Наблюдаемость"]:
                raise ValueError("ASSESSMENT_TARGET_MISMATCH")
        elif compiled:
            from Api.assessment.compiled_as import freeze
            entry["as_structure"] = freeze(source, scenario)
        route.append(entry)
    return route


def _standard_mechanism() -> dict:
    from Api.assessment.m6_input import prompt_package
    from Api.assessment.passport import prompts

    try:
        as_ref = prompts(_AS_VERSION)["ref"]
    except FileNotFoundError as exc:
        raise ValueError("ASSESSMENT_PROMPT_PACKAGE_MISSING") from exc
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("ASSESSMENT_PROMPT_PACKAGE_INVALID") from exc
    if as_ref["checksum"] != _AS_CHECKSUM:
        raise ValueError("ASSESSMENT_PROMPT_CHECKSUM_MISMATCH")
    try:
        m6_ref = prompt_package(_M6_VERSION)["ref"]
    except FileNotFoundError as exc:
        raise ValueError("M6_PROMPT_PACKAGE_MISSING") from exc
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("M6_PROMPT_PACKAGE_INVALID") from exc
    if m6_ref["checksum"] != _M6_CHECKSUM:
        raise ValueError("M6_PROMPT_CHECKSUM_MISMATCH")
    return {"as_prompt_package": as_ref, "m6_mechanism": m6_ref}


def freeze_confirmed(connection, *, assignment_id: int, owner_user_id: int, profile_id: int,
                     w02_assigned_role: bool = False) -> None:
    from Api.m5_catalog_integrity import catalog_readback
    from Api.participant_profile import profile_for_start

    if not schema_available(connection):
        return
    row = connection.execute("""SELECT a.*, assignment.assignment_ref, p.code, p.version FROM assessments a
        JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
        JOIN assessment_program_definitions p ON p.id=a.program_definition_id
        WHERE a.assignment_id=%s AND a.owner_user_id=%s
          AND assignment.status='active' AND assignment.revoked_at IS NULL FOR UPDATE OF a""",
        (assignment_id, owner_user_id)).fetchone()
    if row is None:
        return
    if row["status"] != "collection_closed":
        retirement.require_available(row)
    if row["plan_json"] is not None:
        if profile_id != row["profile_id"] or checksum(row["plan_json"]) != row["plan_checksum"]:
            raise ValueError("ASSESSMENT_FROZEN_PLAN_MISMATCH")
        return
    if row["assignment_ref"] == research.ASSIGNMENT_REF:
        raise ValueError("ASSESSMENT_RESEARCH_ASSIGNMENT_DISABLED")
    profile = profile_for_start(connection, user_id=owner_user_id, profile_id=profile_id)
    binding = connection.execute("""SELECT * FROM organization_assessment_source_bindings
        WHERE assignment_id=%s ORDER BY id DESC LIMIT 1""", (assignment_id,)).fetchone()
    if not binding or (profile["assessment_configuration_id"], profile["role_profile_version_id"]) != (
        binding["assessment_configuration_id"], binding["role_profile_version_id"]
    ):
        raise ValueError("ASSESSMENT_PROFILE_SCOPE_MISMATCH")
    program = _verified_program(connection, row, binding)
    execution = _execution(program)
    common_mechanism = program["code"] in _ORDINARY_PROGRAMS and supports_program(program)
    if one_reply.selected(program):
        one_reply.require_program_environment(connection, one_reply.package_version(program))
        mechanism = {**execution["mechanism"], "execution": execution["execution"], "admission": execution["admission"]}
    else:
        mechanism = _standard_mechanism() if common_mechanism else {}
    catalog = catalog_readback(connection, row["catalog_version_id"])
    if catalog["manifest_checksum"] != execution["catalog_checksum"]:
        raise ValueError("ASSESSMENT_CATALOG_CHECKSUM_MISMATCH")
    timing = {key: execution["timing"][key] for key in ("time_budget_seconds", "calendar_window_seconds")}
    if any(type(value) is not int or value <= 0 for value in timing.values()):
        raise ValueError("ASSESSMENT_PROGRAM_TIMING_INVALID")
    role = connection.execute("""SELECT profile.code,version.id,version.version,version.checksum,
            version.definition_json->'description'->>'name' AS name
        FROM assessment_role_profile_versions version
        JOIN assessment_role_profiles profile ON profile.id=version.role_profile_id
        WHERE version.id=%s""", (binding["role_profile_version_id"],)).fetchone()
    from Api.m8_descriptive_report import freeze_w02_wire

    content = profile["content_json"]
    wire = freeze_w02_wire(content)
    if (one_reply.package_version(program) == m5_one_reply_catalog.RELEASE_PACKAGE_VERSION
            and wire.get("m8_descriptive_wire") != execution["m8_descriptive_wire"]):
        raise ValueError("ONE_REPLY_RELEASE_W02_WIRE_REQUIRED")
    plan = {
        "schema_version": 1,
        **mechanism,
        **wire,
        "program": {"id": program["id"], "code": program["code"], "version": program["version"],
                    "checksum": row["program_checksum"]},
        "catalog": {"db_id": catalog["id"], "id": catalog["catalog_id"], "version": catalog["catalog_version"],
                    "checksum": catalog["manifest_checksum"], "package": catalog["manifest"]["package_ref"],
                    "m2_checksum": catalog["manifest"]["m2_checksum"]},
        "profile": {"id": profile["id"], "checksum": profile["checksum"], "content": content,
                    "content_checksum": checksum(content),
                    "sources": {key: profile[key + "_version_id"]
                                for key in ("organization_context", "role_profile", "user_context")}},
        "role": dict(role),
        "route": _route(connection, catalog=catalog, execution=execution, role=role,
                        compiled=common_mechanism, student=common_mechanism and program["code"] == "student_pilot"),
        "timing": timing,
    }
    if one_reply.selected(program):
        from Api.assessment import submission
        from Api.assessment.one_reply_templates import W02_ROLE, W02_VERSION, assigned_role, preflight, prompts

        plan.update(submission.freeze())
        if submission.enabled(plan):
            plan[participant_opening.FIELD] = participant_opening.CONTRACT
        from Api.m5_catalog_integrity import publication_plan
        ref = plan["catalog"]["package"]
        if (ref["id"], ref["version"]) != (execution["package"]["id"], execution["package"]["version"]):
            raise ValueError("ASSESSMENT_PACKAGE_MISMATCH")
        package = connection.execute("SELECT package_db_id FROM m5_catalogs WHERE id=%s",
                                     (catalog["id"],)).fetchone()
        audit = publication_plan(connection, package_db_id=package["package_db_id"],
                                 case_version_ids=catalog["manifest"]["case_version_ids"], usage_scope="assessment")
        if audit["package_checksum"] != ref["checksum"] or audit["m2_checksum"] != plan["catalog"]["m2_checksum"]:
            raise ValueError("ASSESSMENT_PACKAGE_MISMATCH")
        if w02_assigned_role:
            from Api.participant_profile import corporate_answers, CORPORATE_ANSWER_FIELDS

            user = content["user_context"]
            answers = user["acquaintance_answers"]
            values = corporate_answers(answers["items"])
            if (answers.get("assignment_id") != assignment_id or len(answers["items"]) != 3
                    or set(values) != set(CORPORATE_ANSWER_FIELDS.values())
                    or any(not v.strip() or user.get(k) != v for k, v in values.items())):
                raise ValueError("ASSESSMENT_PROFILE_SCOPE_MISMATCH")
            plan["one_reply_context"] = W02_ROLE
            # Новая версия закрепляется только при первой фиксации плана W02.
            # Базовая привязка опубликованной программы и старые планы остаются прежними.
            if one_reply.package_version(program) == m5_one_reply_catalog.RELEASE_PACKAGE_VERSION:
                plan["as_prompt_package"] = prompts(W02_VERSION)["ref"]
        preflight(content, plan["route"], role=assigned_role(plan))
        if one_reply_presentation.FIELD in execution:
            plan[one_reply_presentation.FIELD] = execution[one_reply_presentation.FIELD]
    connection.execute("""UPDATE assessments SET profile_id=%s,plan_json=%s::jsonb,plan_checksum=%s,status='planned'
        WHERE assessment_id=%s""", (profile["id"], json.dumps(plan, ensure_ascii=False), checksum(plan),
                                    row["assessment_id"]))


def read_assignment(connection, *, assignment_id: int, owner_user_id: int,
                    for_preparation: bool = False) -> dict | None:
    if not schema_available(connection):
        return None
    row = connection.execute("""SELECT a.assessment_id,a.assignment_id,a.status,a.position,a.elapsed_seconds,
            a.plan_json,a.plan_checksum,p.code,p.version,a.program_checksum,p.source_refs_json
        FROM assessments a
        JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
        JOIN assessment_program_definitions p ON p.id=a.program_definition_id
        WHERE a.assignment_id=%s AND a.owner_user_id=%s
          AND assignment.recipient_user_id=a.owner_user_id
          AND assignment.status='active' AND assignment.revoked_at IS NULL
          AND EXISTS (SELECT 1 FROM organization_memberships m
              JOIN organizations o ON o.id=m.organization_id AND o.is_active
              WHERE m.user_id=a.owner_user_id AND m.organization_id=assignment.organization_id)""",
        (assignment_id, owner_user_id)).fetchone()
    if not row:
        return None
    if for_preparation:
        retirement.require_available(row)
    if row["status"] != "collection_closed" and retirement.retired(row):
        return None
    plan = row["plan_json"]
    public = {"assessment_id": str(row["assessment_id"]), "assignment_id": row["assignment_id"],
              "status": row["status"], "position": row["position"], "elapsed_seconds": row["elapsed_seconds"],
              "program": {"code": row["code"], "version": row["version"], "checksum": row["program_checksum"]}}
    if one_reply.selected(row):
        definition = row["source_refs_json"]["assessment_execution"]
        try:
            if definition.get("admission") != one_reply.require_program_environment(
                connection, one_reply.package_version(row)
            ):
                return None
        except PermissionError:
            return None
        detail = plan if plan is not None else definition
        public.update(timing=detail["timing"], planned_total=len(detail["route"]),
                      execution_contract=detail["execution"]["contract"])
    if plan is not None:
        if checksum(plan) != row["plan_checksum"]:
            raise ValueError("ASSESSMENT_PLAN_CHECKSUM_MISMATCH")
        public.update(timing=plan["timing"], catalog=plan["catalog"],
                      route=[{key: item["case"][key] for key in ("id", "version")} for item in plan["route"]])
    return public


class PlanningFailure(ValueError):
    def __init__(self, code: str, assignment_id: int):
        super().__init__(code)
        self.assignment_id = assignment_id


def prepare_assignment(connection, *, assignment_id: int, owner_user_id: int) -> dict:
    """Resolve confirmed M4 and return this assignment's immutable assessment."""
    from Api.acquaintance import preparation_scope

    try:
        assigned = read_assignment(connection, assignment_id=assignment_id, owner_user_id=owner_user_id,
                                   for_preparation=True)
    except ValueError as exc:
        raise PlanningFailure(str(exc), assignment_id) from exc
    if assigned is None:
        raise PermissionError("ASSESSMENT_NOT_AVAILABLE")
    scope = preparation_scope(connection, user_id=owner_user_id)
    if not scope or scope.get("assignment_id") != assignment_id:
        raise ValueError("ASSESSMENT_PROFILE_SCOPE_MISMATCH")
    try:
        freeze_confirmed(connection, assignment_id=assignment_id, owner_user_id=owner_user_id,
                         profile_id=scope["personalized_profile_id"])
        return read_assignment(connection, assignment_id=assignment_id, owner_user_id=owner_user_id)
    except (ValueError, KeyError, OSError) as exc:
        raise PlanningFailure(str(exc), assignment_id) from exc
