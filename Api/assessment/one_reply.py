"""Закреплённые версии Specialist 2.4 WORKING и допуск контуров."""
import os
import re

from Api import m5_one_reply_catalog as bank
from Api.assessment import one_reply_presentation
from Api.m5_case_runtime import checksum
from Api.one_reply_profile import MANDATE_FIELD, MANDATE_SCHEMA_VERSION, read_mandate


# The original written 2.4 remains readable for its existing TEST assignments.
_SHARED_PACKAGES = (bank.PACKAGE_VERSION, bank.RELEASE_PACKAGE_VERSION)


def selected(program):
    return package_version(program) is not None


def package_version(program):
    if program.get("program_code", program.get("code")) != bank.PROGRAM_CODE:
        return None
    return bank.PROGRAM_PACKAGES.get(program.get("program_version", program.get("version")))


def synthetic():
    return (os.getenv("AGENT4K_ISOLATED_STAND") == "1"
            and os.getenv("AGENT4K_SYNTHETIC_ONLY") == "1"
            and bool(re.fullmatch(r"stand-10\.2:[a-f0-9]{48}", os.getenv("AGENT4K_STAND_MARKER", ""))))


def require_stand(connection):
    if not synthetic():
        raise PermissionError("ONE_REPLY_SYNTHETIC_STAND_REQUIRED")
    owned = connection.execute("""SELECT inet_server_addr() AS server_address FROM pg_database
        WHERE datname=current_database() AND datname ~ '^product4k_pytest_[a-f0-9]{32}$'
          AND datdba=(SELECT oid FROM pg_roles WHERE rolname=current_user)
          AND shobj_description(oid, 'pg_database')=%s
          AND inet_server_port()<>55432
          AND current_setting('server_version_num')::integer / 10000=16""",
        (os.environ["AGENT4K_STAND_MARKER"],)).fetchone()
    if (not owned or connection.info.host not in ("localhost", "127.0.0.1")
            or connection.info.hostaddr != "127.0.0.1" or connection.info.port == 55432):
        raise PermissionError("ONE_REPLY_SYNTHETIC_STAND_REQUIRED")
    if str(owned["server_address"]) != "127.0.0.1":
        # Docker в CI видит адрес контейнера. Нужна независимая аттестация кластера.
        from Api.assessment.legacy_cleanup_target import require_synthetic_cluster
        try:
            require_synthetic_cluster(connection)
        except ValueError as exc:
            raise PermissionError("ONE_REPLY_SYNTHETIC_STAND_REQUIRED") from exc


def admission():
    """Never infer TEST from a program version or a browser-supplied flag."""
    if synthetic():
        return "synthetic_only"
    if os.getenv("AGENT4K_SYNTHETIC_ONLY") == "1" or os.getenv("AGENT4K_STAND_MARKER"):
        return None
    from Api.shared_test_target import _require_test_environment
    try:
        _require_test_environment()
    except (ValueError, KeyError, OSError):
        return None
    return "shared_test"


def require_environment(connection):
    mode = admission()
    if mode == "shared_test":
        from Api.shared_test_target import _require_test_connection
        try:
            _require_test_connection(connection)
        except (ValueError, OSError) as exc:
            raise PermissionError("ONE_REPLY_TEST_DATABASE_REQUIRED") from exc
    elif mode == "synthetic_only":
        require_stand(connection)
    else:
        raise PermissionError("ONE_REPLY_SYNTHETIC_STAND_REQUIRED")
    return mode


def permitted_sql(alias):
    """Exclude incompatible assignments before claiming any work, including reports."""
    if not alias.isidentifier():
        raise ValueError("ASSESSMENT_SQL_ALIAS_INVALID")
    mode = admission()
    versions = ", ".join(f"'{version}'" for version in bank.PROGRAM_PACKAGES)
    if mode == "synthetic_only":
        allowed = versions
    elif mode == "shared_test":
        allowed = ", ".join(f"'{version}'" for version, package in bank.PROGRAM_PACKAGES.items()
                            if package in _SHARED_PACKAGES)
    else:
        allowed = None
    compatible = "FALSE"
    if allowed:
        compatible = (f"restricted.version IN ({allowed}) AND "
                      f"restricted.source_refs_json->'assessment_execution'->>'admission' = '{mode}'")
    return f"""NOT EXISTS (SELECT 1 FROM assessment_program_definitions restricted
        WHERE restricted.id={alias}.program_definition_id AND restricted.code='{bank.PROGRAM_CODE}'
          AND restricted.version IN ({versions}) AND ({compatible}) IS NOT TRUE)"""


def require_plan(connection, plan):
    if selected(plan.get("program", {})):
        # Plans created before shared TEST was available were synthetic by construction.
        if plan.get("admission", "synthetic_only") != require_program_environment(connection, package_version(plan["program"])):
            raise PermissionError("ONE_REPLY_ENVIRONMENT_MISMATCH")


def require_program_environment(connection, version):
    mode = require_environment(connection)
    if version not in _SHARED_PACKAGES and mode != "synthetic_only":
        raise PermissionError("ONE_REPLY_SYNTHETIC_STAND_REQUIRED")
    return mode


def require_publication_version(connection, version):
    mode = require_program_environment(connection, version)
    if mode == "shared_test" and version != bank.RELEASE_PACKAGE_VERSION:
        raise ValueError("ONE_REPLY_SUPERSEDED_PUBLICATION")
    return mode


def mechanism(package_version=bank.PACKAGE_VERSION):
    from Api.assessment import aggregation, m6_input, m6_result, one_reply_templates
    from Api.m8_report_package import one_reply_scope

    as_ref = one_reply_templates.prompts()["ref"]
    current = (m6_result.ONE_REPLY_VERSION, "ea72fd59a2d4be372f0dda25cfa320e4e68bed0251801722d5f07c8f34806aa4")
    opportunity = (m6_result.ONE_REPLY_OPPORTUNITY_VERSION,
                   "37937a16d73ca48c7e132639227c56668299f82cc77db6b405f9fd5203d53577")
    version, expected = {
        bank.PACKAGE_VERSION: current,
        bank.BACKGROUND_PACKAGE_VERSION: current,
        bank.OPPORTUNITY_PACKAGE_VERSION: opportunity,
        bank.COMPLETENESS_PACKAGE_VERSION: opportunity,
        bank.RELEASE_PACKAGE_VERSION: opportunity,
    }[package_version]
    m6_ref = m6_input.prompt_package(version)["ref"]
    if m6_ref["checksum"] != expected:
        raise ValueError("M6_PROMPT_CHECKSUM_MISMATCH")
    refs = {"as_prompt_package": as_ref, "m6_mechanism": m6_ref, "report_scope": one_reply_scope()}
    if package_version in (bank.COMPLETENESS_PACKAGE_VERSION, bank.RELEASE_PACKAGE_VERSION):
        rule = {"id": "assessment_total", "version": aggregation.PROGRAM_VERSION,
                "checksum": "cbe40808e93dd4c1e34380f34867f39fab117bfc8708bfe87267997369fa76ee"}
        aggregation.load_pinned({"calculation_rule": rule})
        refs["calculation_rule"] = rule
    return refs


def execution(source, catalog_checksum, *, admission="synthetic_only", material_presentation=None):
    manifest = source["manifest"]
    return {
        "schema_version": 1, "catalog_checksum": catalog_checksum,
        "package": {"id": manifest["id"], "version": manifest["version"],
                    "manifest_checksum": source["ref"]["checksum"]},
        "timing": manifest["program_timing"], "execution": manifest["execution"],
        "admission": admission, "source_status": manifest["source_status"], "CURRENT": manifest["CURRENT"],
        **({one_reply_presentation.FIELD: material_presentation} if material_presentation is not None else {}),
        **({"m8_descriptive_wire": manifest["m8_descriptive_wire"]} if "m8_descriptive_wire" in manifest else {}),
        "mechanism": mechanism(manifest["version"]),
        "route": [{"id": item["case_id"], "version": item["case_version"], "reply": item["reply"],
                   "checksum": checksum(source["cases"][item["case_id"], item["case_version"]])}
                  for item in manifest["cases"]],
    }


def validate(program, definition):
    mode = admission()
    if not (selected(program) and mode and program.get("assignment_ref") == "specialist-pilot"):
        raise ValueError("ONE_REPLY_PROGRAM_BINDING_INVALID")
    version = package_version(program)
    if version not in _SHARED_PACKAGES and mode != "synthetic_only":
        raise ValueError("ONE_REPLY_PROGRAM_BINDING_INVALID")
    source = bank.load_catalog(bank.ROOT / bank.package_path(version), package_version=version)
    field = one_reply_presentation.FIELD
    if version == bank.RELEASE_PACKAGE_VERSION and definition.get(field) != source["manifest"][field]:
        raise ValueError("ONE_REPLY_RELEASE_PRESENTATION_REQUIRED")
    if field in definition:
        one_reply_presentation.validate_reference(definition[field], source)
    if (program.get("program_name", program.get("name")) != source["manifest"]["program"]["name"]
            or program.get("mode") != "dialogue"
            or definition != execution(source, definition["catalog_checksum"], admission=mode,
                                       material_presentation=definition.get(field))):
        raise ValueError("ONE_REPLY_PROGRAM_BINDING_INVALID")


def confirmed_context(connection, assignment_id, user_id, professional):
    """Использовать отдельное подтверждение М4 только для выбранного назначения на стенде."""
    from Api.assessment_contexts import context_checksum

    if not synthetic():
        return professional
    program = connection.execute("""SELECT p.code,p.version
        FROM assessments a JOIN assessment_program_definitions p ON p.id=a.program_definition_id
        WHERE a.assignment_id=%s AND a.owner_user_id=%s""", (assignment_id, user_id)).fetchone()
    if not program or not selected(program):
        return professional
    require_stand(connection)
    record = connection.execute("""SELECT v.id,v.identity_json,v.professional_context_json,v.checksum
        FROM assessment_user_context_versions v
        JOIN assessment_user_contexts u ON u.id=v.user_context_id
        JOIN organization_assessment_assignments a ON a.organization_id=u.organization_id
          AND a.recipient_user_id=u.user_id
        WHERE a.id=%s AND u.user_id=%s AND v.status='confirmed' AND v.confirmed_by_user_id=u.user_id
          AND v.professional_context_json->>'one_reply_assignment'=%s
        ORDER BY v.version DESC LIMIT 1""", (assignment_id, user_id, str(assignment_id))).fetchone()
    if record is None:
        return professional
    data = record["professional_context_json"]
    if context_checksum({"identity": record["identity_json"], "professional": data}) != record["checksum"]:
        raise ValueError("ASSESSMENT_PROFILE_CHECKSUM_MISMATCH")
    mandate, _ = read_mandate(data)
    if mandate is None:
        raise ValueError("ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED")
    return {**professional, "position_or_status": data["position_or_status"],
            MANDATE_FIELD: {**mandate, "schema_version": MANDATE_SCHEMA_VERSION, "assignment_id": assignment_id},
            "mandate_source": {"id": record["id"], "checksum": record["checksum"]}}
