"""Insert a synthetic saved C-45 recording, without running a Cycle or Case."""
import json
from pathlib import Path
from uuid import uuid4
from Api.m5_case_runtime import checksum
from Api.assessment.history import _composition, read_cycle
from Api import m7_completion_repository as repo


def insert_saved_recording(connection):
    value = json.loads((Path(__file__).parent / 'fixtures/m6_gc/v1/candidates/independent.json').read_text())['resolver_input']
    row, cycle, session, handoff = (value[key] for key in ('row', 'cycle', 'session', 'handoff'))
    snapshot = row['snapshot_json']
    connection.execute("INSERT INTO assessment_personalized_profiles VALUES(7,'ready','{}','{}',%s)", (snapshot['profile_ref']['checksum'],))
    from scripts.build_m5_case_package import OUTPUT
    from Api.m5_storage import import_package
    package = json.loads((OUTPUT / 'case-package.json').read_text())
    import_package(connection, package=package, manifest=json.loads((OUTPUT / 'manifest.json').read_text()),
        execution_rules=json.loads((OUTPUT / 'execution-rules.json').read_text()))
    case = connection.execute('SELECT id FROM m5_case_versions WHERE case_id=%s AND case_version=%s',
        (snapshot['case_ref']['id'], snapshot['case_ref']['version'])).fetchone()
    connection.execute("""INSERT INTO m5_cycles(id,cycle_id,owner_user_id,personalized_profile_id,
        profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,
        calendar_window_seconds,parameter_sources_json,usage_scope,status,created_by)
        VALUES(%s,%s,99,7,%s::jsonb,'{}',%s::jsonb,%s,7200,259200,'{}','qa','collection_closed',99)""",
        (cycle['id'], cycle['cycle_id'], json.dumps(snapshot['profile_ref']), json.dumps(snapshot['indicator_targets']), cycle['target_set_checksum']))
    from Api.cycle_execution_manifest import build_manifest
    manifest, digest = build_manifest(profile_ref=snapshot['profile_ref'],
        selected_role_ref={'code': snapshot['base_role']}, target_set_checksum=cycle['target_set_checksum'],
        parameter_sources={}, catalog_ref=None)
    connection.execute('UPDATE m5_cycles SET execution_manifest_json=%s::jsonb,execution_manifest_checksum=%s WHERE id=%s',
        (json.dumps(manifest), digest, cycle['id']))
    connection.execute("""INSERT INTO m5_cycle_sessions(id,session_id,cycle_db_id,ordinal,status,created_by)
        VALUES(%s,%s,%s,%s,'completed',99)""", (session['id'], session['session_id'], cycle['id'], session['ordinal']))
    connection.execute("""INSERT INTO m5_assessment_situations(id,assessment_situation_id,case_version_id,
        personalized_profile_id,cycle_db_id,session_db_id,usage_scope,status,snapshot_json,
        execution_payload_json,snapshot_checksum) VALUES(%s,%s,%s,7,%s,%s,'qa','closed',%s::jsonb,%s::jsonb,%s)""",
        (row['id'], row['assessment_situation_id'], case['id'], cycle['id'], session['id'],
         json.dumps(snapshot), json.dumps(row['execution_payload_json']), row['snapshot_checksum']))
    connection.execute("""INSERT INTO m5_c45_handoffs(handoff_id,assessment_situation_db_id,mode,boundary_sequence,
        envelope_json,envelope_checksum,receiver_status) VALUES(%s,%s,%s,%s,%s::jsonb,%s,'pending')""",
        (handoff['handoff_id'], row['id'], handoff['mode'], handoff['boundary_sequence'],
         json.dumps(handoff['envelope_json']), handoff['envelope_checksum']))
    return handoff


def insert_collection_snapshot(connection,cycle):
    sessions,situations,identity,composition_checksum=_composition(connection,cycle)
    intervals=[dict(x) for x in connection.execute('SELECT * FROM m5_cycle_time_intervals WHERE cycle_db_id=%s ORDER BY started_at,id',(cycle['id'],)).fetchall()]
    plan=connection.execute("""SELECT p.id,p.full_target_set_json,p.planned_target_set_json,p.observation_requirements_json,
        r.id AS revision_id,r.content_json FROM m7_cycle_plans p
        JOIN LATERAL(SELECT * FROM m7_plan_revisions WHERE plan_id=p.id ORDER BY revision_no DESC LIMIT 1) r ON TRUE
        WHERE p.cycle_db_id=%s""",(cycle['id'],)).fetchone()
    state=read_cycle(connection,str(cycle['cycle_id']))
    route_coverage = (plan['content_json'].get('route_coverage')
                      if plan and plan['content_json'].get('specialist_preparation_policy_ref') else None)
    payload={'schema_version':1,'contract':'C-46','message_version':'1.0','owner':'PM-04','consumer':'PM-06',
        'cycle':{'id':str(cycle['cycle_id']),'owner_user_id':cycle['owner_user_id'],'profile_ref':cycle['profile_ref_json'],
            'selected_role_ref':cycle['selected_role_ref_json'],'usage_scope':cycle['usage_scope']},
        'goal':(plan['content_json']['goal'] if plan else None),'full_target_set':(plan['full_target_set_json'] if plan else cycle['target_set_json']),
        'plan':({'id':str(plan['id']),'revision_id':str(plan['revision_id']),'planned_target_set':plan['planned_target_set_json'],
            'observation_requirements':plan['observation_requirements_json'],'untraversed_route':plan['content_json'].get('route',[]),
            'return_policy_snapshot':plan['content_json'].get('return_policy_snapshot'),'requirements_state':'pending',
            **({'route_coverage': route_coverage} if route_coverage is not None else {})} if plan else None),
        'composition':identity,'composition_checksum':composition_checksum,
        'sessions':[{'session_id':str(x['session_id']),'ordinal':x['ordinal'],'status':x['status'],'started_at':x['started_at'].isoformat() if x['started_at'] else None,
            'ended_at':x['ended_at'].isoformat() if x['ended_at'] else None,'close_reason':x['close_reason']} for x in sessions],
        'assessment_situations':[{'assessment_situation_id':str(x['assessment_situation_id']),'session_db_id':x['session_db_id'],'status':x['status'],
            'case_ref':x['snapshot_json']['case_ref'],'handoff_id':str(x['handoff_id']) if x['handoff_id'] else None,
            'handoff_checksum':x['envelope_checksum'],'boundary_sequence':x['boundary_sequence'],
            'route_disposition':x['route_disposition']} for x in situations], 'route': identity['route'],
        'time':{'budget_seconds':cycle['time_budget_seconds'],'calendar_window_seconds':cycle['calendar_window_seconds'],
            'parameter_sources':cycle['parameter_sources_json'],'started_at':cycle['started_at'].isoformat() if cycle['started_at'] else None,
            'deadline':state['calendar_deadline'].isoformat() if state['calendar_deadline'] else None,'consumed_seconds':state['consumed_seconds'],
            'intervals':[{'session_db_id':x['session_db_id'],'type':x['interval_type'],'started_at':x['started_at'].isoformat(),
                'ended_at':x['ended_at'].isoformat() if x['ended_at'] else None,'reason':x['reason']} for x in intervals]},
        'collection':{'status':cycle['status'],'closed_at':cycle['collection_closed_at'].isoformat() if cycle['collection_closed_at'] else None,
            'reason':cycle['close_reason']},'calculation':{'status':'pending','revision_ref':None},
        'coverage':{'opportunities':None,'indicator_assessments':None,'admissible_contributions':None,'components_with_score':None,'complete_components':None}}
    rid=uuid4();digest=checksum(payload)
    connection.execute("""INSERT INTO m7_c46_revisions(id,cycle_db_id,revision_no,status,composition_checksum,payload_json,payload_checksum)
        VALUES(%s,%s,1,'collection_snapshot',%s,%s::jsonb,%s) ON CONFLICT(cycle_db_id,revision_no) DO NOTHING""",
        (rid,cycle['id'],composition_checksum,json.dumps(payload,ensure_ascii=False),digest))
    return repo.read_c46(connection,cycle['id'])


def insert_original_plan(connection, *, cycle: dict, profile_ref: dict, full_targets: list, planned_targets: list,
              requirements: list, rules: dict, content: dict, created_by: int, key: str, request_hash: str) -> dict:
    plan_id, revision_id = uuid4(), uuid4()
    row=connection.execute("""INSERT INTO m7_cycle_plans
        (id,cycle_db_id,profile_ref_json,full_target_set_json,planned_target_set_json,observation_requirements_json,
         rules_json,rules_checksum,status,created_by) VALUES (%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s) RETURNING *""",
        (plan_id,cycle["id"],json.dumps(profile_ref),json.dumps(full_targets),json.dumps(planned_targets),json.dumps(requirements),
         json.dumps(rules),rules["snapshot_checksum"],content["status"],created_by)).fetchone()
    connection.execute("INSERT INTO m7_plan_revisions VALUES (%s,%s,%s,1,%s::jsonb,%s,'initial_plan',NOW())",
                       (revision_id,plan_id,cycle["id"],json.dumps(content,ensure_ascii=False),checksum(content)))
    connection.execute("INSERT INTO m7_plan_request_keys VALUES (%s,%s,%s,%s)",(created_by,key,request_hash,plan_id))
    return dict(row)
