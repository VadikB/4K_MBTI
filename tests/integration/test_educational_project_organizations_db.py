from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

from fastapi import HTTPException
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from Api import educational_project_organizations as registry
from Api import telegram_channel_routes as routes

pytestmark = pytest.mark.integration


def test_projects_are_isolated_idempotent_and_never_adopt_existing_rows(
    test_database_url, monkeypatch,
):
    monkeypatch.setattr(routes.settings, "app_base_url", registry.TEST_ORIGIN)
    monkeypatch.setattr(routes.settings, "app_origin_mode", "public")
    monkeypatch.setattr(
        routes.settings, "tg_student_registered_project_codes",
        frozenset({"PRJ-AAAAAAAAAAAA"}),
    )
    schema = "educational_project_pytest_" + uuid4().hex

    @contextmanager
    def session():
        with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            yield connection

    with psycopg.connect(test_database_url) as setup:
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        with session() as connection:
            connection.execute("""
                CREATE TABLE organizations (
                    id BIGSERIAL PRIMARY KEY, code TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL, is_active BOOLEAN NOT NULL DEFAULT TRUE
                )
            """)
            connection.execute("CREATE TABLE organization_deletion_tombstones (code_sha256 TEXT PRIMARY KEY)")
            connection.execute("INSERT INTO organizations (code,name) VALUES ('legacy','Исходная')")
            registry.ensure_schema(connection)

        def create_a():
            with session() as connection:
                return registry.register(connection, project_ref="project:1", project_code="PRJ-AAAAAAAAAAAA")

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, replay = list(executor.map(lambda _: create_a(), range(2)))
        assert first[0] == replay[0]
        assert {first[1], replay[1]} == {"created", "existing"}
        with session() as connection:
            second = registry.register(connection, project_ref="project:2", project_code="PRJ-BBBBBBBBBBBB")
            assert second[0] != first[0]
            assert routes.registered_project(
                connection, organization_id=first[0], project_code="PRJ-AAAAAAAAAAAA",
            )["project_ref"] == "project:1"
            for organization in (second[0], 1):
                with pytest.raises(HTTPException) as error:
                    routes.registered_project(
                        connection, organization_id=organization, project_code="PRJ-AAAAAAAAAAAA",
                    )
                assert error.value.status_code == 404
            with pytest.raises(HTTPException) as error:
                routes.registered_project(connection, project_code="PRJ-BBBBBBBBBBBB")
            assert error.value.status_code == 404
            connection.execute("UPDATE organizations SET is_active=FALSE WHERE id=%s", (first[0],))
            with pytest.raises(HTTPException) as error:
                routes.registered_project(connection, organization_id=first[0])
            assert error.value.status_code == 404
        with pytest.raises(ValueError, match="PROJECT_ORGANIZATION_CONFLICT"), session() as connection:
            registry.register(connection, project_ref="project:3", project_code="PRJ-AAAAAAAAAAAA")
        with session() as connection:
            assert connection.execute("SELECT COUNT(*) AS n FROM organizations").fetchone()["n"] == 3
            assert connection.execute("SELECT name FROM organizations WHERE code='legacy'").fetchone()["name"] == "Исходная"
            connection.execute("DELETE FROM organizations WHERE id=%s", (first[0],))
        with pytest.raises(ValueError, match="PROJECT_ORGANIZATION_CONFLICT"):
            create_a()
    finally:
        with psycopg.connect(test_database_url) as cleanup:
            cleanup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
