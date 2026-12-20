"""Просмотр Specialist 2.4 (WORKING, CURRENT=False) или явный выпуск только на общем TEST.

Без --publish подключения к БД нет. Выпуск 2.3 закрыт.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from Api.shared_test_target import _require_test_environment,_require_test_connection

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


def install_working_on_stand(connection, *, publisher, package_version=None):
    """Только отдельный синтетический стенд с проверяемым владельцем."""
    from Api import m5_one_reply_catalog as bank, specialist_publication
    from Api.assessment.one_reply import require_stand

    require_stand(connection)
    contract = preview(one_reply=True)
    role = _role(connection, contract)
    return specialist_publication.publish(connection, publisher=publisher, role_id=role, route=contract["route"],
        reason="Specialist · WORKING · только изолированный синтетический стенд",
        package_version=package_version or bank.PACKAGE_VERSION)


def _role(connection, contract):
    roles = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles p ON p.id=v.role_profile_id
        WHERE p.scope='base' AND p.code=%s AND v.status='published' AND v.checksum=%s""",
        (contract['role']['code'], contract['role']['checksum'])).fetchall()
    if len(roles) != 1:
        raise ValueError('SPECIALIST_TEST_PUBLISHED_SOURCES_REQUIRED')
    return roles[0]['id']


def publish(connection,*,publisher,principal):
    """Историческая точка входа для проверок отзыва 2.3."""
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


def publish_test_one_reply(connection, *, publisher, principal):
    """Use the verified shared TEST and the complete 2.4 package without connecting an organization."""
    from Api import m5_one_reply_catalog as bank, specialist_publication
    from Api.assessment import one_reply

    admission = one_reply.require_environment(connection)
    if admission != "shared_test":
        raise PermissionError("ONE_REPLY_SHARED_TEST_REQUIRED")
    contract = preview(one_reply=True)
    role_id = _role(connection, contract)
    result = specialist_publication.publish(
        connection, publisher=publisher, role_id=role_id, route=contract["route"],
        reason=f"Specialist 2.4 · shared TEST · WORKING · CURRENT=False · operator={principal}",
        package_version=bank.PACKAGE_VERSION,
    )
    # publish() verifies the full package, roles, configuration and saved definition before returning.
    manifest = bank.trusted_manifest()
    return {
        "applied": True, "principal": principal, "publisher_user_id": publisher, "admission": admission,
        "role_version_id": role_id, "package_version": bank.PACKAGE_VERSION,
        "execution_contract": manifest["execution"]["contract"], "timing": manifest["program_timing"],
        **contract, **result, "readback": "PASS",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--publish", action="store_true", help="Опубликовать на общем TEST")
    parser.add_argument("--one-reply", action="store_true", help="Подтвердить выбор письменной версии 2.4")
    parser.add_argument("--publisher-user-id", type=int, help="ID издателя с правом configuration.publish")
    args = parser.parse_args(argv)
    if args.publish:
        if not args.publisher_user_id or args.publisher_user_id < 1:
            parser.error("--publish requires positive --publisher-user-id")
        principal = _require_test_environment()
        if not args.one_reply:
            from Api.assessment import retirement
            raise ValueError(retirement.ERROR)
        from Api.database import get_connection

        with get_connection() as c:
            _require_test_connection(c)
            result = publish_test_one_reply(c, publisher=args.publisher_user_id, principal=principal)
    else:
        if args.publisher_user_id is not None:
            parser.error("--publisher-user-id requires --publish")
        result = {"applied": False, **preview(one_reply=True)}
    print(json.dumps(result, ensure_ascii=False))
    return 0

if __name__=='__main__':raise SystemExit(main())
