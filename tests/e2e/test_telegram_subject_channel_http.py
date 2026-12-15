from contextlib import contextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import telegram_channel_routes as routes
from Api.config import (
    _parse_additional_telegram_subject_projects,
    _parse_telegram_registered_project_codes,
)

pytestmark = pytest.mark.e2e
TOKEN = "synthetic-service-token-at-least-32-characters"
SUBJECT = str(uuid4())
ADDITIONAL_SUBJECT = str(uuid4())
PROJECT_A = "PRJ-100000000001"
PROJECT_B = "PRJ-200000000002"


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
    monkeypatch.setattr(routes.settings, "tg_student_registered_project_codes", frozenset())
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


@pytest.mark.parametrize("raw", ["{}", '["SYNTH-1"]', '[42]', '["PRJ-100000000001",null]'])
def test_registered_project_codes_reject_invalid_configuration(raw):
    with pytest.raises(ValueError, match="INVALID_TG_STUDENT_REGISTERED_PROJECT_CODES"):
        _parse_telegram_registered_project_codes(raw)


@pytest.fixture
def registered_connection(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(routes.settings, "app_base_url", routes.registry.TEST_ORIGIN)
    monkeypatch.setattr(routes.settings, "app_origin_mode", "public")
    monkeypatch.setattr(
        routes.settings, "tg_student_registered_project_codes",
        _parse_telegram_registered_project_codes(f'["{PROJECT_A}","{PROJECT_B}"]'),
    )
    projects = [
        {"organization_id": 41, "project_code": PROJECT_A, "project_ref": "project:11"},
        {"organization_id": 42, "project_code": PROJECT_B, "project_ref": "project:22"},
        {"organization_id": 43, "project_code": "PRJ-300000000003", "project_ref": "project:33"},
    ]

    class Connection:
        def execute(self, query, args):
            source, enabled_codes, organization_id, _, project_code, _ = args
            assert source == routes.registry.SOURCE_SYSTEM
            assert "o.is_active" in query
            found = next((
                project for project in projects
                if project["project_code"] in enabled_codes
                and organization_id in (None, project["organization_id"])
                and project_code in (None, project["project_code"])
            ), None)
            return SimpleNamespace(fetchone=lambda: found)

        def commit(self):
            pass

    @contextmanager
    def connection():
        yield Connection()
    monkeypatch.setattr(routes, "get_connection", connection)


def test_registered_subjects_allow_multiple_orgs_without_moving_legacy_subject(
    client, monkeypatch, registered_connection,
):
    calls = []

    def resolve(c, *, external_subject_ref, organization_id):
        calls.append(organization_id)
        return {"external_subject_ref": external_subject_ref, "status": "provisioned"}

    monkeypatch.setattr(routes.subjects, "resolve", resolve)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    for organization, code, ref, expected in (
        (41, PROJECT_A, "project:11", 200),
        (42, PROJECT_B, "project:22", 200),
        (43, PROJECT_A, "project:11", 404),
        (42, PROJECT_A, "project:11", 404),
        (41, PROJECT_A, "project:22", 404),
    ):
        response = client.post(
            "/integration/v1/subjects/resolve", headers=headers,
            json={**request(str(uuid4())), "organization_ref": f"organization:{organization}",
                  "project_code": code, "project_ref": ref},
        )
        assert response.status_code == expected
    response = client.post(
        "/integration/v1/subjects/resolve", headers=headers,
        json={**request(), "organization_ref": "organization:41"},
    )
    assert response.status_code == 409
    assert calls == [41, 42]


def test_registered_context_matches_exact_project_and_org(
    client, monkeypatch, registered_connection,
):
    subject = str(uuid4())
    snapshot = {
        "participant": {"external_subject_ref": subject},
        "project": {"code": PROJECT_A, "local_ref": "project:11"},
    }
    calls = []

    def prepare(c, *, organization_id, **kwargs):
        calls.append(organization_id)
        return {"assignment_ref": "synthetic"}

    monkeypatch.setattr(routes.channel, "prepare", prepare)
    monkeypatch.setattr(routes.channel, "refresh", lambda *args: {"status": "preparing"})
    monkeypatch.setattr(routes.channel, "program_options", lambda *args: [])
    headers = {"Authorization": f"Bearer {TOKEN}"}

    def post_snapshot(value):
        return client.post(
            "/integration/v1/educational-contexts/prepare", headers=headers,
            json={"snapshot": value, "checksum": "a" * 64},
        )

    assert post_snapshot(snapshot).status_code == 200
    assert post_snapshot({
        **snapshot, "project": {"code": PROJECT_B, "local_ref": "project:11"},
    }).status_code == 404
    assert calls == [41]
    for organization, status in ((41, 200), (42, 404)):
        monkeypatch.setattr(routes.channel, "context", lambda *args: {
            "organization_id": organization, "external_subject_ref": subject,
            "snapshot_json": snapshot,
        })
        assert client.post(
            "/integration/v1/educational-contexts/program-options", headers=headers,
            json={"assignment_ref": "synthetic"},
        ).status_code == status


def test_registered_scope_is_test_only(client, monkeypatch, registered_connection):
    monkeypatch.setattr(routes.settings, "app_base_url", "https://pilot.4k-assistant.ru")

    def forbidden():
        raise AssertionError("Database must not be opened")

    monkeypatch.setattr(routes, "get_connection", forbidden)
    response = client.post(
        "/integration/v1/subjects/resolve", headers={"Authorization": f"Bearer {TOKEN}"},
        json={**request(str(uuid4())), "organization_ref": "organization:41",
              "project_code": PROJECT_A, "project_ref": "project:11"},
    )
    assert response.status_code == 404
