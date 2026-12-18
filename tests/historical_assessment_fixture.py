"""Insert a synthetic saved C-45 recording, without running a Cycle or Case."""
import json
from pathlib import Path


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
