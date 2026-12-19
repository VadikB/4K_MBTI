"""Автономный просмотр Specialist 2.4 (WORKING, CURRENT=False).

Выпуск 2.3 закрыт. Публикация 2.4 на общем TEST недоступна.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from scripts.release_student_pilot_test import _require_test_environment,_require_test_connection

ROOT=Path(__file__).resolve().parents[1]


def preview(*, one_reply=False):
    from Api import m5_one_reply_catalog, m5_specialist_passport_catalog
    from Api.specialist_publication import require_installable
    source = m5_one_reply_catalog if one_reply else m5_specialist_passport_catalog
    require_installable(source.PACKAGE_VERSION)
    from Api.assessment_role_profiles import role_checksum
    catalog=source.load_catalog(ROOT/source.CATALOG_PATH)
    package=json.loads((ROOT/'assessment_definitions/role_profiles/competencies_4k/1.1/base_roles.json').read_text(encoding='utf-8'))
    role=next(r for r in package['base_roles'] if r['code']=='specialist_expert')
    definition={'schema_version':1,'kind':'base_role','methodology_version':'1.1',**role}
    return {'program':f'{source.PROGRAM_CODE}@{source.PROGRAM_VERSION}',
        **({key:catalog['manifest'][key] for key in ('source_status','CURRENT')} if one_reply else {}),
        'catalog':f'{source.CATALOG_ID}@{source.CATALOG_VERSION}',
        'route':[{'id':i,'version':v} for i,v in catalog['cases']],
        'role':{'code':role['code'],'checksum':role_checksum(definition)}}


def install_working_on_stand(connection, *, publisher):
    """Только отдельный owned stand. Общий CLI публикации не принимает этот выбор."""
    from Api import m5_one_reply_catalog as bank, specialist_publication
    from Api.assessment.one_reply import require_stand

    require_stand(connection)
    contract = preview(one_reply=True)
    role = _role(connection, contract)
    return specialist_publication.publish(connection, publisher=publisher, role_id=role, route=contract["route"],
        reason="OR-03 · WORKING · только изолированный синтетический стенд", package_version=bank.PACKAGE_VERSION)


def _role(connection, contract):
    roles = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles p ON p.id=v.role_profile_id
        WHERE p.scope='base' AND p.code=%s AND v.status='published' AND v.checksum=%s""",
        (contract['role']['code'], contract['role']['checksum'])).fetchall()
    if len(roles) != 1:
        raise ValueError('SPECIALIST_TEST_PUBLISHED_SOURCES_REQUIRED')
    return roles[0]['id']


def publish(connection,*,publisher,principal):
    from Api import specialist_publication
    contract=preview()
    result=specialist_publication.publish(connection,publisher=publisher,role_id=_role(connection, contract),route=contract['route'],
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
        from Api.specialist_publication import require_installable
        require_installable()
        from Api.database import get_connection
        with get_connection() as c:
            _require_test_connection(c)
            result=publish(c,publisher=args.publisher_user_id,principal=principal)
    else:
        if args.publisher_user_id is not None:parser.error('--publisher-user-id requires --publish')
        result={'applied':False,**preview(one_reply=True)}
    print(json.dumps(result,ensure_ascii=False));return 0

if __name__=='__main__':raise SystemExit(main())
