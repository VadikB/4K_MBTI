"""Просмотр закреплённого «Специалист 2.4» или публикация на общем TEST.

Требуется явный --package-version. Подключение к БД только с --publish или --verify.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from Api import m5_one_reply_catalog as written
from Api.shared_test_target import _require_test_environment,_require_test_connection

ROOT=Path(__file__).resolve().parents[1]


def preview(*, one_reply=False, package_version=None):
    from Api import m5_specialist_passport_catalog
    from Api.specialist_publication import require_installable
    if one_reply or package_version is not None:
        version = package_version or written.PACKAGE_VERSION
        catalog = written.load_catalog(ROOT / written.package_path(version), package_version=version)
    else:
        source = m5_specialist_passport_catalog
        require_installable(source.PACKAGE_VERSION)
        catalog = source.load_catalog(ROOT / source.CATALOG_PATH)
    from Api.assessment_role_profiles import role_checksum
    package=json.loads((ROOT/'assessment_definitions/role_profiles/competencies_4k/1.1/base_roles.json').read_text(encoding='utf-8'))
    role=next(r for r in package['base_roles'] if r['code']=='specialist_expert')
    definition={'schema_version':1,'kind':'base_role','methodology_version':'1.1',**role}
    manifest = catalog["manifest"]
    program, catalog_ref = manifest["program"], catalog["ref"]
    result = {'program': f"{program['code']}@{program['version']}",
        **({key: manifest[key] for key in ('source_status', 'CURRENT')} if 'CURRENT' in manifest else {}),
        'catalog': f"{catalog_ref['id']}@{catalog_ref['version']}",
        'route':[{'id':i,'version':v} for i,v in catalog['cases']],
        'role':{'code':role['code'],'checksum':role_checksum(definition)}}
    if manifest["version"] == written.RELEASE_PACKAGE_VERSION:
        from Api.assessment import one_reply as runtime, one_reply_confirmation, one_reply_presentation
        from Api.assessment import participant_opening, submission
        from Api.assessment_methodology_publication import load_verified_m2_package

        presentation = manifest[one_reply_presentation.FIELD]
        one_reply_presentation.validate_reference(presentation, catalog)
        one_reply_confirmation._conditions()
        result.update(
            program_name=program["name"], admission="shared_test",
            package={"id": manifest["id"], "version": manifest["version"], "manifest_checksum": catalog_ref["checksum"]},
            m2_checksum=load_verified_m2_package()["manifest"]["artifact"]["sha256"],
            execution_contract=manifest["execution"]["contract"], execution=manifest["execution"],
            timing=manifest["program_timing"], mechanism=runtime.mechanism(manifest["version"]),
            material_presentation=presentation,
            assignment_contracts={
                "mandate_conditions_checksum": one_reply_confirmation.CONDITIONS_SHA256,
                "m8_descriptive_wire": manifest["m8_descriptive_wire"],
                "submission_contract": submission.CONTRACT,
                participant_opening.FIELD: participant_opening.CONTRACT,
            },
        )
    return result


def install_working_on_stand(connection, *, publisher, package_version=None):
    """Только отдельный синтетический стенд с проверяемым владельцем."""
    from Api import m5_one_reply_catalog as bank, specialist_publication
    from Api.assessment.one_reply import require_stand

    require_stand(connection)
    contract = preview(package_version=package_version or bank.PACKAGE_VERSION)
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


def publish_test_one_reply(connection, *, publisher, principal, verify_only=False):
    """Publish the release package without connecting an organization."""
    from Api import specialist_publication
    from Api.assessment import one_reply

    admission = one_reply.require_environment(connection)
    if admission != "shared_test":
        raise PermissionError("ONE_REPLY_SHARED_TEST_REQUIRED")
    contract = preview(package_version=written.RELEASE_PACKAGE_VERSION)
    role_id = _role(connection, contract)
    result = specialist_publication.publish(
        connection, publisher=publisher, role_id=role_id, route=contract["route"],
        reason=f"Specialist 2.4 · shared TEST · WORKING · CURRENT=False · operator={principal}",
        package_version=written.RELEASE_PACKAGE_VERSION,
        verify_only=verify_only,
    )
    # publish() verifies the full package, roles, configuration and saved definition before returning.
    return {
        "applied": not verify_only, "principal": principal, "publisher_user_id": publisher,
        "role_version_id": role_id, "package_version": written.RELEASE_PACKAGE_VERSION,
        **contract, **result, "readback": "PASS",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish", action="store_true", help="Опубликовать на общем TEST")
    mode.add_argument("--verify", action="store_true", help="Повторно сверить установленную редакцию без записи")
    parser.add_argument("--package-version", choices=[written.RELEASE_PACKAGE_VERSION], required=True,
                        help="Версия закреплённого пакета итоговой редакции")
    parser.add_argument("--publisher-user-id", type=int, help="ID издателя с правом configuration.publish")
    args = parser.parse_args(argv)
    if args.publish or args.verify:
        if not args.publisher_user_id or args.publisher_user_id < 1:
            parser.error("--publish and --verify require positive --publisher-user-id")
        principal = _require_test_environment()
        from Api.database import get_connection

        with get_connection() as c:
            if args.verify:
                c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            _require_test_connection(c)
            result = publish_test_one_reply(
                c, publisher=args.publisher_user_id, principal=principal, verify_only=args.verify,
            )
    else:
        if args.publisher_user_id is not None:
            parser.error("--publisher-user-id requires --publish or --verify")
        result = {"applied": False, **preview(package_version=args.package_version)}
    print(json.dumps(result, ensure_ascii=False))
    return 0

if __name__=='__main__':raise SystemExit(main())
