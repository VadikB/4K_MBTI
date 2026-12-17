"""Owned synthetic data and numeric readback for the combined browser contract."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.test_stand import environment, owned


def readback(connection, state):
    data = state["f23_f10_f11"]
    organization_id = data["organization_id"]
    user_id = data["user_id"]
    membership = connection.execute("""SELECT role,is_participant FROM organization_memberships
        WHERE organization_id=%s AND user_id=%s""", (organization_id, user_id)).fetchone()
    connections = connection.execute("""SELECT program_definition_id,is_current,operation_id,
        superseded_at IS NOT NULL AS superseded FROM organization_assessment_program_connections
        WHERE organization_id=%s ORDER BY id""", (organization_id,)).fetchall()
    assignment = connection.execute("""SELECT id,assignment_ref,questionnaire_revision_id
        FROM organization_assessment_assignments WHERE organization_id=%s AND recipient_user_id=%s
        ORDER BY id DESC LIMIT 1""", (organization_id, user_id)).fetchone()
    binding = connection.execute("""SELECT assessment_configuration_id,role_profile_version_id,
        questionnaire_revision_id FROM organization_assessment_source_bindings
        WHERE assignment_id=%s ORDER BY id DESC LIMIT 1""", (assignment["id"],)).fetchone() if assignment else None
    assessment = connection.execute("""SELECT assessment_id,assignment_id,owner_user_id,program_definition_id,
        program_checksum,catalog_version_id,profile_id,plan_json,plan_checksum,status,started_at,closed_at,close_reason
        FROM assessments WHERE assignment_id=%s""", (assignment["id"],)).fetchone() if assignment else None
    cycles = connection.execute("""SELECT assignment_id,personalized_profile_id,
        profile_ref_json,selected_role_ref_json,target_set_json,parameter_sources_json,status
        FROM m5_cycles WHERE owner_user_id=%s AND organization_id=%s ORDER BY id""",
        (user_id, organization_id)).fetchall()
    reports = connection.execute("""SELECT p.id,p.c67_checksum,rr.id AS results_revision_id,rr.payload_checksum
        FROM m8_reports p JOIN m8_result_revisions rr ON rr.id=p.result_revision_id
        JOIN m8_results r ON r.id=rr.results_id WHERE r.assessment_id=%s ORDER BY p.id""",
        (assessment["assessment_id"],)).fetchall() if assessment else []
    return {
        "membership": dict(membership) if membership else None,
        "role_only": connection.execute("""SELECT u.email, m.role, m.is_participant
            FROM users u LEFT JOIN organization_memberships m ON m.user_id=u.id
            WHERE u.email='role-only@example.test'""").fetchone(),
        "connections": [dict(row) for row in connections],
        "control_connections": connection.execute("""SELECT COUNT(*) AS n
            FROM organization_assessment_program_connections WHERE organization_id=%s""",
            (data["control_organization_id"],)).fetchone()["n"],
        "assignment": dict(assignment) if assignment else None,
        "binding": dict(binding) if binding else None,
        "assessment": dict(assessment) if assessment else None,
        "cycles": [dict(row) for row in cycles],
        "reports": reports,
        "superadmin_memberships": connection.execute("""SELECT COUNT(*) AS n
            FROM organization_memberships WHERE user_id=%s""", (data["superadmin_id"],)).fetchone()["n"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["publish", "readback", "seed-report"])
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    state = json.loads(args.state.read_text())
    with owned(state):
        from Api.database import get_connection
        if args.action == "publish":
            from Api import assessment_programs
            from tests.assessment_assignment_fixtures import synthetic_catalog_execution

            with get_connection() as connection:
                org = connection.execute("SELECT id FROM organizations WHERE code='e102_synthetic'").fetchone()
                control = connection.execute("SELECT id FROM organizations WHERE code='e102_other'").fetchone()
                user = connection.execute("SELECT id FROM users WHERE email='participant@example.test'").fetchone()
                superadmin = connection.execute("SELECT id FROM users WHERE email='superadmin@example.test'").fetchone()
                state["f23_f10_f11"] = {"organization_id": org["id"],
                    "control_organization_id": control["id"], "user_id": user["id"],
                    "superadmin_id": superadmin["id"]}
                config = connection.execute("""SELECT id,catalog_version_id,methodology_version_id,scenario_version_id,
                    prompt_bundle_checksum FROM assessment_configurations
                    WHERE code='e102_controlled_catalog' AND status='published'""").fetchone()
                role = connection.execute("""SELECT version.id FROM assessment_role_profile_versions version
                    JOIN assessment_role_profiles role ON role.id=version.role_profile_id
                    WHERE role.code='specialist_expert' AND version.status='published'
                    ORDER BY version.version DESC LIMIT 1""").fetchone()
                source_refs = {key: config[key] for key in (
                    "methodology_version_id", "scenario_version_id", "prompt_bundle_checksum")}
                source_refs["assessment_execution"] = synthetic_catalog_execution(
                    connection, config["catalog_version_id"], role_code="specialist_expert")
                rows = []
                for version in ("1.0", "2.0"):
                    program = assessment_programs.publish_definition(connection, program={
                        "code": "f23-f10-f11-synthetic", "version": version,
                        "name": "Синтетическая программа " + version,
                        "assignment_ref": "f23-f10-f11-synthetic", "mode": "dialogue",
                        "assessment_configuration_id": config["id"], "catalog_version_id": config["catalog_version_id"],
                        "source_refs_json": source_refs,
                    }, role_ids=[role["id"]], publisher_user_id=superadmin["id"])
                    rows.append({key: program[key] for key in ("id", "version", "definition_checksum")})
                assignable = {row["id"] for row in assessment_programs.list_assignable(connection)}
                assert {row["id"] for row in rows}.issubset(assignable)
                state["f23_f10_f11"]["programs"] = rows
                connection.commit()
            args.state.write_text(json.dumps(state))
            print(json.dumps({"program_versions": [row["version"] for row in rows],
                              "published": len(rows) == 2}))
        elif args.action == "readback":
            with get_connection() as connection:
                print(json.dumps(readback(connection, state), default=str))
        else:
            from tests.path_admin_browser_inputs import seed_cabinet_report
            from tests.path_admin_contract_checks import confirm_participant_profile

            user_id = state["f23_f10_f11"]["user_id"]
            profile_id = confirm_participant_profile({"member": user_id})
            with get_connection() as connection:
                assessment = readback(connection, state)["assessment"]
                assert assessment["profile_id"] == profile_id and assessment["status"] == "planned"
                identity = assessment["assessment_id"]
                # This scenario checks access across role changes. The report fixture
                # preserves the actual assignment, confirmed profile and frozen plan.
                connection.execute("""UPDATE assessments SET status='collection_closed',
                    started_at=NOW()-INTERVAL '1 minute',closed_at=NOW(),close_reason='route_completed'
                    WHERE assessment_id=%s""", (identity,))
                report = seed_cabinet_report(
                    connection, user_id, None, identity, "ready", is_assessment=True, pdf_ready=True)
                connection.commit()
            print(json.dumps({**report, "assessment_id": str(identity)}))


if __name__ == "__main__":
    if os.getenv("AGENT4K_ISOLATED_STAND") != "1":
        state_arg = Path(sys.argv[sys.argv.index("--state") + 1])
        state_value = json.loads(state_arg.read_text())
        subprocess.run([sys.executable, __file__, *sys.argv[1:]],
            cwd=ROOT, env=environment(state_value), check=True)
        raise SystemExit(0)
    main()
