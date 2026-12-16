"""Зарегистрированный результат Assessment — новый поставщик штатного M8.

Сохранённые ревизии независимы от прежних Cycle/Session/C46/C54/C56.
"""
from copy import deepcopy
import hashlib
from pathlib import Path
from uuid import UUID

from Api.assessment import storage as db
from Api.assessment.validation import require
from Api.m5_case_runtime import checksum

ROOT = Path(__file__).resolve().parents[2]


def ensure_schema(c):
    # Вызывается после создания assessments и исторических таблиц M8.
    if not c.execute("SELECT to_regclass(current_schema()||'.m8_results') AS t").fetchone()['t']:
        return
    c.execute('ALTER TABLE m8_results ALTER COLUMN cycle_db_id DROP NOT NULL')
    c.execute('ALTER TABLE m8_results ADD COLUMN IF NOT EXISTS assessment_id UUID REFERENCES assessments(assessment_id)')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS m8_results_assessment ON m8_results(assessment_id)')
    c.execute('ALTER TABLE m8_results DROP CONSTRAINT IF EXISTS m8_results_one_source')
    c.execute('ALTER TABLE m8_results ADD CONSTRAINT m8_results_one_source CHECK(num_nonnulls(cycle_db_id,assessment_id)=1)')
    c.execute('ALTER TABLE m8_result_revisions ALTER COLUMN calculation_id DROP NOT NULL')
    c.execute('ALTER TABLE m8_result_revisions ALTER COLUMN c46_revision_id DROP NOT NULL')
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_result_failures (
        assessment_id UUID PRIMARY KEY REFERENCES assessments(assessment_id), error_code TEXT NOT NULL,
        occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())""")
    c.execute('ALTER TABLE assessment_result_failures ADD COLUMN IF NOT EXISTS retry_requested BOOLEAN NOT NULL DEFAULT FALSE')
    c.execute("ALTER TABLE assessment_result_failures ADD COLUMN IF NOT EXISTS errors_json JSONB NOT NULL DEFAULT '[]'")


def logical(c, identity):
    # Старые минимальные БД/исторические fixtures могут не иметь нового контура.
    if not c.execute("SELECT to_regclass(current_schema()||'.assessments') AS t").fetchone()['t']:
        return None
    return c.execute('SELECT * FROM m8_results WHERE assessment_id=%s',(UUID(str(identity)),)).fetchone()


def read(c, revision_id):
    row = c.execute('''SELECT r.*,x.assessment_id,x.id AS logical_id FROM m8_result_revisions r
        JOIN m8_results x ON x.id=r.results_id WHERE r.id=%s AND x.assessment_id IS NOT NULL''',
        (UUID(str(revision_id)),)).fetchone()
    if row is None:
        raise ValueError('ASSESSMENT_RESULTS_NOT_FOUND')
    require(checksum(row['payload_json']) == row['payload_checksum'],'ASSESSMENT_RESULT_CHECKSUM_MISMATCH')
    return {'id':str(row['logical_id']),'revision_id':str(row['id']),'revision_no':row['revision_no'],
        'assessment_id':str(row['assessment_id']),
        # Совместимое публичное поле маршрута отчёта, а не сохранённая сущность Cycle.
        'cycle_id':str(row['assessment_id']),'created_at':row['created_at'],'results':row['payload_json']}


def latest(c, identity):
    item = logical(c,identity)
    if not item:
        raise ValueError('ASSESSMENT_RESULTS_NOT_FOUND')
    row = c.execute('SELECT id FROM m8_result_revisions WHERE results_id=%s ORDER BY revision_no DESC LIMIT 1',
                    (item['id'],)).fetchone()
    require(row is not None,'ASSESSMENT_RESULTS_NOT_FOUND')
    return read(c,row['id'])


def freeze_report_dependencies():
    from Api.m8_report_package import PACKAGE as report, load_package
    from Api.m8_descriptive_report import PACKAGE as description, WIRE_PACKAGE, load_wire_package
    load_package(report)
    _, wire_ref = load_wire_package()
    paths = {'report':report,'description':description,'wire':WIRE_PACKAGE,
             'source_set':ROOT/'docs/methodology/source-sets/2026-10-01'}
    files = [p for name,directory in paths.items() for p in
             ([directory/'manifest.json'] if name=='source_set' else sorted(directory.rglob('*'))) if p.is_file()]
    return {'wire_contract':wire_ref,'paths':{k:str(v.relative_to(ROOT)) for k,v in paths.items()},
        'sha256':{str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}


def report_packages(c, identity, *, result=None):
    if result is None:
        result = latest(c, identity)
    require(result['assessment_id'] == str(identity), 'ASSESSMENT_REPORT_RESULT_MISMATCH')
    frozen=result['results']['report_dependencies']
    for path,digest in frozen['sha256'].items():
        file=ROOT/path
        require(file.resolve().is_relative_to(ROOT) and hashlib.sha256(file.read_bytes()).hexdigest()==digest,
                'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    paths={k:ROOT/v for k,v in frozen['paths'].items()}
    return result,paths['report'],paths['description'],paths['source_set']


def report_wire_package(result, description_path):
    from Api.m8_descriptive_report import load_package, load_wire_package

    payload = result['results']
    require(payload.get('results_version') == 'assessment-results/1.0.0', 'ASSESSMENT_REPORT_CONTRACT_UNSUPPORTED')
    dependencies = payload['report_dependencies']
    pinned_ref = dependencies.get('wire_contract')
    wire_path = dependencies['paths'].get('wire')
    version = load_package(description_path)['manifest']['version']
    if pinned_ref is None and wire_path is None:
        # Results registered before the separate wire pin carry the description
        # version in their frozen, verified description package.
        if version == '1.1.0':
            return None
        require(version == '1.2.0', 'ASSESSMENT_REPORT_CONTRACT_UNSUPPORTED')
        return load_wire_package()
    require(version == '1.2.0' and pinned_ref is not None and wire_path is not None,
            'ASSESSMENT_REPORT_CONTRACT_UNSUPPORTED')
    directory = (ROOT / wire_path).resolve()
    require(directory.is_relative_to(ROOT), 'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    files, wire_ref = load_wire_package(directory)
    require(wire_ref == pinned_ref, 'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    return files, wire_ref


def resolve_basis(c, result):
    """Сохранённые М6 → действующий вход описательного отчёта, без переоценки."""
    saved=read(c,result['revision_id'])
    require(saved['results']==result['results'] and saved['assessment_id']==result['assessment_id'],
            'ASSESSMENT_REPORT_RESULT_MISMATCH')
    payload=saved['results']; projections=[]
    for observation in payload['observations']:
        pair=c.execute('''SELECT p.input_json,p.input_checksum,r.result_json,r.result_checksum
            FROM assessment_m6_pairs p JOIN assessment_m6_results r ON r.pair_id=p.id
            WHERE p.id=%s AND p.assessment_id=%s''',
            (UUID(observation['revision_id']),UUID(result['assessment_id']))).fetchone()
        require(pair is not None,'ASSESSMENT_REPORT_M6_UNRESOLVED')
        source,value=pair['input_json'],pair['result_json']
        require(checksum(source)==pair['input_checksum'] and checksum(value)==pair['result_checksum'] and
                value==observation['m6_result'] and pair['input_checksum']==observation['input_checksum'],
                'ASSESSMENT_REPORT_M6_CHANGED')
        from Api.assessment.m6_result import validate
        validate(value['result'],source)
        criterion=source['criterion']; target=deepcopy(value['result'])
        # Projection keys belong to M8's existing descriptive input; no legacy EB/IA is written.
        target['outcome']=target['level'] if target['outcome']=='level' else target['outcome']
        traces=[{'fragments':[{'id':f"{observation['revision_id']}:{n}",**deepcopy(fragment)}]}
                for n,fragment in enumerate(value['result']['fragments'])]
        projections.append({'revision_id':observation['revision_id'],'target':target,'criterion':deepcopy(criterion),
                            'traces':traces,'material_checksum':value['source_checksum']})
    return {'cycle_id':result['assessment_id'],'assessment_id':result['assessment_id'],
        'results_revision_id':result['revision_id'],'results_checksum':checksum(payload),
        'projections':projections}


def latest_report(c, identity, audience='assessee'):
    logical_result=logical(c,identity)
    require(logical_result is not None,'M8_REPORT_NOT_FOUND')
    row=c.execute('''SELECT p.id FROM m8_reports p JOIN m8_result_revisions r ON r.id=p.result_revision_id
        WHERE r.results_id=%s AND p.audience=%s ORDER BY r.revision_no DESC,p.revision_no DESC LIMIT 1''',
        (logical_result['id'],audience)).fetchone()
    require(row is not None,'M8_REPORT_NOT_FOUND')
    from Api.m8_results import read_report as read_m8_report
    return read_m8_report(c,row['id'])


def read_report(c, identity):
    from Api.m8_results import _integrity,_present_report
    row=c.execute('''SELECT p.*,a.assessment_id,a.owner_user_id,a.closed_at,u.full_name
        FROM m8_reports p JOIN m8_result_revisions r ON r.id=p.result_revision_id
        JOIN m8_results x ON x.id=r.results_id JOIN assessments a ON a.assessment_id=x.assessment_id
        JOIN users u ON u.id=a.owner_user_id WHERE p.id=%s''',(UUID(str(identity)),)).fetchone()
    require(row is not None,'M8_REPORT_NOT_FOUND')
    _integrity(row['c67_json'],row['c67_checksum'])
    if row['target_profile_json'] is not None:
        _integrity(row['target_profile_json'],row['target_profile_checksum'])
    return {'id':str(row['id']),'revision_no':row['revision_no'],'audience':row['audience'],
        'status':row['status'],'assessment_id':str(row['assessment_id']),'cycle_id':str(row['assessment_id']),
        'owner_user_id':row['owner_user_id'],'results_revision_id':str(row['result_revision_id']),
        'created_at':row['created_at'],'program_name':(row['c67_json'].get('display') or {}).get('program_name'),
        'collection_closed_at':row['closed_at'],'participant_name':row['full_name'],'c67':_present_report(row['c67_json'])}


def owned_history(c,user_id):
    if not c.execute("SELECT to_regclass(current_schema()||'.assessments') AS t").fetchone()['t']:
        return []
    rows=c.execute('''SELECT a.*,p.name AS program_name,r.id AS results_id,
        rev.id AS revision_id,rev.revision_no,report.id AS report_id,report.created_at AS report_created_at,
        report.revision_no AS report_revision,work.state AS report_work_state,work.error_code
        FROM assessments a JOIN assessment_program_definitions p ON p.id=a.program_definition_id
        LEFT JOIN m8_results r ON r.assessment_id=a.assessment_id
        LEFT JOIN m8_result_revisions rev ON rev.results_id=r.id
        LEFT JOIN LATERAL (SELECT rp.* FROM m8_reports rp WHERE rp.result_revision_id=rev.id
            AND rp.audience='assessee' ORDER BY rp.revision_no DESC LIMIT 1) report ON TRUE
        LEFT JOIN assessment_work work ON work.assessment_id=a.assessment_id AND work.kind='report'
        WHERE a.owner_user_id=%s ORDER BY a.created_at DESC''',(user_id,)).fetchall()
    items=[]
    for row in rows:
        aid=str(row['assessment_id']); revision=str(row['revision_id']) if row['revision_id'] else None
        report_id=str(row['report_id']) if row['report_id'] else None
        state='report_ready' if report_id else 'failed' if row['report_work_state']=='failed' else 'results_ready' if revision else 'processing' if row['closed_at'] else 'collecting'
        version={'cycle_id':aid,'report_id':report_id,'revision_no':row['report_revision'],
                 'created_at':row['report_created_at'],'results_revision_id':revision,'results_revision_no':row['revision_no']}
        items.append({'assessment_id':aid,'cycle_id':aid,'cycle_status':row['status'],'status':state,
            'program_name':row['program_name'],'cycle_created_at':row['created_at'],'created_at':row['created_at'],
            'started_at':row['started_at'],'collection_closed_at':row['closed_at'],
            'processing_status':'failed' if state=='failed' else 'completed' if report_id else 'processing',
            'processing_stage':'report_ready' if report_id else 'report' if revision else 'm6',
            'processing_error':row['error_code'],'failure_stage':'report' if state=='failed' else None,
            'allowed_actions':[],'results_revision_id':revision,'results_revision_no':row['revision_no'],
            'latest_results_revision_id':revision,'latest_results_revision_no':row['revision_no'],
            'report_id':report_id,'revision_no':row['report_revision'], 'versions':[version] if report_id else [],
            'report_processing_status':'completed' if report_id else None,'processing_message':None})
    return items


def status(c, identity):
    row=db.assessment(c,identity,lock=False)
    registered=logical(c,identity)
    report=None
    if registered:
        try:report=latest_report(c,identity)
        except ValueError as exc:
            if str(exc)!='M8_REPORT_NOT_FOUND':raise
    failed=c.execute("""SELECT kind,error_code FROM assessment_work WHERE assessment_id=%s
        AND state='failed' AND kind IN ('m6','m6_indicator','report') ORDER BY created_at LIMIT 1""",
        (row['assessment_id'],)).fetchone()
    calculation_failed=c.execute('SELECT error_code FROM assessment_result_failures WHERE assessment_id=%s AND NOT EXISTS(SELECT 1 FROM m8_results r WHERE r.assessment_id=assessment_result_failures.assessment_id)',
                                 (row['assessment_id'],)).fetchone()
    failure='report' if failed and failed['kind']=='report' else 'm6' if failed else 'calculation' if calculation_failed else None
    ready=bool(report)
    message='Отчёт готов.' if ready else 'Обработка не завершена. Ответы сохранены. Обратитесь к администратору организации.' if failure else 'Готовим результат. Он будет доступен в ваших оценках.'
    from Api.assessment import incidents
    active_problems=incidents.list_active(c,assessment_id=identity)
    partial=report['c67'].get('partial_result') if report else None
    return {'assessment_id':str(identity),'cycle_id':str(identity),'collection_status':row['status'],
        'collection_closed_at':row['closed_at'],'close_reason':row['close_reason'],
        'problems':active_problems,
        'results_status':'ready' if registered else 'failed' if failure else 'processing',
        'report_status':report['status'] if report else 'not_created','report_id':report['id'] if report else None,
        'pipeline_stage':'report_ready' if ready else 'report' if registered else 'm6',
        'failure_stage':failure,'processing_error':None if ready else (failed or calculation_failed or {}).get('error_code'),
        'processing':{'status':'completed' if ready else 'failed' if failure else 'processing',
                      'message':message,'allowed_actions':[]},'partial_result':partial,
        'report_has_no_skill_results':bool(report and all(s['outcome']=='no_result' for s in report['c67']['skills']))}


def report_scope(c, report_id):
    if not c.execute("SELECT to_regclass(current_schema()||'.assessments') AS t").fetchone()['t']:
        return None
    return c.execute('''SELECT p.audience,a.owner_user_id,a.assessment_id AS cycle_id,
        a.assessment_id,assignment.organization_id,a.closed_at AS collection_closed_at
        FROM m8_reports p JOIN m8_result_revisions rr ON rr.id=p.result_revision_id
        JOIN m8_results r ON r.id=rr.results_id JOIN assessments a ON a.assessment_id=r.assessment_id
        JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
        WHERE p.id=%s''',(UUID(str(report_id)),)).fetchone()


def public_result(saved):
    """Owner API returns numeric facts, never hidden passports or prompt snapshots."""
    keys=('assessment_id','results_version','subject_user_id','display_snapshot','time','collection',
          'assessed_skill_profile','competencies','coverage','coverage_context','limitations','partial_result','processing','algorithm')
    return {**{k:v for k,v in saved.items() if k!='results'},
            'results':{k:deepcopy(saved['results'][k]) for k in keys if k in saved['results']}}
