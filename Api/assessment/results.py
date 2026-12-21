"""Зарегистрированный результат Assessment — новый поставщик штатного M8.

Сохранённые ревизии независимы от прежних Cycle/Session/C46/C54/C56.
"""
from copy import deepcopy
import hashlib
from pathlib import Path
from uuid import UUID

from Api.assessment import addressing, assignment, research, storage as db, submission
from Api.assessment.validation import require
from Api.m5_case_runtime import checksum

ROOT = Path(__file__).resolve().parents[2]


def ensure_schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS m8_results (
        id UUID PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        assessment_id UUID NOT NULL REFERENCES assessments(assessment_id))''')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS m8_results_assessment ON m8_results(assessment_id)')
    c.execute('''CREATE TABLE IF NOT EXISTS m8_result_revisions (
        id UUID PRIMARY KEY, results_id UUID NOT NULL REFERENCES m8_results(id), revision_no INTEGER NOT NULL,
        composition_checksum TEXT NOT NULL, payload_json JSONB NOT NULL, payload_checksum TEXT NOT NULL,
        reason TEXT NOT NULL, created_by BIGINT NOT NULL REFERENCES users(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(results_id,revision_no))''')
    c.execute('''CREATE TABLE IF NOT EXISTS m8_reports (
        id UUID PRIMARY KEY, result_revision_id UUID NOT NULL REFERENCES m8_result_revisions(id),
        revision_no INTEGER NOT NULL, audience TEXT NOT NULL, target_profile_json JSONB,
        target_profile_checksum TEXT, template_version TEXT NOT NULL, c67_json JSONB NOT NULL,
        c67_checksum TEXT NOT NULL, status TEXT NOT NULL, request_key TEXT NOT NULL, request_hash TEXT NOT NULL,
        created_by BIGINT NOT NULL REFERENCES users(id), created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        UNIQUE(result_revision_id,revision_no), UNIQUE(result_revision_id,request_key))''')
    c.execute('''CREATE OR REPLACE FUNCTION prevent_m8_history_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M8 history is immutable'; END; $$ LANGUAGE plpgsql''')
    for relation in ('m8_results', 'm8_result_revisions', 'm8_reports'):
        trigger = f'immutable_{relation}'
        c.execute(f'DROP TRIGGER IF EXISTS {trigger} ON {relation}')
        c.execute(f'''CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {relation}
            FOR EACH ROW EXECUTE FUNCTION prevent_m8_history_change()''')
    c.execute("""CREATE TABLE IF NOT EXISTS assessment_result_failures (
        assessment_id UUID PRIMARY KEY REFERENCES assessments(assessment_id), error_code TEXT NOT NULL,
        occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())""")
    c.execute('ALTER TABLE assessment_result_failures ADD COLUMN IF NOT EXISTS retry_requested BOOLEAN NOT NULL DEFAULT FALSE')
    c.execute("ALTER TABLE assessment_result_failures ADD COLUMN IF NOT EXISTS errors_json JSONB NOT NULL DEFAULT '[]'")


def logical(c, identity):
    return c.execute('SELECT * FROM m8_results WHERE assessment_id=%s',(UUID(str(identity)),)).fetchone()


def read(c, revision_id):
    row = c.execute(f'''SELECT rr.*,a.assessment_id,registered.id AS logical_id
        {_RESULT_SOURCE_SQL} WHERE rr.id=%s AND ({_RESULT_BINDING_SQL})''',
        (UUID(str(revision_id)),)).fetchone()
    if row is None:
        raise ValueError('ASSESSMENT_RESULTS_NOT_FOUND')
    require(checksum(row['payload_json']) == row['payload_checksum'],'ASSESSMENT_RESULT_CHECKSUM_MISMATCH')
    return {'id':str(row['logical_id']),'revision_id':str(row['id']),'revision_no':row['revision_no'],
        'assessment_id':str(row['assessment_id']),
        # Совместимое публичное поле маршрута отчёта, а не сохранённая сущность Cycle.
        'cycle_id':str(row['assessment_id']),'created_at':row['created_at'],'results':row['payload_json']}


def latest(c, identity):
    if not assignment.schema_available(c):
        raise ValueError('ASSESSMENT_RESULTS_NOT_FOUND')
    row = c.execute(f'''SELECT rr.id {_RESULT_SOURCE_SQL}
        WHERE a.assessment_id=%s AND ({_RESULT_BINDING_SQL}) ORDER BY rr.revision_no DESC LIMIT 1''',
        (UUID(str(identity)),)).fetchone()
    require(row is not None,'ASSESSMENT_RESULTS_NOT_FOUND')
    return read(c,row['id'])


def freeze_report_dependencies(plan=None):
    from Api.m8_report_package import PACKAGE as report, load_package
    from Api.m8_descriptive_report import PACKAGE as description, WIRE_PACKAGE, WIRE_FULL_W02_PACKAGE, load_wire_package
    load_package(report)
    pinned = (plan or {}).get('m8_descriptive_wire')
    paths_by_version = {'1.0.0': WIRE_PACKAGE, '1.1.0': WIRE_FULL_W02_PACKAGE}
    if pinned is None:
        directory = paths_by_version['1.0.0']
    else:
        require(isinstance(pinned, dict) and pinned.get('version') in paths_by_version,
                'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
        directory = paths_by_version[pinned['version']]
    _, wire_ref = load_wire_package(directory)
    require(pinned is None or wire_ref == pinned, 'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    paths = {'report':report,'description':description,'wire':directory,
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
    from Api.m8_descriptive_report import WIRE_PACKAGE, load_package, load_wire_package

    payload = result['results']
    require(payload.get('results_version') == 'assessment-results/1.0.0', 'ASSESSMENT_REPORT_CONTRACT_UNSUPPORTED')
    dependencies = payload['report_dependencies']
    pinned_ref = dependencies.get('wire_contract')
    wire_path = dependencies['paths'].get('wire')
    plan_pin = (payload.get('plan') or {}).get('m8_descriptive_wire')
    version = load_package(description_path)['manifest']['version']
    if pinned_ref is None and wire_path is None:
        require(plan_pin is None, 'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
        # Results registered before the separate wire pin carry the description
        # version in their frozen, verified description package.
        if version == '1.1.0':
            return None
        require(version == '1.2.0', 'ASSESSMENT_REPORT_CONTRACT_UNSUPPORTED')
        return load_wire_package(WIRE_PACKAGE)
    require(version == '1.2.0' and pinned_ref is not None and wire_path is not None,
            'ASSESSMENT_REPORT_CONTRACT_UNSUPPORTED')
    directory = (ROOT / wire_path).resolve()
    require(directory.is_relative_to(ROOT), 'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    files, wire_ref = load_wire_package(directory)
    require(wire_ref == pinned_ref, 'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    require((wire_ref['version'] == '1.0.0' and plan_pin is None) or wire_ref == plan_pin,
            'ASSESSMENT_REPORT_DEPENDENCY_CHANGED')
    return files, wire_ref


def resolve_basis(c, result):
    """Сохранённые М6 → действующий вход описательного отчёта, без переоценки."""
    saved=read(c,result['revision_id'])
    require(saved['results']==result['results'] and saved['assessment_id']==result['assessment_id'],
            'ASSESSMENT_REPORT_RESULT_MISMATCH')
    payload=saved['results']; projections=[]
    from Api.assessment import m6, m6_binding
    written = addressing.one_reply(payload['plan'])
    if written:
        frozen = db.assessment(c, result['assessment_id'], lock=False)
        if submission.enabled(frozen['plan_json']):
            packet = m6.collection(c, result['assessment_id'])
            require(packet['ready_for_total'], 'ASSESSMENT_REPORT_M6_UNRESOLVED')
            expected = {(item['as_id'], target) for item in packet['closed_as']
                        for target in item['expected_targets']}
        else:
            expected = {(item['situation_id'], target['indicator_id'])
                        for item in m6_binding.presented(frozen)
                        for target in frozen['plan_json']['route'][item['position']]['targets']}
        actual = [(item['assessment_situation_id'], item['indicator_id']) for item in payload['observations']]
        require(len(actual) == len(expected) and set(actual) == expected, 'ASSESSMENT_REPORT_M6_UNRESOLVED')
    for observation in payload['observations']:
        pair=c.execute('''SELECT p.*,r.result_json,r.result_checksum
            FROM assessment_m6_pairs p JOIN assessment_m6_results r ON r.pair_id=p.id
            WHERE p.id=%s AND p.assessment_id=%s''',
            (UUID(observation['revision_id']),UUID(result['assessment_id']))).fetchone()
        require(pair is not None,'ASSESSMENT_REPORT_M6_UNRESOLVED')
        source,value=pair['input_json'],pair['result_json']
        require(checksum(source)==pair['input_checksum'] and checksum(value)==pair['result_checksum'] and
                value==observation['m6_result'] and pair['input_checksum']==observation['input_checksum'],
                'ASSESSMENT_REPORT_M6_CHANGED')
        if written:
            require(observation['assessment_situation_id'] == str(pair['situation_id'])
                    and observation['indicator_id'] == pair['indicator_id']
                    and observation['source_checksum'] == pair['source_checksum']
                    and observation['result_checksum'] == pair['result_checksum']
                    and observation['level'] == value['result']['level']
                    and observation['outcome'] == value['result']['outcome']
                    and observation['opportunity'] == value['result']['opportunity']['status'],
                    'ASSESSMENT_REPORT_M6_CHANGED')
            m6_binding.verify_pair(c, frozen, pair, criterion=observation['criterion'], accepted=pair)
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


# SQL aliases: "a" is the Assessment and "p" is the saved C-67.
CLOSED_ASSESSMENT_SQL = f"""a.status='collection_closed' AND a.closed_at IS NOT NULL
    AND (a.started_at IS NOT NULL OR (a.close_reason='participant_finished'
        AND a.plan_json->>'submission_contract'='{submission.CONTRACT}'))
    AND a.close_reason IS DISTINCT FROM 'assignment_revoked'
    AND a.plan_json->>'test_research' IS NULL"""
_VALID_FROZEN_ROUTE_SQL = f"""EXISTS (
    SELECT 1 FROM jsonb_array_elements({assignment.PLAN_ROUTE_SQL}) AS route(item)
    HAVING count(*) > 0 AND bool_and({assignment.PLAN_CASE_VALID_SQL})
)"""
# Publication belongs to the frozen Assessment, including after the recipient leaves.
_ARCHIVED_ASSESSMENT_SQL = f"""({CLOSED_ASSESSMENT_SQL}) AND ({assignment.CABINET_BINDING_SQL})
    AND assignment.status IN ('active','archived') AND assignment.revoked_at IS NULL
    AND assignment.assignment_ref<>'{research.ASSIGNMENT_REF}'
    AND {_VALID_FROZEN_ROUTE_SQL}"""
PUBLISHED_REPORT_SQL = """p.audience='assessee' AND p.status IN ('ready','limited','no_result')
    AND p.c67_json->'processing'->>'status' IN ('completed','recovered')"""

_RESULT_SOURCE_SQL = f"""FROM assessments a {assignment.CABINET_BINDING_JOINS_SQL}
    JOIN m8_results registered ON registered.assessment_id=a.assessment_id
    JOIN m8_result_revisions rr ON rr.results_id=registered.id"""

# The shared M8 tables keep their original rows. Resolve the saved payload and
# its revision within the one frozen Assessment named by the foreign keys.
_RESULT_BINDING_SQL = """rr.payload_json->>'results_version'='assessment-results/1.0.0'
    AND rr.payload_json->>'assessment_id'=a.assessment_id::text
    AND rr.payload_json->>'subject_user_id'=a.owner_user_id::text
    AND rr.payload_json->>'organization_id'=assignment.organization_id::text
    AND jsonb_typeof(a.plan_json->'profile'->'checksum')='string'
    AND rr.payload_json->'profile_ref'=jsonb_build_object(
        'id',a.profile_id,'checksum',a.plan_json->'profile'->'checksum')
    AND rr.payload_json->'personalized_profile_snapshot'->'ref'=rr.payload_json->'profile_ref'
    AND rr.payload_json->'personalized_profile_snapshot'->'content'=a.plan_json->'profile'->'content'
    AND jsonb_typeof(a.plan_json->'role')='object'
    AND rr.payload_json->'role_ref'=a.plan_json->'role'
    AND rr.payload_json->>'plan_checksum'=a.plan_checksum
    AND rr.payload_json->'plan'=a.plan_json
    AND rr.payload_json->'collection_snapshot'=a.collection_json
    AND a.collection_json->'plan'=a.plan_json
    AND a.collection_json->>'plan_checksum'=a.plan_checksum
    AND rr.payload_json->>'composition_checksum'=rr.composition_checksum
    AND rr.composition_checksum=a.collection_checksum
    AND rr.payload_json->'processing'->>'status'='completed'
    AND rr.payload_json->'result_ref'->>'assessment_id'=a.assessment_id::text
    AND rr.payload_json->'result_ref'->>'id'=rr.id::text"""
_REPORT_BINDING_SQL = """p.c67_json->>'cycle_id'=a.assessment_id::text
    AND (NOT (p.c67_json ? 'assessment_id') OR p.c67_json->>'assessment_id'=a.assessment_id::text)
    AND p.c67_json->>'report_id'=p.id::text
    AND p.c67_json->>'report_revision_no'=p.revision_no::text
    AND p.c67_json->>'results_id'=registered.id::text
    AND p.c67_json->>'results_revision_id'=rr.id::text
    AND p.c67_json->>'results_revision_no'=rr.revision_no::text
    AND p.c67_json->>'template_version'=p.template_version
    AND p.c67_json->>'audience'=p.audience
    AND p.c67_json->'profile_ref'=rr.payload_json->'profile_ref'
    AND p.c67_json->'role_ref'=rr.payload_json->'role_ref'
    AND p.c67_json->'provenance'->'result_ref'=rr.payload_json->'result_ref'
    AND p.c67_json->'provenance'->>'composition_checksum'=rr.composition_checksum"""

# Prefer the newest eligible publication, even while a later Results revision
# has no Report or its generation failed. The selected C-67 owns its summary.
_REPORT_SELECTION_SQL = f"""SELECT p.id, p.status, p.created_at, p.revision_no,
           rr.id AS result_revision_id, rr.revision_no AS result_revision_no,
           rr.payload_json->'partial_result' AS partial_result,
           jsonb_path_query_array(rr.payload_json, '$.assessed_skill_profile[*].outcome') AS outcomes
    FROM m8_result_revisions rr JOIN m8_reports p ON p.result_revision_id=rr.id
    WHERE rr.results_id=registered.id
      AND ({_RESULT_BINDING_SQL}) AND ({_REPORT_BINDING_SQL}) AND ({PUBLISHED_REPORT_SQL})
    ORDER BY rr.revision_no DESC,p.revision_no DESC,p.id DESC LIMIT 1"""

CABINET_RESULT_FIELDS_SQL = """
    published.id AS report_id, published.status AS report_status,
    published.revision_no AS report_revision, published.created_at AS report_created_at,
    published.result_revision_id, published.result_revision_no,
    published.partial_result, published.outcomes,
    latest_result.id AS latest_results_revision_id, latest_result.revision_no AS latest_results_revision_no,
    CASE WHEN failed_work.kind='report' THEN 'report'
         WHEN failed_work.kind IS NOT NULL THEN 'm6'
         WHEN failed_total.assessment_id IS NOT NULL THEN 'calculation' END AS failure_stage,
    COALESCE(failed_work.error_code,failed_total.error_code) AS processing_error,
    CASE WHEN published.id IS NOT NULL THEN 'ready'
         WHEN failed_work.kind IS NOT NULL OR failed_total.assessment_id IS NOT NULL THEN 'failed'
         ELSE 'preparing' END AS outcome_state
"""

CABINET_RESULT_JOINS_SQL = f"""
    CROSS JOIN LATERAL (SELECT COALESCE(({_ARCHIVED_ASSESSMENT_SQL}), FALSE) AS confirmed) completion
    LEFT JOIN m8_results registered ON registered.assessment_id=a.assessment_id AND completion.confirmed
    LEFT JOIN LATERAL (
        SELECT rr.id,rr.revision_no FROM m8_result_revisions rr
        WHERE rr.results_id=registered.id AND ({_RESULT_BINDING_SQL})
        ORDER BY rr.revision_no DESC LIMIT 1
    ) latest_result ON TRUE
    LEFT JOIN LATERAL ({_REPORT_SELECTION_SQL}) published ON TRUE
    LEFT JOIN LATERAL (
        SELECT w.kind,w.error_code FROM assessment_work w
        WHERE w.assessment_id=a.assessment_id AND completion.confirmed
          AND w.state='failed' AND w.kind IN ('m6','m6_indicator','report')
        ORDER BY w.created_at,w.id LIMIT 1
    ) failed_work ON TRUE
    LEFT JOIN assessment_result_failures failed_total ON failed_total.assessment_id=a.assessment_id
        AND completion.confirmed AND latest_result.id IS NULL
"""


def organization_metrics(connection, organization_ids=None):
    """Count publications across generations and progress on active assignments."""
    if organization_ids is not None and not organization_ids:
        return []
    scope = " AND assignment.organization_id=ANY(%s)" if organization_ids is not None else ""
    params = (list(organization_ids),) if organization_ids is not None else ()
    return connection.execute(f"""SELECT assignment.organization_id,
            COUNT(*) FILTER (WHERE active.scope AND a.started_at IS NOT NULL)::int AS started,
            COUNT(*) FILTER (WHERE active.scope AND completion.confirmed)::int AS closed,
            COUNT(DISTINCT a.assessment_id) FILTER (WHERE published.id IS NOT NULL)::int AS published_reports,
            COUNT(DISTINCT a.assessment_id) FILTER (WHERE published.status='ready')::int AS full_status
        FROM assessments a
        {assignment.CABINET_BINDING_JOINS_SQL}
        JOIN organizations organization ON organization.id=assignment.organization_id
        CROSS JOIN LATERAL (SELECT organization.is_active AND assignment.status='active' AS scope) active
        CROSS JOIN LATERAL (SELECT COALESCE(({_ARCHIVED_ASSESSMENT_SQL}), FALSE) AS confirmed) completion
        LEFT JOIN m8_results registered ON registered.assessment_id=a.assessment_id AND completion.confirmed
        LEFT JOIN LATERAL ({_REPORT_SELECTION_SQL}) published ON TRUE
        WHERE ({assignment.CABINET_BINDING_SQL})
          AND assignment.status IN ('active','archived') AND assignment.revoked_at IS NULL
          AND assignment.assignment_ref<>'{research.ASSIGNMENT_REF}'
          AND a.plan_json->>'test_research' IS NULL
          {scope}
        GROUP BY assignment.organization_id""", params).fetchall()


def has_saved_completion(c, identity):
    """A closed Assessment can be repeated after any verified C56 revision."""
    rows = c.execute(f"""SELECT rr.payload_json,rr.payload_checksum {_RESULT_SOURCE_SQL}
        WHERE a.assessment_id=%s AND ({_ARCHIVED_ASSESSMENT_SQL}) AND ({_RESULT_BINDING_SQL})
        ORDER BY rr.revision_no DESC""", (UUID(str(identity)),)).fetchall()
    return any(checksum(row['payload_json']) == row['payload_checksum'] for row in rows)


def latest_report_id(c, identity):
    row = c.execute(f"""SELECT published.id FROM assessments a
        {assignment.CABINET_BINDING_JOINS_SQL}
        JOIN m8_results registered ON registered.assessment_id=a.assessment_id
        JOIN LATERAL ({_REPORT_SELECTION_SQL}) published ON TRUE
        WHERE a.assessment_id=%s AND ({_ARCHIVED_ASSESSMENT_SQL})""", (UUID(str(identity)),)).fetchone()
    return str(row["id"]) if row else None


def latest_report(c, identity, audience='assessee'):
    """Read the saved report for the M8 consumer; the cabinet owns access checks."""
    logical_result = logical(c, identity)
    require(logical_result is not None, 'M8_REPORT_NOT_FOUND')
    if audience == 'assessee':
        row = c.execute(f"""SELECT published.id FROM m8_results registered
            JOIN assessments a ON a.assessment_id=registered.assessment_id
            {assignment.CABINET_BINDING_JOINS_SQL}
            JOIN LATERAL ({_REPORT_SELECTION_SQL}) published ON TRUE WHERE registered.id=%s""",
            (logical_result['id'],)).fetchone()
    else:
        row = c.execute("""SELECT p.id FROM m8_reports p JOIN m8_result_revisions rr ON rr.id=p.result_revision_id
            WHERE rr.results_id=%s AND p.audience=%s
            ORDER BY rr.revision_no DESC,p.revision_no DESC,p.id DESC LIMIT 1""",
            (logical_result['id'], audience)).fetchone()
    require(row is not None, 'M8_REPORT_NOT_FOUND')
    return read_report(c, row['id'])


def _program_coverage(row, partial):
    """Project the published revision's plan coverage, independent of route completion."""
    from Api.m8_results import PROGRAM_PARTIAL_CONTRACT

    if (partial.get("contract_version") != PROGRAM_PARTIAL_CONTRACT
            or partial.get("technical_failure") is not False
            or not row["report_id"] or not row["result_revision_id"]
            or row["report_status"] not in ("ready", "limited")):
        return None
    outcomes = row["outcomes"]
    if not isinstance(outcomes, list) or not all(isinstance(item, str) for item in outcomes):
        return None
    kinds = set(outcomes)
    if not kinds.intersection({"full_score", "partial_score"}) or not kinds.issubset(
            {"full_score", "partial_score", "no_result", "result_without_score"}):
        return None
    # In 1.2.0 observation_limited is the missing-indicator flag for cycle_plan.
    # A missing or contradictory flag cannot justify an explicit classification.
    missing = partial.get("observation_limited")
    if missing is False and kinds == {"full_score"}:
        return "full"
    if missing is True and kinds != {"full_score"}:
        return "partial"
    return None


def cabinet_outcome(row):
    """Minimum result facts safe for both cabinets."""
    published = row["outcome_state"] == "ready"
    failed = row["outcome_state"] == "failed"
    partial = row["partial_result"] if isinstance(row["partial_result"], dict) else {}
    summary = None
    if published:
        from Api.m8_results import PROGRAM_PARTIAL_CONTRACT, is_limited_report

        limited = is_limited_report(row["report_status"], partial)
        outcomes = {value for value in (row["outcomes"] or ()) if isinstance(value, str)}
        no_results = row["report_status"] == "no_result" or partial.get("contract_version") == PROGRAM_PARTIAL_CONTRACT
        if outcomes == {"no_result"} or (not outcomes and no_results):
            kind, label = "insufficient", "Недостаточно оснований для результата"
            progress = partial.get("progress")
            if (isinstance(progress, dict) and progress.get("answers_submitted") == 0
                    and type(progress.get("empty_submissions")) is int):
                label = ("Ситуации сданы без текста ответа" if progress["empty_submissions"] else
                         "Ни одна ситуация не сдана")
        elif "result_without_score" in outcomes and not outcomes.intersection({"full_score", "partial_score"}):
            kind, label = "without_score", "Есть наблюдения без общего балла"
        elif limited or "partial_score" in outcomes:
            kind, label = "partial", "Частичный или ограниченный результат"
        elif outcomes == {"full_score"}:
            kind, label = "full", "Полный результат"
        else:
            kind, label = "available", "Результат доступен"
        summary = {"kind": kind, "label": label, "limited": limited,
                   "technical_failure": partial.get("technical_failure") is True}
        if coverage := _program_coverage(row, partial):
            summary["program_coverage"] = coverage
    return {
        "state": "report_ready" if published else "failed" if failed else "processing",
        "pipeline_stage": ("report_ready" if published else row["failure_stage"]
                           or ("report" if row["latest_results_revision_id"] else "m6")),
        "report_id": str(row["report_id"]) if published else None,
        "report_status": row["report_status"] if published else "not_created",
        "report_revision": row["report_revision"],
        "report_created_at": row["report_created_at"],
        "results_revision_id": str(row["result_revision_id"]) if published else None,
        "results_revision_no": row["result_revision_no"],
        "latest_results_revision_id": str(row["latest_results_revision_id"]) if row["latest_results_revision_id"] else None,
        "latest_results_revision_no": row["latest_results_revision_no"],
        "failure_stage": row["failure_stage"] if failed else None,
        "processing_error": row["processing_error"] if failed and row["failure_stage"] != "report" else None,
        "result_summary": summary,
    }


def read_report(c, identity):
    from Api.m8_results import _integrity,_present_report
    row=c.execute(f'''SELECT p.*,a.assessment_id,a.owner_user_id,a.closed_at,u.full_name,
               rr.payload_json,rr.payload_checksum
        FROM m8_reports p JOIN m8_result_revisions rr ON rr.id=p.result_revision_id
        JOIN m8_results registered ON registered.id=rr.results_id
        JOIN assessments a ON a.assessment_id=registered.assessment_id
        {assignment.CABINET_BINDING_JOINS_SQL}
        JOIN users u ON u.id=a.owner_user_id
        WHERE p.id=%s AND ({_RESULT_BINDING_SQL}) AND ({_REPORT_BINDING_SQL})''',
        (UUID(str(identity)),)).fetchone()
    require(row is not None,'M8_REPORT_NOT_FOUND')
    _integrity(row['payload_json'],row['payload_checksum'])
    _integrity(row['c67_json'],row['c67_checksum'])
    if row['target_profile_json'] is not None:
        _integrity(row['target_profile_json'],row['target_profile_checksum'])
    return {'id':str(row['id']),'revision_no':row['revision_no'],'audience':row['audience'],
        'status':row['status'],'assessment_id':str(row['assessment_id']),'cycle_id':str(row['assessment_id']),
        'owner_user_id':row['owner_user_id'],'results_revision_id':str(row['result_revision_id']),
        'created_at':row['created_at'],'program_name':(row['c67_json'].get('display') or {}).get('program_name'),
        'collection_closed_at':row['closed_at'],'participant_name':row['full_name'],'c67':_present_report(row['c67_json'])}


def owned_history(c, user_id, *, assessments=None):
    if assessments is None:
        from Api.assessment.current import owned

        assessments = owned(c, user_id)

    items = []
    for row in assessments:
        outcome = row["outcome"]
        if not outcome:
            continue
        identity = row["assessment_id"]
        report_id = outcome["report_id"]
        version = {"cycle_id": identity, "report_id": report_id, "revision_no": outcome["report_revision"],
                   "created_at": outcome["report_created_at"],
                   "results_revision_id": outcome["results_revision_id"],
                   "results_revision_no": outcome["results_revision_no"]}
        items.append({
            **outcome, "assessment_id": identity, "cycle_id": identity, "cycle_status": row["status"],
            "assignment_id": row["assignment_id"], "organization_id": row["organization_id"],
            "program_definition_id": row["program_definition_id"],
            "program_version": row["program_version"], "program_name": row["title"],
            "cycle_created_at": row["assignment_created_at"], "created_at": row["assignment_created_at"],
            "started_at": row["started_at"], "collection_closed_at": row["closed_at"],
            "status": outcome["state"], "processing_stage": outcome["pipeline_stage"],
            "processing_status": "completed" if report_id else outcome["state"],
            "allowed_actions": [], "revision_no": outcome["report_revision"],
            "versions": [version] if report_id else [],
            "report_processing_status": "completed" if report_id else None,
        })
    return sorted(items, key=lambda item: (item["collection_closed_at"], item["assessment_id"]), reverse=True)


def status(c, identity):
    row = c.execute(f"""SELECT a.status,a.closed_at,a.close_reason,
        CASE WHEN a.status='collection_closed' AND a.plan_json->>'submission_contract'=%s
            AND a.plan_json->'execution'->>'contract'=%s
            AND jsonb_typeof(a.collection_json->'presented')='array' THEN (
                SELECT jsonb_build_object(
                    'answers_submitted',count(*) FILTER (WHERE item->>'close_reason'=%s),
                    'empty_submissions',count(*) FILTER (WHERE item->>'close_reason'=%s))
                FROM jsonb_array_elements(a.collection_json->'presented') AS closed(item)
            ) END AS written_submission_progress,
        {CABINET_RESULT_FIELDS_SQL}
        FROM assessments a {assignment.CABINET_BINDING_JOINS_SQL}
        {CABINET_RESULT_JOINS_SQL} WHERE a.assessment_id=%s""",
        (submission.CONTRACT, addressing.ONE_REPLY, submission.TEXT, submission.EMPTY, UUID(str(identity)))).fetchone()
    require(row is not None, "ASSESSMENT_NOT_FOUND")
    outcome = cabinet_outcome(row)
    ready = bool(outcome["report_id"])
    failure = outcome["failure_stage"]
    progress = row["written_submission_progress"]
    if ready:
        message = "Отчёт готов."
    elif failure:
        message = "Обработка не завершена. "
        if progress is None or progress["answers_submitted"] > 0:
            message += "Ответы сохранены. "
        message += "Обратитесь к администратору организации."
    else:
        message = "Готовим результат. Он будет доступен в ваших оценках."
    from Api.assessment import incidents

    return {**outcome, "assessment_id": str(identity), "cycle_id": str(identity),
            **({"written_submission_progress": progress} if progress is not None else {}),
            "collection_status": row["status"], "collection_closed_at": row["closed_at"],
            "close_reason": row["close_reason"], "problems": incidents.list_active(c, assessment_id=identity),
            "results_status": "ready" if outcome["latest_results_revision_id"] else "failed" if failure else "processing",
            "processing": {"status": "completed" if ready else "failed" if failure else "processing",
                           "message": message, "allowed_actions": []},
            "partial_result": row["partial_result"] if ready else None,
            "report_has_no_skill_results": bool(ready and outcome["result_summary"]["kind"] == "insufficient")}


def report_scope(c, report_id):
    if not c.execute("SELECT to_regclass(current_schema()||'.assessments') AS t").fetchone()['t']:
        return None
    return c.execute(f"""SELECT p.audience,a.owner_user_id,a.assessment_id AS cycle_id,
        a.assessment_id,assignment.organization_id,a.closed_at AS collection_closed_at,
        COALESCE((({_ARCHIVED_ASSESSMENT_SQL}) AND ({_RESULT_BINDING_SQL})
          AND ({_REPORT_BINDING_SQL}) AND ({PUBLISHED_REPORT_SQL})), FALSE) AS publishable
        FROM m8_reports p JOIN m8_result_revisions rr ON rr.id=p.result_revision_id
        JOIN m8_results registered ON registered.id=rr.results_id
        JOIN assessments a ON a.assessment_id=registered.assessment_id
        {assignment.CABINET_BINDING_JOINS_SQL}
        WHERE p.id=%s""", (UUID(str(report_id)),)).fetchone()


def owner_scope(c, identity):
    """Identity for direct owner reads, with the same affiliation as the cabinet."""
    if not assignment.schema_available(c):
        return None
    from Api.assessment.current import _ACTIVE_AFFILIATION_SQL

    return c.execute(f"""SELECT a.owner_user_id,
        COALESCE(({_ARCHIVED_ASSESSMENT_SQL}) OR (
            a.status<>'collection_closed' AND ({assignment.CABINET_BINDING_SQL})
            AND assignment.status='active' AND assignment.revoked_at IS NULL
            AND assignment.assignment_ref<>'{research.ASSIGNMENT_REF}'
            AND a.plan_json->>'test_research' IS NULL
            AND ({_ACTIVE_AFFILIATION_SQL})
            AND (a.status='awaiting_profile' OR {_VALID_FROZEN_ROUTE_SQL})
        ), FALSE) AS readable
        FROM assessments a {assignment.CABINET_BINDING_JOINS_SQL}
        JOIN organizations organization ON organization.id=assignment.organization_id
        WHERE a.assessment_id=%s""", (UUID(str(identity)),)).fetchone()


def latest_public_result(c, identity):
    row = c.execute(f"""SELECT rr.id {_RESULT_SOURCE_SQL}
        WHERE a.assessment_id=%s AND ({_ARCHIVED_ASSESSMENT_SQL}) AND ({_RESULT_BINDING_SQL})
        ORDER BY rr.revision_no DESC LIMIT 1""", (UUID(str(identity)),)).fetchone()
    require(row is not None, 'ASSESSMENT_RESULTS_NOT_FOUND')
    return public_result(read(c, row['id']))


def public_result(saved):
    """Owner API returns numeric facts, never hidden passports or prompt snapshots."""
    keys=('assessment_id','results_version','subject_user_id','display_snapshot','time','collection',
          'assessed_skill_profile','competencies','coverage','coverage_context','limitations','partial_result','processing','algorithm')
    return {**{k:v for k,v in saved.items() if k!='results'},
            'results':{k:deepcopy(saved['results'][k]) for k in keys if k in saved['results']}}
