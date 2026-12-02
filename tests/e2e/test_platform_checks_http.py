from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from Api import routes
from Api.org_access import AdminScope
from Api.platform_checks import CheckJournal, CheckRun, Executor, Stage, now, save_file
from scripts.platform_check_evidence import register_source

pytestmark = pytest.mark.e2e
URL = "/users/admin/platform-checks"
SOURCE = Path("docs/evc/evidence/pilot-program-publication-execution/published-release-source.json")
SOURCE_SHA = "09892e3882380d530e42142f4128884a2771861907c4c0c414e0f143e1fbe10b"


@pytest.fixture
def checks(tmp_path, monkeypatch):
    journal = CheckJournal(tmp_path / "journal")
    journal.initialize()
    monkeypatch.setenv("P4K_PLATFORM_CHECKS_DIR", str(journal.root))
    monkeypatch.delenv("P4K_PLATFORM_CHECKS_COMMANDS", raising=False)
    programs = []

    @contextmanager
    def database():
        yield object()

    def scope(_connection, user):
        if not user:
            raise HTTPException(401)
        return AdminScope(is_superadmin=user.id == 1, organization_ids=(3,), actor_user_id=user.id)

    monkeypatch.setattr(routes, "get_connection", database)
    monkeypatch.setattr(routes, "_get_admin_scope_or_403", scope)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token",
                        lambda token: SimpleNamespace(id=int(token)) if token in {"1", "2"} else None)
    monkeypatch.setattr(routes.assessment_programs, "list_published", lambda _connection: programs)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app, cookies={routes.SESSION_COOKIE_NAME: "1"}) as http:
        yield http, journal, programs


def test_source_and_role_gate(checks, monkeypatch):
    http, journal, _ = checks
    run_id = uuid4().hex
    command = {"profile": "assessment", "operation_id": str(uuid4())}
    for role, expected in (("", 401), ("2", 403)):
        http.cookies.set(routes.SESSION_COOKIE_NAME, role)
        for path in (URL, URL + "/programs", URL + f"/runs/{run_id}"):
            assert http.get(path).status_code == expected
        assert http.post(URL + "/runs", json=command).status_code == expected
        assert http.post(URL + f"/runs/{run_id}/stop").status_code == expected
    http.cookies.set(routes.SESSION_COOKIE_NAME, "1")
    assert http.get(URL).json()["items"] == []
    assert http.get(URL + f"/runs/{run_id}").status_code == 404
    assert http.get(URL + "/runs/not-a-run").status_code == 422
    assert http.post(URL + "/runs", json=command).status_code == 503
    (journal.runs / f"{run_id}.json").write_text("{")
    incomplete = http.get(URL + f"/runs/{run_id}")
    assert incomplete.headers["Cache-Control"] == "no-store"
    assert incomplete.json()["status"] == "incomplete"
    assert incomplete.json()["run_id"] == run_id
    monkeypatch.delenv("P4K_PLATFORM_CHECKS_DIR")
    assert http.get(URL).status_code == 503
    assert http.get(URL + f"/runs/{run_id}").status_code == 503


def test_first_milestone_and_checksum_use_exact_published_release(checks):
    http, journal, programs = checks
    release = register_source(journal, SOURCE, SOURCE_SHA, "1.2")
    program = {**release.model_dump(exclude={"source_sha256"}), "name": "Пилот"}
    programs.extend([program, {**program, "id": 3, "catalog_version_id": 99, "version": "2.0"},
                     {**program, "id": 4, "code": "student_pilot"}])
    assert [item["compatibility"] for item in http.get(URL + "/programs").json()["items"]] == [
        "compatible", "different_profile", "different_profile",
    ]
    first = CheckRun(
        run_id=uuid4().hex, profile="first", status="succeeded", release=release,
        execution_contract="assessment-first-case/1.1", mode="controlled",
        started_at=now(), finished_at=now(), cleanup="verified", assessment_answers=0,
        stages=[Stage(stage="first_case_started", cycle_id=uuid4(), assessment_situation_id=uuid4())],
    )
    journal.put(first)
    neutral = CheckRun(run_id=uuid4().hex, profile="assessment", status="incomplete")
    journal.put(neutral)
    response = http.get(URL, params={"profile": "assessment", "release_id": 2}).json()
    assert response["items"] == []
    assert response["availability"] is None
    assert response["first_milestone"]["run_id"] == first.run_id
    assert http.get(URL, params={"profile": "assessment", "release_id": 3}).json()["first_milestone"] is None
    assert http.get(URL, params={"profile": "assessment", "release_id": 41}).status_code == 404
    assert http.get(URL, params={"profile": "assessment"}).json()["items"][0]["run_id"] == neutral.run_id
    journal.put(first.model_copy(update={"stages": []}))
    invalid = http.get(URL + f"/runs/{first.run_id}").json()
    assert invalid["status"] == "incomplete"
    assert invalid["assessment_answers"] is None
    journal.put(first)
    save_file(journal.sources / f"{SOURCE_SHA}.json", b"{}")
    assert http.get(URL + "/programs").json()["items"][0]["compatibility"] == "source_unavailable"
    assert http.get(URL + f"/runs/{first.run_id}").json()["status"] == "incomplete"


def test_report_claim_requires_a_single_confirmed_cycle(checks):
    http, journal, _ = checks
    cycle, first_as, result = uuid4(), uuid4(), uuid4()
    stages = [
        Stage(stage="first_case_started", cycle_id=cycle, assessment_situation_id=first_as),
        Stage(stage="assessment_situation_closed", cycle_id=cycle, assessment_situation_id=first_as),
        Stage(stage="collection_closed", cycle_id=cycle, c46_revision_id=uuid4()),
        Stage(stage="results_ready", cycle_id=cycle, results_revision_id=result),
        Stage(stage="report_opened", cycle_id=cycle, results_revision_id=result, report_id=uuid4(),
              report_revision_no=1),
    ]
    run = CheckRun(run_id=uuid4().hex, profile="assessment", status="succeeded", cleanup="verified",
                   started_at=now(), finished_at=now(), execution_contract="assessment-execution-contour/2",
                   mode="controlled", stages=stages)
    journal.put(run)
    address = URL + f"/runs/{run.run_id}"
    assert http.get(address).json()["status"] == "succeeded"
    for changed in (stages[:-1], [*stages[:-1], stages[-1].model_copy(update={"cycle_id": uuid4()})],
                    [*stages[:-1], stages[-1].model_copy(update={"results_revision_id": uuid4()})]):
        journal.put(run.model_copy(update={"stages": changed}))
        assert http.get(address).json()["status"] == "incomplete"


def test_incomplete_receipt_without_stages_hides_unconfirmed_details(checks):
    http, journal, _ = checks
    run = CheckRun(run_id=uuid4().hex, profile="first", status="incomplete",
                   reason="RECEIPT_INCOMPLETE", assessment_answers=1)
    foreign_details = {field: str(uuid4()) for field in ("cycle_id", "assessment_situation_id", "session_id")}
    saved = {**run.model_dump(mode="json"), **foreign_details}
    save_file(journal.runs / f"{run.run_id}.json", json.dumps(saved).encode())

    receipt = http.get(URL + f"/runs/{run.run_id}")
    assert receipt.status_code == 200
    data = receipt.json()
    assert data["status"] == "incomplete"
    assert data["stages"] == []
    assert data["assessment_answers"] is None
    assert all(value not in receipt.text for value in foreign_details.values())
    assert http.get(URL).json()["items"] == [data]


def test_repeated_commands_and_disconnected_executor(checks, monkeypatch):
    http, journal, _ = checks
    monkeypatch.setenv("P4K_PLATFORM_CHECKS_COMMANDS", "1")
    executor = Executor(checked_at=now(), assessment=True)
    save_file(journal.root / "executor.json", executor.model_dump_json().encode())
    assert http.get(URL, params={"profile": "assessment"}).json()["availability"]["start_available"]
    assert not http.get(URL, params={"profile": "first"}).json()["availability"]["start_available"]
    operation = str(uuid4())
    body = {"profile": "assessment", "operation_id": operation}
    with ThreadPoolExecutor(2) as threads:
        replies = list(threads.map(lambda _: http.post(URL + "/runs", json=body), range(2)))
    assert [reply.status_code for reply in replies] == [202, 202]
    assert replies[0].json() == replies[1].json()
    run_id = replies[0].json()["run_id"]
    assert http.get(URL + f"/operations/{operation}").json()["run_id"] == run_id
    assert http.post(URL + "/runs", json={**body, "profile": "first"}).status_code == 409
    assert http.post(URL + "/runs", json={**body, "release_id": 2}).status_code == 422
    assert http.post(URL + "/runs", json={**body, "operation_id": str(uuid4())}).status_code == 409
    endpoint = URL + f"/runs/{run_id}/stop"
    stopped = http.post(endpoint).json()
    assert stopped["status"] == "stopped"
    assert stopped["cleanup"] == "not_needed"
    assert http.post(endpoint).json() == stopped
    assert len(journal.list()) == 1
    stale = executor.model_copy(update={"checked_at": now() - timedelta(minutes=1)})
    save_file(journal.root / "executor.json", stale.model_dump_json().encode())
    assert not http.get(URL, params={"profile": "assessment"}).json()["availability"]["start_available"]
    assert http.post(URL + "/runs", json={**body, "operation_id": str(uuid4())}).status_code == 503
    assert http.get(URL + f"/runs/{run_id}").json() == stopped
