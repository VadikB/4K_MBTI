"""Read the evidence for one marked assignment from the owning product records."""

from __future__ import annotations

from Api import cycle_review_store as store, m8_results
from Api.preparation_observation import reference
from Api.assessment_assignment_sources import ASSIGNMENT_SCOPE_CHANGED


_PREPARATION_SCOPE = """(request_json->>'cycle_id'=%s OR
    (request_json->>'cycle_id' IS NULL AND request_json->>'assignment_id'=%s
     AND COALESCE(result_json#>>'{plan,cycle_id}',%s) IS NOT DISTINCT FROM %s))"""


def _operations(connection, run, *, latest_only=False):
    cycle_id = str(run["cycle_id"]) if run["cycle_id"] else None
    return connection.execute("""SELECT id,operation_id,status,attempts,created_at,completed_at,
        CASE WHEN error_message=%s THEN error_message ELSE error_code END AS error_code,
        request_json,result_json#>>'{stage}' AS failure_stage,
        result_json#>'{generated,admission_decision}' AS failure_decision,
        result_json->'supplement_failure' AS supplement_failure
        FROM product_cycle_preparation_operations WHERE """ + _PREPARATION_SCOPE +
        (" ORDER BY id DESC LIMIT 1" if latest_only else " ORDER BY id"),
        (ASSIGNMENT_SCOPE_CHANGED, cycle_id, str(run["assignment_id"]), cycle_id, cycle_id)).fetchall()


def cycle_details(connection, run):
    cycle = None
    pipeline = None
    if run["cycle_id"]:
        cycle = connection.execute("""SELECT c.*,p.status AS pipeline_status,p.stage,p.error_code,
            p.latest_report_id,p.latest_results_revision_id,p.latest_calculation_id,
            (SELECT max(revision_no) FROM m10_pipeline_revisions WHERE cycle_db_id=c.id) AS pipeline_revision
            FROM m5_cycles c LEFT JOIN m10_pipeline_runs p ON p.cycle_db_id=c.id
            WHERE c.cycle_id=%s AND c.assignment_id=%s""",
            (run["cycle_id"], run["assignment_id"])).fetchone()
        if cycle:
            pipeline = {key: cycle[key] for key in ("pipeline_status", "stage", "error_code", "pipeline_revision",
                        "latest_report_id", "latest_results_revision_id", "latest_calculation_id")}
    return cycle, pipeline


def preparation_failure(operation):
    decision = operation["failure_decision"] or {}
    reason = (decision.get("actual") or {}).get("reason") or operation["error_code"]
    state = {
        "key": f"preparation:{operation['id']}:{operation['attempts']}",
        "status": "stopped", "step": operation["failure_stage"] or "preparation",
        "reason": reason,
        "preparation_reference": reference("cycle", operation["operation_id"]),
        "operation_id": operation["operation_id"], "operation_attempt": operation["attempts"],
    }
    if reason == ASSIGNMENT_SCOPE_CHANGED:
        state["explanation"] = ("Прежнее назначение отменено или условия его подготовки изменились. "
                                "Подготовка по прежним данным остановлена.")
    elif supplement := operation.get("supplement_failure"):
        state["explanation"] = f"{supplement['reason']}. Путь {supplement['path']}."
    return state


def dialogue_failure(operation):
    return {"key": f"dialogue:{operation['id']}:{operation['attempt_no']}", "status": "stopped",
            "step": "dialogue", "reason": operation["error_code"], "operation_id": operation["request_id"],
            "operation_attempt": operation["attempt_no"], "attempt_token": str(operation["attempt_token"]),
            "turn_id": str(operation["turn_id"])}


def interruption(cycle):
    return {"key": f"cycle:{cycle['status']}:{cycle['updated_at']}", "status": "stopped",
            "step": cycle["status"], "reason": cycle.get("close_reason")}


def current_state(connection, run, *, manual=None):
    cycle, pipeline = cycle_details(connection, run)
    if pipeline and pipeline["pipeline_status"] in {"ready", "failed"}:
        return cycle, {
            "key": f"pipeline:{pipeline['pipeline_revision']}:{pipeline['pipeline_status']}",
            "status": "completed" if pipeline["pipeline_status"] == "ready" else "stopped",
            "step": pipeline["stage"], "reason": pipeline["error_code"], "pipeline": pipeline,
        }
    operations = _operations(connection, run, latest_only=True)
    if operations and (operation := operations[0])["status"] == "failed":
        return cycle, {**preparation_failure(operation), "pipeline": pipeline}
    if cycle:
        last_turn = connection.execute("""SELECT t.id,t.request_id,t.turn_id,t.attempt_token,t.attempt_no,t.status,t.error_code
            FROM m5_turn_operations t JOIN m5_assessment_situations s ON s.id=t.assessment_situation_db_id
            WHERE s.cycle_db_id=%s AND s.status IN ('active','paused') ORDER BY t.locked_at DESC,t.id DESC LIMIT 1""",
            (cycle["id"],)).fetchone()
        if last_turn and last_turn["status"] == "failed":
            return cycle, {**dialogue_failure(last_turn), "pipeline": pipeline}
        if cycle["status"] in {"interrupted", "terminated"}:
            return cycle, {**interruption(cycle), "pipeline": pipeline}
    if manual:
        return cycle, {"key": "checkpoint:" + store.digest(store.encoded(manual)), "status": "stopped",
                       **manual, "pipeline": pipeline}
    return cycle, None


def _context(connection, assignment, cycle):
    filters = (assignment["recipient_user_id"], assignment["organization_id"], str(assignment["id"]),
               cycle["personalized_profile_id"] if cycle else None)
    confirmations = connection.execute("""SELECT id,questionnaire_revision_id,question_schema_json,
        answers_json,answers_checksum,user_context_version_id,personalized_profile_id,confirmed_at
        FROM participant_acquaintance_confirmations WHERE user_id=%s AND organization_id=%s
        AND (answers_json->>'assignment_id'=%s OR personalized_profile_id=%s)
        ORDER BY confirmed_at,id""", filters).fetchall()
    profile_id = cycle["personalized_profile_id"] if cycle else (
        confirmations[-1]["personalized_profile_id"] if confirmations else None)
    profile = connection.execute("""SELECT p.id,p.content_json,p.checksum,p.assessment_configuration_id,
          jsonb_build_object('id',oc.id,'version',oc.version,'definition',oc.definition_json,
              'sources',oc.source_manifest_json,'checksum',oc.checksum) AS organization,
          jsonb_build_object('id',uc.id,'version',uc.version,'professional',uc.professional_context_json,
              'checksum',uc.checksum) AS participant,
          jsonb_build_object('id',r.id,'version',r.version,'definition',r.definition_json,
              'checksum',r.checksum) AS role
        FROM assessment_personalized_profiles p
        LEFT JOIN assessment_organization_context_versions oc ON oc.id=p.organization_context_version_id
        LEFT JOIN assessment_user_context_versions uc ON uc.id=p.user_context_version_id
        LEFT JOIN assessment_role_profile_versions r ON r.id=p.role_profile_version_id WHERE p.id=%s""",
        (profile_id,)).fetchone() if profile_id else None
    questionnaire_id = confirmations[-1]["questionnaire_revision_id"] if confirmations else None
    questionnaire = connection.execute("""SELECT id,template_variant,template_version,answers_json,briefing_json,
        source_checksum,organization_context_version_id,confirmed_at
        FROM questionnaire_response_revisions WHERE id=%s""", (questionnaire_id,)).fetchone() if questionnaire_id else None
    return {"confirmations": confirmations, "profile": profile, "questionnaire": questionnaire}


def _situations(connection, cycle_db_id):
    rows = connection.execute("""SELECT s.id,s.assessment_situation_id,s.snapshot_checksum,s.status,s.started_at,
        s.snapshot_json->'participant_payload' AS participant_payload,
        s.snapshot_json->'case_ref' AS case_ref,
        CASE WHEN s.execution_payload_json#>'{ai_operations,functional_personalization}' IS NOT NULL
            THEN jsonb_build_object(
                'candidate_checksum',s.execution_payload_json#>'{ai_operations,functional_personalization,candidate_checksum}',
                'admission_decision',s.execution_payload_json#>'{ai_operations,functional_personalization,admission_decision}',
                'input_snapshot_checksum',s.execution_payload_json#>'{ai_operations,functional_personalization,input_snapshot_checksum}')
            END AS preparation,
        s.execution_payload_json->'characters' AS characters,
        cv.case_id,cv.case_version,cv.content_checksum AS case_checksum,d.decision_id,d.presented_at,
        p.position_no,h.ordinal,h.disposition,st.state_json->'battery_audiences' AS audiences
        FROM m5_assessment_situations s JOIN m5_case_versions cv ON cv.id=s.case_version_id
        LEFT JOIN m7_route_assignments d ON d.assessment_situation_db_id=s.id
        LEFT JOIN m7_route_position_as_history h ON h.assessment_situation_db_id=s.id
        LEFT JOIN m7_route_positions p ON p.id=h.position_id
        LEFT JOIN m5_scenario_states st ON st.assessment_situation_db_id=s.id
        WHERE s.cycle_db_id=%s ORDER BY COALESCE(p.position_no,2147483647),h.ordinal,s.id""", (cycle_db_id,)).fetchall()
    for row in rows:
        key = (row["id"],)
        row["turns"] = connection.execute("""SELECT turn_id,sequence_no,speaker_type,speaker_id,content_text,
            created_at FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s ORDER BY sequence_no""", key).fetchall()
        row["events"] = connection.execute("""SELECT event_id,event_type,material_id,sequence_no,cause_json,payload_json,
            created_at FROM m5_scenario_events WHERE assessment_situation_db_id=%s ORDER BY sequence_no""", key).fetchall()
        row["decisions"] = connection.execute("""SELECT decision_id,rule_id,outcome,decision_json,created_at
            FROM m5_rule_decisions WHERE assessment_situation_db_id=%s ORDER BY id""", key).fetchall()
    return rows


def _report(connection, cycle, pipeline):
    report_id = (pipeline or {}).get("latest_report_id")
    report = m8_results.read_report(connection, report_id) if report_id else None
    calculation_id = (pipeline or {}).get("latest_calculation_id")
    if report:
        calculation_id = connection.execute("SELECT calculation_id FROM m8_result_revisions WHERE id=%s",
            (report["results_revision_id"],)).fetchone()["calculation_id"]
    calculation = None
    if calculation_id:
        calculation = connection.execute("""SELECT id,revision_no,input_hash,result_hash,c56_hash,
            jsonb_build_object('indicator_contributions',result_json->'indicator_contributions') AS result_json,
            c56_json - 'admissions' - 'admission_decisions' AS c56_json,
            (SELECT jsonb_agg(item - 'contexts' - 'mechanism') FROM jsonb_array_elements(c56_json->'admissions')
             AS decision(item)) AS admissions
            FROM m6_cycle_calculations WHERE id=%s AND cycle_db_id=%s""", (calculation_id, cycle["id"])).fetchone()
        if calculation:
            calculation["c56_json"]["admissions"] = [_admission_projection(decision)
                                                    for decision in calculation.pop("admissions") or []]
    if report and report["cycle_id"] != str(cycle["cycle_id"]):
        raise ValueError("INTERNAL_RUN_REPORT_SCOPE_MISMATCH")
    return report, calculation


def _assessment_evidence(connection, cycle_db_id, calculation):
    c56 = calculation["c56_json"] if calculation else {}
    bindings = connection.execute("""SELECT r.id AS ia_id,r.content_json AS ia,i.indicator_id,
        s.assessment_situation_id,a.id AS ia_revision_id,a.mode,e.id AS evidence_revision_id,
        e.output_json AS evidence, q.handoff_id
        FROM m6_indicator_assessment_revisions r
        JOIN m6_indicator_assessments i ON i.id=r.indicator_assessment_id
        JOIN m6_assessment_revisions a ON a.id=r.assessment_revision_id
        JOIN m6_assessment_requests t ON t.id=a.request_id
        JOIN m6_analysis_revisions e ON e.id=t.evidence_revision_id
        JOIN m6_processing_requests q ON q.id=e.request_id
        JOIN m5_assessment_situations s ON s.id=r.as_db_id
        WHERE s.cycle_db_id=%s ORDER BY s.id,a.created_at,i.indicator_id""", (cycle_db_id,)).fetchall()
    used = {str(item.get("revision_id")) for item in c56.get("observations", [])}
    return [dict(row, in_calculation=str(row["ia_id"]) in used) for row in bindings]


def collect(connection, run, cycle, state, *, event_through=None):
    events = store.read_events(connection, run["run_no"], through=event_through)
    registration = next(event["body"] for event in events if event["kind"] == "registration")
    profile = _context(connection, registration["assignment"], cycle)
    operations = _operations(connection, run)
    for operation in operations:
        operation["reference"] = reference("cycle", operation["operation_id"])
    snapshot = {"run_no": run["run_no"], "registered_at": run["created_at"], "registration": registration,
                "state": state, "context": profile, "events": events, "operations": operations,
                "message_content": store.messages_for(connection, run["run_no"], events),
                "cycle": cycle, "report": None, "calculation": None, "situations": [], "plan": None,
                "route_decisions": [], "assessment_evidence": []}
    if cycle:
        from Api.m7_planning_repository import read_plan_history as read_plan

        if connection.execute("SELECT 1 FROM m7_cycle_plans WHERE cycle_db_id=%s", (cycle["id"],)).fetchone():
            snapshot["plan"] = read_plan(connection, str(cycle["cycle_id"]))["plan"]
        snapshot["situations"] = _situations(connection, cycle["id"])
        snapshot["route_decisions"] = connection.execute("""SELECT * FROM m7_route_decisions
            WHERE cycle_db_id=%s ORDER BY created_at,id""", (cycle["id"],)).fetchall()
        report, calculation = _report(connection, cycle, state.get("pipeline"))
        snapshot.update(report=report, calculation=calculation,
                        assessment_evidence=_assessment_evidence(connection, cycle["id"], calculation))
    return snapshot


def _admission_projection(decision):
    """Reuse the saved verdicts and references, with provider messages in call records."""
    fields = ("indicator_id", "schema_version", "reason_code", "considered_revision_ids", "included_revision_ids",
              "excluded_revision_ids", "interpretable_revision_ids", "numeric_admissible",
              "interpretation_admissible", "sufficiency", "source", "mechanism_ref", "processing_status")
    result = {key: decision[key] for key in fields if key in decision}
    row_fields = ("revision_id", "status", "reason_code", "rationale", "refs", "limitations", "output_checksum")
    result["individual"] = [{key: row[key] for key in row_fields if key in row}
                            for row in decision.get("individual", ())]
    joint = decision.get("joint") or {}
    result["joint"] = {key: joint[key] for key in row_fields if key in joint}
    return result
