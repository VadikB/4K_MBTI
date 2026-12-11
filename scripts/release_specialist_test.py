"""Публикация Specialist на общем TEST через штатный lifecycle №03.

Default — offline preview. Target guard shared with the existing STUD operator
command; never accepts a remote database URL or a route inferred from old plans.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from scripts.release_student_pilot_test import _require_test_environment,_require_test_connection

ROOT=Path(__file__).resolve().parents[1]


def preview():
    from Api.m5_specialist_passport_catalog import CATALOG_PATH,load_catalog
    from Api.assessment_role_profiles import role_checksum
    catalog=load_catalog(ROOT/CATALOG_PATH)
    package=json.loads((ROOT/'assessment_definitions/role_profiles/competencies_4k/1.1/base_roles.json').read_text())
    role=next(r for r in package['base_roles'] if r['code']=='specialist_expert')
    definition={'schema_version':1,'kind':'base_role','methodology_version':'1.1',**role}
    return {'program':'specialist_pilot@2.3','catalog':'specialist-pilot@1.4.7',
        'baseline_program':'specialist_pilot@2.2',
        'route':[{'id':i,'version':v} for i,v in catalog['cases']],
        'role':{'code':role['code'],'checksum':role_checksum(definition)}}


def publish(connection,*,publisher,principal):
    from Api import specialist_publication
    contract=preview()
    baselines=connection.execute("""SELECT c.id FROM assessment_program_definitions p
        JOIN assessment_configurations c ON c.id=p.assessment_configuration_id
        WHERE p.code='specialist_pilot' AND p.version='2.2'
          AND p.status='published' AND c.status='published'""").fetchall()
    roles=connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles p ON p.id=v.role_profile_id
        WHERE p.scope='base' AND p.code=%s AND v.status='published' AND v.checksum=%s""",
        (contract['role']['code'],contract['role']['checksum'])).fetchall()
    if len(baselines)!=1 or len(roles)!=1:raise ValueError('SPECIALIST_TEST_PUBLISHED_SOURCES_REQUIRED')
    result=specialist_publication.publish(connection,publisher=publisher,
        baseline_configuration_id=baselines[0]['id'],role_id=roles[0]['id'],route=contract['route'],
        reason=f'№07 TEST release; operator={principal}; immutable Specialist v1.5 route')
    from Api.m5_catalog_integrity import catalog_readback
    saved=connection.execute('SELECT status,definition_checksum,source_refs_json FROM assessment_program_definitions WHERE id=%s',
        (result['program_id'],)).fetchone()
    bank=catalog_readback(connection,result['catalog_db_id'])
    if (saved['status']!='published' or saved['definition_checksum']!=result['program_checksum']
        or bank['manifest_checksum']!=result['catalog_checksum']
        or [{k:x[k] for k in ('id','version')} for x in saved['source_refs_json']['assessment_execution']['route']]!=contract['route']):
        raise ValueError('SPECIALIST_TEST_READBACK_MISMATCH')
    return {'applied':True,'principal':principal,**contract,**result,'readback':'PASS'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--publish',action='store_true');parser.add_argument('--publisher-user-id',type=int)
    args=parser.parse_args(argv)
    if args.publish:
        if not args.publisher_user_id or args.publisher_user_id<1:parser.error('--publish requires positive --publisher-user-id')
        principal=_require_test_environment()
        from Api.database import get_connection
        with get_connection() as c:
            _require_test_connection(c)
            result=publish(c,publisher=args.publisher_user_id,principal=principal)
    else:
        if args.publisher_user_id is not None:parser.error('--publisher-user-id requires --publish')
        result={'applied':False,**preview()}
    print(json.dumps(result,ensure_ascii=False));return 0

if __name__=='__main__':raise SystemExit(main())
