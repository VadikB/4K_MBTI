from __future__ import annotations

import json
from pathlib import Path

from Api.assessment_processing_status import read_processing_status
from Api import m7_cycle_planner, participant_profile
from Api import m5_scenario_runtime, m7_completion
from Api import qa_orchestration
from Api import preparation_observation as observation

CASE_PACKAGE = Path(__file__).resolve().parents[1] / "assessment_definitions/cases/competencies_4k/1.1"


def _policy(connection=None, *, cycle_id: str | None = None) -> dict:
    if connection is None or cycle_id is None:
        return json.loads((CASE_PACKAGE / "admission-policy.json").read_bytes())
    from Api.cycle_execution_manifest import resolve_cycle_dependency
    cycle = connection.execute(
        "SELECT * FROM m5_cycles WHERE cycle_id=%s", (cycle_id,),
    ).fetchone()
    if not cycle:
        raise ValueError("M7_CYCLE_NOT_FOUND")
    return json.loads((resolve_cycle_dependency(dict(cycle), "m5_case_catalog") / "admission-policy.json").read_bytes())


def _owned_profile(connection, user_id: int, profile_id=None) -> int:
    return int(participant_profile.profile_for_start(connection, user_id=user_id, profile_id=profile_id)['id'])


def _current_cycle(connection, user_id: int, organization_id: int, configuration_id=None,
                   usage_scope: str = "assessment", profile_id: int | None = None,
                   assignment_id: int | None = None) -> dict | None:
    rows = connection.execute(
        """SELECT c.cycle_id FROM m5_cycles c
           JOIN assessment_personalized_profiles p ON p.id=c.personalized_profile_id
           WHERE c.owner_user_id=%s AND c.organization_id=%s AND c.usage_scope=%s
             AND (%s::bigint IS NULL OR p.assessment_configuration_id=%s)
             AND (%s::bigint IS NULL OR c.personalized_profile_id=%s)
             AND (%s::bigint IS NULL OR c.assignment_id=%s)
             AND c.status IN('prepared','active','paused','interrupted','collection_closed','calculation_pending')
           ORDER BY c.created_at DESC""",
        (user_id, organization_id, usage_scope, configuration_id, configuration_id, profile_id, profile_id,
         assignment_id, assignment_id),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError('M4_PROFILE_SELECTION_REQUIRED: Выберите конфигурацию оценки в профиле.')
    return m7_cycle_planner.read_plan(connection, str(rows[0]['cycle_id'])) if rows else None


def _present_next(connection, *, plan: dict, user_id: int, key: str) -> dict:
    prepared = _prepare_next(connection, plan=plan, user_id=user_id, key=key)
    return present_prepared_next(connection, result=prepared)


def present_prepared_next(connection, *, result: dict) -> dict:
    """Present only an AS already attached to the selected route decision."""
    plan = result["plan"]
    decision = result["decision"]
    presentation = None
    if decision["status"] == "SELECTED":
        cycle = connection.execute(
            "SELECT status FROM m5_cycles WHERE cycle_id=%s FOR UPDATE", (plan["cycle_id"],),
        ).fetchone()
        if cycle and cycle["status"] == "paused":
            session = connection.execute(
                "SELECT session_id FROM m5_cycle_sessions "
                "WHERE cycle_db_id=(SELECT id FROM m5_cycles WHERE cycle_id=%s) "
                "AND status='paused' ORDER BY ordinal DESC LIMIT 1",
                (plan["cycle_id"],),
            ).fetchone()
            if session:
                from Api.m5_cycle_runtime import transition_session
                transition_session(
                    connection,
                    session_id=str(session["session_id"]),
                    action="resume",
                    reason="participant_started_next_situation",
                )
        presentation = m7_cycle_planner.present(
            connection, decision_id=str(decision["id"]), expected_revision=int(decision["revision_no"]),
        )["presentation"]
    return {"plan": m7_cycle_planner.read_plan(connection, str(plan["cycle_id"])),
            "decision": decision, "presentation": presentation}


def _prepare_next(connection, *, plan: dict, user_id: int, key: str, defer_as: bool = False) -> dict:
    """Prepare an admitted AS without presenting it or starting M7 time."""
    observation.materials()
    decision = m7_cycle_planner.choose_next(
        connection, cycle_id=str(plan["cycle_id"]), expected_plan_revision_id=str(plan["revision_id"]),
        key=key, created_by=user_id, policy=_policy(connection, cycle_id=str(plan["cycle_id"])),
        prepare_selected=not defer_as,
    )
    return {"plan": m7_cycle_planner.read_plan(connection, str(plan["cycle_id"])),
            "decision": decision, "presentation": None}


def prepare(connection, *, user_id: int, key: str,
            selected_skills: list[str] | None = None, profile_id: int | None = None,
            defer_as: bool = False, exact_profile: bool = False, profile_fit: dict | None = None) -> dict:
    """Create/reuse one prepared Cycle; never start its Session or calendar window."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (int(user_id),))
    organization_id = participant_profile.active_organization(connection, user_id)
    profile_id = _owned_profile(connection, user_id, profile_id)
    profile = connection.execute(
        "SELECT assessment_configuration_id,role_profile_version_id FROM assessment_personalized_profiles WHERE id=%s",
        (profile_id,),
    ).fetchone()
    usage_scope = qa_orchestration.usage_scope()
    assignment_id = None
    if usage_scope == "assessment" and exact_profile:
        from Api.m5_cycle_runtime import _assignment_for_profile
        assignment_id = _assignment_for_profile(connection, {
            **dict(profile), "user_id": user_id, "organization_id": organization_id,
        }, profile_id)
    current = _current_cycle(
        connection, user_id, organization_id, profile["assessment_configuration_id"], usage_scope,
        profile_id=profile_id if exact_profile else None,
        assignment_id=assignment_id,
    )
    if current:
        situation = connection.execute(
            """SELECT status FROM m5_assessment_situations
               WHERE cycle_db_id=(SELECT id FROM m5_cycles WHERE cycle_id=%s)
               ORDER BY id DESC LIMIT 1""",
            (current["cycle_id"],),
        ).fetchone()
        if not situation:
            result = _prepare_next(
                connection, plan=current, user_id=user_id,
                key=f"product-prepared:{key}", defer_as=defer_as,
            )
            return {"resumed": True, **result}
        return {"resumed": True, "plan": current,
                "decision": current["decisions"][-1] if current["decisions"] else None,
                "presentation": None}
    observation.progress('plan')
    plan = m7_cycle_planner.create_plan(
        connection, personalized_profile_id=profile_id,
        selected_skills=selected_skills or ["K1", "K2", "K3", "K4"],
        created_by=user_id, key=f"product-prepare:{key}", usage_scope=usage_scope, profile_fit=profile_fit,
    )
    if plan["plan"]["status"] == "NO_ROUTE":
        raise ValueError('M7_NO_ADMISSIBLE_CASE: Профиль готов. Ответственный специалист должен подготовить допустимые кейсы для выбранной роли и конфигурации.')
    result = _prepare_next(connection, plan=plan, user_id=user_id, key=f"product-prepared:{key}", defer_as=defer_as)
    return {"resumed": False, **result}


def start_prepared(connection, *, user_id: int, cycle_id: str, key: str) -> dict:
    """Recheck owned M4 readiness and explicitly present the already prepared AS."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (int(user_id),))
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    cycle = connection.execute(
        "SELECT owner_user_id,personalized_profile_id,assignment_id,status,started_at,usage_scope FROM m5_cycles WHERE cycle_id=%s FOR UPDATE",
        (cycle_id,),
    ).fetchone()
    if not cycle or int(cycle["owner_user_id"]) != int(user_id):
        raise ValueError("M7_CYCLE_NOT_FOUND")
    if cycle.get("assignment_id") is not None:
        active_assignment = connection.execute(
            """SELECT 1 FROM organization_assessment_assignments
               WHERE id=%s AND recipient_user_id=%s AND status='active' AND revoked_at IS NULL
               FOR UPDATE""",
            (cycle["assignment_id"], user_id),
        ).fetchone()
        if not active_assignment:
            raise ValueError("ASSIGNMENT_CANCELLED")
    participant_profile.profile_for_start(
        connection, user_id=user_id, profile_id=int(cycle["personalized_profile_id"]),
    )
    # A released compatibility endpoint must not bypass first-start admission.
    # Active/paused snapshots keep their existing continuation semantics.
    if cycle["status"] == "prepared" and cycle["usage_scope"] == "assessment":
        from Api.assessment_start_readiness import require as require_start
        require_start(connection, cycle_id=cycle_id, user_id=user_id)
    open_as = connection.execute(
        """SELECT s.id,s.assessment_situation_id,s.status,d.id AS decision_id,d.revision_no
           FROM m5_assessment_situations s
           JOIN m7_route_assignments a ON a.assessment_situation_db_id=s.id
           JOIN m7_route_decisions d ON d.id=a.decision_id
           WHERE s.cycle_db_id=(SELECT id FROM m5_cycles WHERE cycle_id=%s)
             AND s.status NOT IN('closed','terminated','rejected')
           ORDER BY s.id DESC LIMIT 1""",
        (cycle_id,),
    ).fetchone()
    if not open_as:
        raise ValueError("M7_PREPARED_SITUATION_NOT_FOUND")
    if open_as["status"] == "active":
        return {"resumed": True, "plan": plan, "decision": None,
                "presentation": dict(open_as)}
    if cycle["started_at"] is not None:
        raise ValueError("M7_EXPLICIT_NEXT_PRESENTATION_REQUIRED")
    presented = m7_cycle_planner.present(
        connection, decision_id=str(open_as["decision_id"]),
        expected_revision=int(open_as["revision_no"]),
    )
    return {"resumed": False, "plan": m7_cycle_planner.read_plan(connection, cycle_id),
            "decision": presented["decision"], "presentation": presented["presentation"]}


def start_or_resume(connection, *, user_id: int, key: str,
                    selected_skills: list[str] | None = None, profile_id: int | None = None) -> dict:
    # Serialize owner start across reloads/tabs before checking for an active Cycle.
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (int(user_id),))
    organization_id = participant_profile.active_organization(connection, user_id)
    configuration_id = None
    assignment_id = None
    if profile_id is not None:
        # An existing Cycle keeps its frozen snapshot even after a new confirmation.
        scope = connection.execute("""SELECT assessment_configuration_id,role_profile_version_id FROM assessment_personalized_profiles
            WHERE id=%s AND user_id=%s AND organization_id=%s""", (profile_id, user_id, organization_id)).fetchone()
        if not scope:
            raise ValueError('M4_PROFILE_SCOPE_MISMATCH: Подтвердите профиль для текущей организации.')
        configuration_id = scope['assessment_configuration_id']
    usage_scope = qa_orchestration.usage_scope()
    if profile_id is not None and usage_scope == "assessment":
        from Api.m5_cycle_runtime import _assignment_for_profile
        assignment_id = _assignment_for_profile(connection, {
            **dict(scope), "user_id": user_id, "organization_id": organization_id,
        }, profile_id)
    current = _current_cycle(connection, user_id, organization_id, configuration_id, usage_scope,
                             assignment_id=assignment_id)
    if current:
        current_assignment = connection.execute(
            "SELECT assignment_id FROM m5_cycles WHERE cycle_id=%s FOR UPDATE", (current["cycle_id"],),
        ).fetchone()
        if current_assignment and current_assignment.get("assignment_id") is not None and not connection.execute(
            """SELECT 1 FROM organization_assessment_assignments
               WHERE id=%s AND recipient_user_id=%s AND status='active' AND revoked_at IS NULL FOR UPDATE""",
            (current_assignment["assignment_id"], user_id),
        ).fetchone():
            raise ValueError("ASSIGNMENT_CANCELLED")
        open_as = connection.execute(
            """SELECT assessment_situation_id,status FROM m5_assessment_situations
               WHERE cycle_db_id=(SELECT id FROM m5_cycles WHERE cycle_id=%s)
                 AND status NOT IN('closed','terminated','rejected') ORDER BY id DESC LIMIT 1""",
            (current["cycle_id"],),
        ).fetchone()
        if not open_as and not connection.execute(
            'SELECT 1 FROM m5_assessment_situations WHERE cycle_db_id=(SELECT id FROM m5_cycles WHERE cycle_id=%s)',
            (current['cycle_id'],),
        ).fetchone():
            if uses_functional_generation(connection, cycle_id=str(current["cycle_id"])):
                raise ValueError(
                    "M5_FUNCTIONAL_PREPARATION_REQUIRED: "
                    "Подготовьте функциональную ситуацию через /assessment/cycles/prepare."
                )
            return {'resumed':True,**_present_next(connection,plan=current,user_id=user_id,key=f'product-prepared:{key}')}
        return {"resumed": True, "plan": current, "decision": None,
                "presentation": dict(open_as) if open_as and open_as["status"] != "admitted" else None}
    profile_id = _owned_profile(connection, user_id, profile_id)
    with connection.transaction():
        observation.progress('plan')
        plan = m7_cycle_planner.create_plan(
            connection, personalized_profile_id=profile_id,
            selected_skills=selected_skills or ["K1", "K2", "K3", "K4"],
            created_by=user_id, key=f"product-start:{key}", usage_scope=usage_scope,
        )
        if plan['plan']['status'] == 'NO_ROUTE':
            raise ValueError('M7_NO_ADMISSIBLE_CASE: Профиль готов. Ответственный специалист должен подготовить допустимые кейсы для выбранной роли и конфигурации.')
        if uses_functional_generation(connection, cycle_id=str(plan["cycle_id"])):
            raise ValueError(
                "M5_FUNCTIONAL_PREPARATION_REQUIRED: "
                "Подготовьте функциональную ситуацию через /assessment/cycles/prepare."
            )
        result = _present_next(connection, plan=plan, user_id=user_id, key=f"product-next:{key}:1")
        return {"resumed": False, **result}


def next_situation(connection, *, cycle_id: str, user_id: int, key: str) -> dict:
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    return _present_next(connection, plan=plan, user_id=user_id, key=f"product-next:{key}")


def require_preparation_cycle(connection, *, cycle_id: str, user_id: int, lock: bool = True) -> dict:
    """Recheck access and time against the frozen Cycle before preparation effects."""
    from datetime import datetime, timezone
    # Same owner serialization as first start and assignment cancellation.
    if lock:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (int(user_id),))
    suffix = " FOR UPDATE" if lock else ""
    cycle = connection.execute(
        "SELECT * FROM m5_cycles WHERE cycle_id=%s" + suffix, (cycle_id,),
    ).fetchone()
    if not cycle or int(cycle["owner_user_id"]) != int(user_id):
        raise ValueError("M7_CYCLE_NOT_FOUND")
    if participant_profile.active_organization(connection, user_id) != cycle["organization_id"]:
        raise ValueError("M4_PROFILE_SCOPE_MISMATCH")
    if cycle.get("assignment_id") is not None and not connection.execute(
        """SELECT 1 FROM organization_assessment_assignments
           WHERE id=%s AND recipient_user_id=%s AND status='active' AND revoked_at IS NULL""" + suffix,
        (cycle["assignment_id"], user_id),
    ).fetchone():
        raise ValueError("ASSIGNMENT_CANCELLED")
    if cycle["status"] in {"collection_closed", "calculation_pending", "calculated", "failed"}:
        raise ValueError("M7_COLLECTION_CLOSED")
    from Api.m5_cycle_runtime import read_cycle
    runtime = read_cycle(connection, cycle_id)
    if runtime["started_at"] and (runtime["remaining_seconds"] <= 0
            or datetime.now(timezone.utc) >= runtime["calendar_deadline"]):
        raise ValueError("M7_TIME_LIMIT_REACHED")
    return dict(cycle)


def _last_closed_position(connection, cycle_db_id: int) -> dict | None:
    return connection.execute(
        """SELECT p.position_no,s.assessment_situation_id
           FROM m7_route_positions p JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
           WHERE p.cycle_db_id=%s AND s.status='closed'
           ORDER BY p.position_no DESC LIMIT 1""", (cycle_db_id,),
    ).fetchone()


def next_preparation_scope(connection, *, cycle_id: str, user_id: int, check_current: bool = True, lock: bool = True) -> dict:
    """A next step advances only after its current route AS really closes."""
    if check_current:
        cycle = require_preparation_cycle(connection, cycle_id=cycle_id, user_id=user_id, lock=lock)
    else:
        cycle = connection.execute("SELECT id FROM m5_cycles WHERE cycle_id=%s AND owner_user_id=%s",
                                   (cycle_id, user_id)).fetchone()
        if not cycle:
            raise ValueError("M7_CYCLE_NOT_FOUND")
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    previous = _last_closed_position(connection, cycle["id"])
    return {"plan_revision_id": str(plan["revision_id"]),
            "after_position_no": int(previous["position_no"]) if previous else 0,
            "after_assessment_situation_id": str(previous["assessment_situation_id"]) if previous else None}


def prepare_next_situation(connection, *, cycle_id: str, user_id: int, key: str,
                           defer_as: bool = False) -> dict:
    """Select the next Case without bypassing deferred functional AS preparation."""
    cycle = connection.execute(
        "SELECT owner_user_id FROM m5_cycles WHERE cycle_id=%s FOR UPDATE", (cycle_id,),
    ).fetchone()
    if not cycle or int(cycle["owner_user_id"]) != int(user_id):
        raise ValueError("M7_CYCLE_NOT_FOUND")
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    return _prepare_next(
        connection, plan=plan, user_id=user_id, key=f"product-next:{key}", defer_as=defer_as,
    )


def present_owned_next(connection, *, cycle_id: str, user_id: int,
                       assessment_situation_id: str, expected_plan_revision_id: str) -> dict:
    """Open only the saved current route AS identified by the participant's command."""
    cycle = require_preparation_cycle(connection, cycle_id=cycle_id, user_id=user_id)
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    if str(plan["revision_id"]) != expected_plan_revision_id:
        raise ValueError("M7_STALE_PLAN_REVISION")
    current = connection.execute(
        """SELECT s.assessment_situation_id,d.id AS decision_id,d.plan_revision_id
           FROM m7_route_positions p
           JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
           JOIN m7_route_assignments a ON a.assessment_situation_db_id=s.id
           JOIN m7_route_decisions d ON d.id=a.decision_id
           WHERE p.cycle_db_id=%s AND p.state IN('not_presented','in_progress')
             AND s.status IN('admitted','active')
             AND EXISTS (
                 SELECT 1 FROM m7_route_positions previous
                 JOIN m5_assessment_situations closed ON closed.id=previous.current_as_db_id
                 WHERE previous.cycle_db_id=p.cycle_db_id AND previous.position_no=p.position_no-1
                   AND closed.status='closed')
           ORDER BY p.position_no LIMIT 1""", (cycle["id"],),
    ).fetchone()
    if not current or str(current["assessment_situation_id"]) != assessment_situation_id:
        raise ValueError("M7_NEXT_SITUATION_CHANGED")
    if str(current["plan_revision_id"]) != expected_plan_revision_id:
        raise ValueError("M7_STALE_PLAN_REVISION")
    if cycle["status"] == "paused" and not connection.execute(
        """SELECT 1 FROM m5_cycle_time_intervals WHERE cycle_db_id=%s AND ended_at IS NULL
           AND interval_type='authorized_pause' AND reason='between_situations'""", (cycle["id"],),
    ).fetchone():
        raise ValueError("M7_NEXT_PRESENTATION_NOT_ALLOWED")
    decision = next(d for d in plan["decisions"] if d["id"] == current["decision_id"])
    result = present_prepared_next(connection, result={"plan": plan, "decision": decision})
    return {**result, "presentation": {**result["presentation"], "assessment_situation_id": assessment_situation_id}}


def uses_functional_generation(connection, *, cycle_id: str) -> bool:
    """Resolve deferred preparation for historic functional cases and passport banks."""
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    route = plan["plan"].get("route", [])
    if any(str(position.get("case_id", "")).startswith("CASE.SPEC.") for position in route):
        return True
    return bool(route and connection.execute(
        """SELECT 1
           FROM m5_cycles cycle
           JOIN m5_catalog_case_versions member ON member.catalog_db_id=(cycle.catalog_ref_json->>'db_id')::bigint
           JOIN m5_case_versions cv ON cv.id=member.case_version_id
           WHERE cycle.cycle_id=%s AND cv.case_id=ANY(%s) AND cv.content_json->>'schema_version'='4'
           LIMIT 1""", (cycle_id, [position["case_id"] for position in route]),
    ).fetchone())


def read_runtime(connection, *, cycle_id: str) -> dict:
    """Owner-facing read model assembled only from persisted runtime state."""
    plan = m7_cycle_planner.read_plan(connection, cycle_id)
    status = m7_completion.read_status(connection, cycle_id)
    cycle = connection.execute("SELECT id,cycle_id,profile_ref_json FROM m5_cycles WHERE cycle_id=%s", (cycle_id,)).fetchone()
    situations = connection.execute(
        """SELECT id,assessment_situation_id,status,snapshot_json,started_at,scenario_ended_at,closed_at,
                  execution_payload_json->'characters' AS scenario_characters
           FROM m5_assessment_situations WHERE cycle_db_id=%s ORDER BY id""", (cycle["id"],)
    ).fetchall()
    route_current = connection.execute(
        """SELECT s.id,s.assessment_situation_id,s.status,s.snapshot_json,s.started_at,
                  s.scenario_ended_at,s.closed_at,p.plan_revision_id,p.position_no,
                  s.execution_payload_json->'characters' AS scenario_characters
           FROM m7_route_positions p
           JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
           WHERE p.cycle_db_id=%s AND p.state IN('not_presented','in_progress','awaiting_replacement')
           ORDER BY p.position_no LIMIT 1""",
        (cycle["id"],),
    ).fetchone()
    if route_current:
        current = dict(route_current)
    elif not connection.execute(
        "SELECT 1 FROM m7_route_positions WHERE cycle_db_id=%s", (cycle["id"],)
    ).fetchone():
        # Legacy cycles have no route ownership. Generated candidates always belong
        # to a route cycle and therefore can never enter this compatibility branch.
        current = dict(situations[-1]) if situations else None
    else:
        current = None
    from Api.participant_dashboard import cycle_progress
    participant_progress = cycle_progress(connection, cycle)
    previous = None
    if status["collection_status"] in {"active", "paused"} and (
            not current or current["status"] in {"admitted", "closed"}):
        previous = _last_closed_position(connection, cycle["id"])
    between_situations = bool(previous)
    next_presentation = None
    if between_situations:
        participant_progress["last_completed_position_no"] = int(previous["position_no"])
        if (current and current["status"] == "admitted" and current.get("position_no", 0) > 1
                and current.get("plan_revision_id") == plan["revision_id"]):
            next_presentation = {"assessment_situation_id": str(current["assessment_situation_id"]),
                                 "expected_plan_revision_id": str(plan["revision_id"])}
        current = None
    presented = bool(current and current["started_at"] is not None and current["status"] != "admitted")
    trace = participant_trace(
        m5_scenario_runtime.trace(connection, str(current["assessment_situation_id"]))
    ) if presented else None
    answer_processing = None
    if presented:
        operation = connection.execute(
            """SELECT o.turn_id::text AS turn_id,o.request_id,o.status,o.input_revision,o.attempt_no,o.error_code
               FROM m5_turn_operations o
               WHERE o.assessment_situation_db_id=%s
                 AND o.status IN ('pending','failed','rejected_late')
                 AND o.turn_id=(
                     SELECT turn_id FROM m5_dialogue_turns
                     WHERE assessment_situation_db_id=%s AND speaker_type='assessee'
                     ORDER BY sequence_no DESC LIMIT 1
                 )""",
            (current["id"], current["id"]),
        ).fetchone()
        if operation:
            answer_processing = {key: operation[key] for key in ('turn_id', 'request_id', 'status')}
            if (operation['status'] == 'failed' and operation['error_code'] == 'SEMANTIC_ADAPTER_ERROR'
                    and current['snapshot_json']['case_ref']['id'] == 'CASE.SPEC.03' and current['status'] == 'active'
                    and status['collection_status'] == 'active' and status['remaining_seconds'] > 0):
                # Only a persisted, unreconciled truncation authorizes a participant retry.
                retryable = connection.execute("""
                    SELECT 1 FROM m5_ai_attempts a JOIN m5_scenario_states s
                      ON s.assessment_situation_db_id=a.assessment_situation_db_id
                    WHERE a.assessment_situation_db_id=%s AND a.action_key=%s AND a.attempt_no=%s
                      AND s.revision=%s AND a.outcome='technical_failure'
                      AND a.provider_json->>'finish_reason'='length'
                    """, (current['id'], operation['request_id'] + ':SCENARIO_AUDIENCE',
                          operation['attempt_no'], operation['input_revision'])).fetchone()
                if retryable:
                    answer_processing['retry_allowed'] = True
    clarification = None
    if current:
        row = connection.execute(
            """SELECT d.id FROM m7_clarification_decisions d
               JOIN m5_assessment_situations s ON s.id=d.assessment_situation_db_id
               WHERE s.assessment_situation_id=%s ORDER BY d.created_at DESC LIMIT 1""",
            (current["assessment_situation_id"],),
        ).fetchone()
        if row:
            from Api import m7_clarification
            saved = m7_clarification.read(connection, str(row["id"]))
            clarification = {
                "id": str(saved["id"]), "status": saved["status"],
                "question": saved["question_json"],
                "question_turn_id": str(saved["question_turn_id"]) if saved["question_turn_id"] else None,
                "response_outcome": saved["response_outcome"],
                "answer_turn_id": str(saved["answer_turn_id"]) if saved["answer_turn_id"] else None,
                "explanation": saved["explanation_json"],
            }
    from Api.m7_completion import finish_availability
    availability = finish_availability(connection, current) if current and current['status']=='scenario_ended' else None
    pipeline, failure, failed_turn_id = read_processing_status(connection, cycle_id)
    continuation = connection.execute(
        "SELECT id,status FROM m7_continuation_intents WHERE cycle_db_id=%s ORDER BY created_at DESC LIMIT 1",
        (cycle["id"],),
    ).fetchone()
    from Api.m7_route_replacement import replacement_metadata
    route = replacement_metadata(connection, cycle["id"])
    route["progress"]["total_positions"] = participant_progress["planned_total"]
    attached_ids = {item["assessment_situation_id"] for position in route["positions"]
                    for item in position["history"]}
    visible_situations = [x for x in situations
                          if not route["positions"] or str(x["assessment_situation_id"]) in attached_ids]
    report_preparation = observation.report_status(connection, cycle_id) if not failure and status['collection_status'] in {
        'collection_closed', 'calculation_pending', 'calculated', 'failed'} else None
    return {
        "failure_stage": failure, "failed_answer_turn_id": failed_turn_id,
        "report_preparation": report_preparation,
        "runtime_kind": "cycle", "cycle_id": cycle_id, "plan": participant_plan(plan), "status": status,
        "between_situations": between_situations, "participant_progress": participant_progress,
        "return_policy_enabled": bool(plan.get("plan", {}).get("return_policy_snapshot")),
        "route": route,
        "blocking_system_wait": bool(connection.execute(
            "SELECT 1 FROM m5_cycle_time_intervals WHERE cycle_db_id=%s "
            "AND interval_type='blocking_system_wait' AND ended_at IS NULL LIMIT 1",
            (cycle["id"],)).fetchone()),
        "situations": [{"assessment_situation_id": str(x["assessment_situation_id"]), "status": x["status"]}
                       for x in visible_situations],
        "current_situation": ({
            "assessment_situation_id": str(current["assessment_situation_id"]),
            "status": current["status"],
            **({
                "participant_payload": current["snapshot_json"]["participant_payload"],
                "response_format": _participant_response_format(current.get("scenario_characters")),
            } if presented else {}),
        } if current else None),
        "trace": trace, "clarification": clarification, "finish_availability": availability,
        "answer_processing": answer_processing,
        "continuation": ({"intent_id": str(continuation["id"]), "status": continuation["status"]}
                         if continuation else None),
        "pipeline": pipeline,
        **({
            "preparation_operation": _next_operation(connection, cycle_id),
            "next_presentation": next_presentation,
            "next_preparation_after": str(previous["assessment_situation_id"]),
        } if between_situations else {}),
    }


def _participant_response_format(characters: object) -> str | None:
    # The admitted scenario freezes its active character roster before the
    # first Turn. Only the format is public; character cards stay server-side.
    if not isinstance(characters, list):
        return None
    if not characters:
        return "written"
    return "dialogue" if all(isinstance(character, dict) and character.get("character_id")
                             for character in characters) else None


def _next_operation(connection, cycle_id: str) -> dict | None:
    from Api.product_cycle_preparation_queue import latest_next_operation
    cycle = connection.execute("SELECT owner_user_id FROM m5_cycles WHERE cycle_id=%s", (cycle_id,)).fetchone()
    try:
        return latest_next_operation(connection, cycle_id=cycle_id, user_id=int(cycle["owner_user_id"]))
    except ValueError:
        # Runtime still returns the domain terminal/time state; it offers no retry.
        return None


def participant_trace(trace: dict) -> dict:
    """Only delivered dialogue/material; no execution envelope, hidden cards or AI reasoning."""
    if trace.get('status') in {'prepared', 'admitted', 'rejected'}:
        return {'assessment_situation_id': trace['assessment_situation_id'],
                'status': trace['status'], 'turns': [], 'events': []}
    return {'assessment_situation_id':trace['assessment_situation_id'],'status':trace['status'],
        'turns':[{**{k:x[k] for k in ('turn_id','sequence_no','speaker_type','speaker_id','content_text')},
                  'speaker_name':x.get('speaker_name')} for x in trace['turns']],
        'events':[{k:x[k] for k in ('event_id','event_type','sequence_no','material_id','payload_json')}
                  for x in trace['events'] if x['event_type'] in ('material_disclosed','mandatory_update')
                  and x['material_id'] != 'P00']}


def participant_plan(plan: dict) -> dict:
    """Do not disclose the accepted design's hidden observability/source material."""
    content = dict(plan.get('plan') or {})
    binding = content.pop('pilot_plan_binding', None)
    for key in ('route', 'catalog'):
        if any('profile_fit' in row for row in content.get(key, [])):
            content[key] = [{k: v for k, v in row.items() if k != 'profile_fit'} for row in content[key]]
    if binding:
        snapshot = binding['admission_snapshot']
        content['pilot_plan_ref'] = {
            'id': snapshot['artifact_id'], 'version': snapshot['artifact_version'],
            'snapshot_checksum': snapshot['snapshot_checksum'], 'binding_checksum': binding['binding_checksum'],
            'full_target_count': len(content['full_target_set']),
            'planned_target_count': len(content['planned_target_set']),
        }
        content['participant_notice'] = snapshot['participant_notice']
    return {**plan, 'plan': content}


def participant_presentation(result: dict) -> dict:
    """Projection of a start/next response; internal execution stays server-side."""
    presentation = result.get('presentation')
    if isinstance(result.get('plan'), dict) and isinstance(result['plan'].get('plan'), dict):
        result = {**result, 'plan': participant_plan(result['plan'])}
    if not presentation:
        return result
    return {**result, 'presentation': {k: v for k, v in presentation.items()
        if k in ('assessment_situation_id', 'status', 'participant_payload', 'idempotent')}}
