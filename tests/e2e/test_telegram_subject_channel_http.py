from contextlib import contextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import telegram_channel_routes as routes
from Api.config import (
    TelegramIsolatedAssignment,
    _parse_additional_telegram_subject_projects,
    _parse_telegram_isolated_assignment,
)

pytestmark = pytest.mark.e2e
TOKEN = "synthetic-service-token-at-least-32-characters"
SUBJECT = str(uuid4())
ADDITIONAL_SUBJECT = str(uuid4())


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(routes.settings, "tg_bot_integration_token", TOKEN)
    monkeypatch.setattr(routes.settings, "tg_student_channel_enabled", True)
    monkeypatch.setattr(routes.settings, "tg_student_organization_id", 17)
    monkeypatch.setattr(
        routes.settings, "tg_student_allowed_subjects", frozenset({SUBJECT})
    )
    monkeypatch.setattr(routes.settings, "tg_student_allowed_project_code", "SYNTH-1")
    monkeypatch.setattr(routes.settings, "tg_student_additional_subject_projects", {})
    monkeypatch.setattr(routes.settings, "tg_student_isolated_assignment", None)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def request(subject=SUBJECT):
    return dict(
        source_system="telegram_student_bot",
        external_subject_ref=subject,
        organization_ref="organization:17",
    )


def test_subject_route_fails_closed_before_database(client, monkeypatch):
    def forbidden():
        raise AssertionError("Database must not be opened")

    monkeypatch.setattr(routes, "get_connection", forbidden)
    assert (
        client.post("/integration/v1/subjects/resolve", json=request()).status_code
        == 401
    )
    headers = {"Authorization": "Bearer " + TOKEN}
    assert (
        client.post(
            "/integration/v1/subjects/resolve",
            json=request(str(uuid4())),
            headers=headers,
        ).status_code
        == 404
    )
    monkeypatch.setattr(routes.settings, "tg_student_channel_enabled", False)
    assert (
        client.post(
            "/integration/v1/subjects/resolve", json=request(), headers=headers
        ).status_code
        == 503
    )


def test_subject_contract_has_no_identity_or_login_fields(client, monkeypatch):
    class Connection:
        def commit(self):
            pass

    @contextmanager
    def connection():
        yield Connection()

    monkeypatch.setattr(routes, "get_connection", connection)
    seen = []

    def resolve(c, **kwargs):
        seen.append(kwargs)
        return {
            "external_subject_ref": SUBJECT,
            "status": "provisioned",
            "runtime_owner_id": 999,
        }

    monkeypatch.setattr(routes.subjects, "resolve", resolve)
    response = client.post(
        "/integration/v1/subjects/resolve",
        json=request(),
        headers={"Authorization": "Bearer " + TOKEN},
    )
    assert response.status_code == 200
    assert response.json() == {"external_subject_ref": SUBJECT, "status": "provisioned"}
    assert seen == [{"external_subject_ref": SUBJECT, "organization_id": 17}]
    assert (
        client.post(
            "/integration/v1/subjects/resolve",
            json={**request(), "email": "synthetic@example.test"},
            headers={"Authorization": "Bearer " + TOKEN},
        ).status_code
        == 422
    )


def test_published_role_route_uses_validated_definition(client, monkeypatch):
    @contextmanager
    def connection():
        yield object()

    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes, "load_published_role_profile", lambda c, version_id: {
        "id": version_id, "code": "specialist_expert", "version": 1,
        "definition": {"methodology_version": "1.1"}, "checksum": "a" * 64,
    })
    response = client.get(
        "/integration/v1/role-profile-versions/2",
        headers={"Authorization": "Bearer " + TOKEN},
    )
    assert response.status_code == 200
    assert response.json() == {
        "id": 2, "code": "specialist_expert", "version": 1,
        "methodology_version": "1.1", "checksum": "a" * 64,
    }


def test_context_rejects_other_project_before_database(client, monkeypatch):
    def forbidden():
        raise AssertionError("Database must not be opened")

    monkeypatch.setattr(routes, "get_connection", forbidden)
    response = client.post(
        "/integration/v1/educational-contexts/prepare",
        headers={"Authorization": "Bearer " + TOKEN},
        json={
            "snapshot": {
                "participant": {"external_subject_ref": SUBJECT},
                "project": {"code": "OTHER"},
            },
            "checksum": "a" * 64,
        },
    )
    assert response.status_code == 404


@pytest.mark.parametrize("raw_value", ["[]", "{", '{"invalid":"SYNTH-2"}', "{}{}"])
def test_additional_subject_config_rejects_invalid_values(raw_value):
    with pytest.raises(ValueError, match="INVALID_TG_STUDENT_ADDITIONAL_SUBJECT_PROJECTS"):
        _parse_additional_telegram_subject_projects(raw_value)


def test_additional_subject_config_rejects_duplicate_keys():
    with pytest.raises(ValueError, match="INVALID_TG_STUDENT_ADDITIONAL_SUBJECT_PROJECTS"):
        _parse_additional_telegram_subject_projects(
            f'{{"{SUBJECT}":"SYNTH-1","{SUBJECT}":"SYNTH-2"}}'
        )


@pytest.mark.parametrize(
    ("subject", "project", "status"),
    [
        (SUBJECT, "SYNTH-1", 200),
        (ADDITIONAL_SUBJECT, "SYNTH-2", 200),
        (SUBJECT, "SYNTH-2", 404),
        (ADDITIONAL_SUBJECT, "SYNTH-1", 404),
        (ADDITIONAL_SUBJECT, "OTHER", 404),
    ],
)
def test_additional_scope_isolated_at_prepare_and_readback(
    client, monkeypatch, subject, project, status,
):
    monkeypatch.setattr(
        routes.settings,
        "tg_student_additional_subject_projects",
        _parse_additional_telegram_subject_projects(
            f'{{"{ADDITIONAL_SUBJECT}":"SYNTH-2","{SUBJECT}":"OTHER"}}'
        ),
    )

    class Connection:
        def commit(self):
            pass

    @contextmanager
    def connection():
        yield Connection()

    snapshot = {"participant": {"external_subject_ref": subject}, "project": {"code": project}}
    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes.channel, "prepare", lambda *args, **kwargs: {"assignment_ref": "synthetic"})
    monkeypatch.setattr(routes.channel, "refresh", lambda *args: {"status": "preparing"})
    monkeypatch.setattr(routes.channel, "context", lambda *args: {
        "organization_id": 17,
        "external_subject_ref": subject,
        "snapshot_json": snapshot,
    })
    monkeypatch.setattr(routes.channel, "program_options", lambda *args: [])
    headers = {"Authorization": "Bearer " + TOKEN}
    assert client.post(
        "/integration/v1/educational-contexts/prepare",
        headers=headers,
        json={"snapshot": snapshot, "checksum": "a" * 64},
    ).status_code == status
    assert client.post(
        "/integration/v1/educational-contexts/program-options",
        headers=headers,
        json={"assignment_ref": "synthetic"},
    ).status_code == status


def test_additional_subject_resolve_uses_configured_organization(client, monkeypatch):
    monkeypatch.setattr(
        routes.settings, "tg_student_additional_subject_projects", {ADDITIONAL_SUBJECT: "SYNTH-2"}
    )

    class Connection:
        def commit(self):
            pass

    @contextmanager
    def connection():
        yield Connection()

    def resolve(_connection, *, external_subject_ref, organization_id):
        assert external_subject_ref == ADDITIONAL_SUBJECT
        assert organization_id == 17
        return {"external_subject_ref": external_subject_ref, "status": "provisioned"}

    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes.subjects, "resolve", resolve)
    headers = {"Authorization": "Bearer " + TOKEN}
    assert client.post(
        "/integration/v1/subjects/resolve", headers=headers, json=request(ADDITIONAL_SUBJECT)
    ).status_code == 200
    assert client.post(
        "/integration/v1/subjects/resolve", headers=headers,
        json={**request(ADDITIONAL_SUBJECT), "organization_ref": "organization:18"},
    ).status_code == 409


def test_isolated_assignment_config():
    import json

    configured = {
        "assignment_ref": "edu:4k-tg-bot:p9:a2",
        "subject_ref": ADDITIONAL_SUBJECT,
        "organization_id": 18,
    }
    assert _parse_telegram_isolated_assignment(json.dumps(configured)) == (
        TelegramIsolatedAssignment(**configured)
    )
    for invalid in (
        {**configured, "organization_id": True},
        {**configured, "organization_id": 0},
        {**configured, "subject_ref": "wrong"},
        {**configured, "unexpected": True},
    ):
        with pytest.raises(ValueError, match="INVALID_TG_STUDENT_ISOLATED_ASSIGNMENT"):
            _parse_telegram_isolated_assignment(json.dumps(invalid))


def test_isolated_assignment_routes_only_the_exact_snapshot(client, monkeypatch):
    ref = "edu:4k-tg-bot:p9:a2"
    monkeypatch.setattr(
        routes.settings, "tg_student_additional_subject_projects", {ADDITIONAL_SUBJECT: "SYNTH-2"}
    )
    monkeypatch.setattr(
        routes.settings, "tg_student_isolated_assignment",
        TelegramIsolatedAssignment(ref, ADDITIONAL_SUBJECT, 18),
    )
    calls = []
    rows = {}

    class Connection:
        def commit(self):
            pass

    @contextmanager
    def connection():
        yield Connection()

    def prepare(_connection, *, snapshot, snapshot_checksum, organization_id, runtime_subject_ref):
        calls.append(("prepare", snapshot_checksum, organization_id))
        rows[snapshot["assignment_ref"]] = {
            "external_subject_ref": runtime_subject_ref or snapshot["participant"]["external_subject_ref"],
            "organization_id": organization_id,
            "snapshot_json": snapshot,
        }
        return {"assignment_ref": snapshot["assignment_ref"]}

    monkeypatch.setattr(routes, "get_connection", connection)
    monkeypatch.setattr(routes.subjects, "load", lambda _, subject, org: calls.append(("load", subject, org)))
    monkeypatch.setattr(
        routes.subjects, "resolve",
        lambda _, *, external_subject_ref, organization_id: calls.append(
            ("resolve", external_subject_ref, organization_id)
        ),
    )
    monkeypatch.setattr(routes.channel, "prepare", prepare)
    monkeypatch.setattr(routes.channel, "refresh", lambda *args: {"status": "awaiting_admission"})
    monkeypatch.setattr(routes.channel, "context", lambda _, ref: rows[ref])
    monkeypatch.setattr(routes.channel, "program_options", lambda *args: [])
    headers = {"Authorization": "Bearer " + TOKEN}

    def post_prepare(key, project, assignment):
        return client.post(
            "/integration/v1/educational-contexts/prepare", headers=headers,
            json={"snapshot": {"assignment_ref": assignment, "project": {"code": project},
                  "participant": {"external_subject_ref": key}}, "checksum": "a" * 64},
        )

    def read_options(assignment):
        return client.post("/integration/v1/educational-contexts/program-options",
                           headers=headers, json={"assignment_ref": assignment})

    assert post_prepare(ADDITIONAL_SUBJECT, "SYNTH-2", "other").status_code == 404
    assert post_prepare(ADDITIONAL_SUBJECT, "SYNTH-1", ref).status_code == 404
    assert post_prepare(SUBJECT, "SYNTH-1", ref).status_code == 404
    assert not calls
    assert post_prepare(ADDITIONAL_SUBJECT, "SYNTH-2", ref).status_code == 200
    assert calls[0] == ("load", ADDITIONAL_SUBJECT, 17)
    assert calls[1] == ("resolve", rows[ref]["external_subject_ref"], 18)
    assert rows[ref]["external_subject_ref"] != ADDITIONAL_SUBJECT
    assert rows[ref]["snapshot_json"]["participant"]["external_subject_ref"] == ADDITIONAL_SUBJECT
    assert calls[2] == ("prepare", "a" * 64, 18)
    assert read_options(ref).status_code == 200
    rows[ref]["organization_id"] = 17
    assert read_options(ref).status_code == 404
    rows[ref]["organization_id"] = 18
    assert post_prepare(SUBJECT, "SYNTH-1", "legacy").status_code == 200
    assert calls[-1] == ("prepare", "a" * 64, 17)
    assert read_options("legacy").status_code == 200
