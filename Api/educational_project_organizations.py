"""Registration of technical organizations for new Telegram projects."""

from hashlib import sha256

SOURCE_SYSTEM = "telegram_student_bot"
TEST_ORIGIN = "https://test.4k-assistant.ru"


def registration_enabled(settings) -> bool:
    return settings.tg_project_organization_registration_enabled and (
        settings.public_app_origin == TEST_ORIGIN
    )


def ensure_schema(connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS educational_project_organizations (
            source_system TEXT NOT NULL,
            project_ref TEXT NOT NULL,
            project_code TEXT NOT NULL,
            organization_id BIGINT UNIQUE REFERENCES organizations(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (source_system, project_ref),
            UNIQUE (source_system, project_code)
        )
    """)


def register(connection, *, project_ref: str, project_code: str) -> tuple[int, str]:
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"educational-project:{SOURCE_SYSTEM}:{project_ref}",),
    )
    existing = connection.execute(
        """SELECT p.project_code, o.id
           FROM educational_project_organizations p
           LEFT JOIN organizations o ON o.id=p.organization_id AND o.is_active
           WHERE p.source_system=%s AND p.project_ref=%s""",
        (SOURCE_SYSTEM, project_ref),
    ).fetchone()
    if existing:
        if existing["project_code"] != project_code or existing["id"] is None:
            raise ValueError("PROJECT_ORGANIZATION_CONFLICT")
        return int(existing["id"]), "existing"

    identity = f"{SOURCE_SYSTEM}:{project_ref}".encode()
    organization_code = "edu-tg-" + sha256(identity).hexdigest()[:24]
    retired = connection.execute(
        "SELECT 1 FROM organization_deletion_tombstones WHERE code_sha256=%s",
        (sha256(organization_code.encode()).hexdigest(),),
    ).fetchone()
    if retired:
        raise ValueError("PROJECT_ORGANIZATION_CONFLICT")
    organization = connection.execute(
        """INSERT INTO organizations (code, name) VALUES (%s, %s)
           ON CONFLICT (code) DO NOTHING RETURNING id""",
        (organization_code, project_code),
    ).fetchone()
    if not organization:
        raise ValueError("PROJECT_ORGANIZATION_CONFLICT")
    organization_id = int(organization["id"])
    binding = connection.execute(
        """INSERT INTO educational_project_organizations
             (source_system, project_ref, project_code, organization_id)
           VALUES (%s, %s, %s, %s)
           ON CONFLICT (source_system, project_code) DO NOTHING RETURNING organization_id""",
        (SOURCE_SYSTEM, project_ref, project_code, organization_id),
    ).fetchone()
    if not binding:
        raise ValueError("PROJECT_ORGANIZATION_CONFLICT")
    return organization_id, "created"
