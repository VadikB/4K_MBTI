from __future__ import annotations

import hashlib
from dataclasses import dataclass

from Api.config import settings


ORG_ADMIN_ROLE = "admin"
ORG_MEMBER_ROLE = "member"
LOCAL_SUPERADMIN_EMAIL = "admin@agent4k.local"
EXPLICIT_MEMBER_ADMISSION_SOURCES = frozenset({"admin_add", "csv_import", "superadmin_transfer"})


@dataclass(frozen=True)
class AdminScope:
    is_superadmin: bool = False
    organization_ids: tuple[int, ...] = ()
    actor_user_id: int | None = None

    @property
    def can_admin(self) -> bool:
        return self.is_superadmin or bool(self.organization_ids)


def normalize_email_for_access(value: str | None) -> str:
    return str(value or "").strip().lower()


def email_domain(value: str | None) -> str:
    email = normalize_email_for_access(value)
    if "@" not in email:
        return ""
    return email.rsplit("@", 1)[1].strip().lower()


def _split_csv(value: str | None) -> list[str]:
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def _parse_code_map(value: str | None) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for group in str(value or "").split(";"):
        raw_group = group.strip()
        if not raw_group or ":" not in raw_group:
            continue
        raw_code, raw_values = raw_group.split(":", 1)
        code = normalize_org_code(raw_code)
        values = _split_csv(raw_values)
        if code and values:
            result.setdefault(code, []).extend(values)
    return result


def _parse_name_map(value: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for group in str(value or "").split(";"):
        raw_group = group.strip()
        if not raw_group or ":" not in raw_group:
            continue
        raw_code, raw_name = raw_group.split(":", 1)
        code = normalize_org_code(raw_code)
        name = raw_name.strip()
        if code and name:
            result[code] = name
    return result


def normalize_org_code(value: str | None) -> str:
    code = str(value or "").strip().lower()
    normalized = []
    for symbol in code:
        if symbol.isalnum() or symbol in {"_", "-"}:
            normalized.append(symbol)
        elif symbol.isspace():
            normalized.append("-")
    return "".join(normalized).strip("-_")


def configured_superadmin_emails() -> set[str]:
    return {
        normalize_email_for_access(item)
        for item in _split_csv(str(settings.superadmin_emails_raw or "").replace(";", ","))
    }


def is_platform_protected_account(connection, *, email: str | None, user_id: int | None = None) -> bool:
    """Keep platform principals out of organization membership and invitations."""
    normalized_email = normalize_email_for_access(email)
    if normalized_email in configured_superadmin_emails() or normalized_email == LOCAL_SUPERADMIN_EMAIL:
        return True
    if not normalized_email and user_id is None:
        return False
    return connection.execute(
        """
        SELECT 1
        FROM users account
        JOIN user_platform_roles assignment ON assignment.user_id = account.id
        JOIN platform_role_permissions permission
          ON permission.platform_role_id = assignment.platform_role_id
        WHERE assignment.revoked_at IS NULL
          AND (account.id = %s OR LOWER(account.email) = NULLIF(%s,''))
        LIMIT 1
        """,
        (user_id, normalized_email),
    ).fetchone() is not None


def configured_access_suppressed(connection, *, email: str, access_kind: str,
                                 organization_code: str = "") -> bool:
    return connection.execute(
        """SELECT 1 FROM configured_access_suppressions
           WHERE LOWER(email)=%s AND access_kind=%s AND organization_code=%s LIMIT 1""",
        (normalize_email_for_access(email), access_kind, normalize_org_code(organization_code)),
    ).fetchone() is not None


def configured_org_admin_emails() -> dict[str, list[str]]:
    return {
        code: [normalize_email_for_access(email) for email in emails if normalize_email_for_access(email)]
        for code, emails in _parse_code_map(settings.org_admin_emails_raw).items()
    }


def configured_org_domains() -> dict[str, list[str]]:
    return {
        code: [domain.lower().lstrip("@") for domain in domains if domain.lower().lstrip("@")]
        for code, domains in _parse_code_map(settings.org_member_domains_raw).items()
    }


def configured_org_names() -> dict[str, str]:
    return _parse_name_map(settings.org_names_raw)


def ensure_configured_organizations(connection) -> None:
    org_names = configured_org_names()
    admin_map = configured_org_admin_emails()
    domain_map = configured_org_domains()
    org_codes = set(org_names)
    org_codes.update(admin_map)
    org_codes.update(domain_map)

    for org_code in sorted(org_codes):
        code_sha256 = hashlib.sha256(org_code.encode("utf-8")).hexdigest()
        deleted = connection.execute(
            "SELECT 1 FROM organization_deletion_tombstones WHERE code_sha256=%s",
            (code_sha256,),
        ).fetchall()
        if deleted:
            continue
        org_name = org_names.get(org_code) or org_code.replace("-", " ").replace("_", " ").title()
        connection.execute(
            """
            INSERT INTO organizations (code, name)
            VALUES (%s, %s)
            ON CONFLICT (code) DO NOTHING
            """,
            (org_code, org_name),
        )

    for org_code, domains in domain_map.items():
        org_row = connection.execute(
            "SELECT id FROM organizations WHERE code = %s AND is_active = TRUE LIMIT 1",
            (org_code,),
        ).fetchone()
        if org_row is None:
            continue
        org_id = int(org_row["id"])
        for domain in domains:
            connection.execute(
                """
                INSERT INTO organization_email_domains (organization_id, domain)
                VALUES (%s, %s)
                ON CONFLICT (organization_id, domain) DO NOTHING
                """,
                (org_id, domain),
            )


def record_organization_admin_grant(
    connection, *, organization_id: int, user_id: int, granted_by_user_id: int | None,
) -> None:
    connection.execute(
        """INSERT INTO organization_admin_grants (organization_id, user_id, granted_by_user_id)
           VALUES (%s, %s, %s)""",
        (organization_id, user_id, granted_by_user_id),
    )


def assign_user_organization_from_email(connection, *, user_id: int, email: str | None) -> None:
    normalized_email = normalize_email_for_access(email)
    if not normalized_email:
        return

    ensure_configured_organizations(connection)

    admin_map = configured_org_admin_emails()
    for org_code, emails in admin_map.items():
        if normalized_email not in emails:
            continue
        if is_platform_protected_account(connection, email=normalized_email, user_id=user_id):
            return
        # Account purge locks memberships before locking the organization.
        connection.execute("SELECT pg_advisory_xact_lock_shared(%s)", (8_044_001,))
        # Read suppression after taking the same lock as grant, revoke and deactivation.
        org_row = connection.execute(
            "SELECT id FROM organizations WHERE code = %s AND is_active = TRUE FOR NO KEY UPDATE",
            (org_code,),
        ).fetchone()
        if org_row is None:
            continue
        if configured_access_suppressed(
            connection, email=normalized_email, access_kind="organization_admin",
            organization_code=org_code,
        ):
            return
        suppressed = connection.execute(
            """
            SELECT 1 FROM configured_organization_membership_suppressions
            WHERE user_id = %s AND organization_id = %s
            LIMIT 1
            """,
            (user_id, int(org_row["id"])),
        ).fetchone()
        if suppressed:
            return
        organization_id = int(org_row["id"])
        created = connection.execute(
            """
            INSERT INTO organization_memberships (
                organization_id, user_id, role, is_participant, admission_source, admitted_at
            )
            VALUES (%s, %s, 'admin', FALSE, 'configured_admin', NOW())
            ON CONFLICT DO NOTHING
            """,
            (organization_id, user_id),
        )
        promoted = connection.execute(
            """
            UPDATE organization_memberships
            SET role = 'admin', updated_at = NOW()
            WHERE organization_id = %s AND user_id = %s AND role <> 'admin'
            """,
            (organization_id, user_id),
        )
        if created.rowcount == 1 or promoted.rowcount == 1:
            record_organization_admin_grant(
                connection, organization_id=organization_id, user_id=user_id, granted_by_user_id=None,
            )
        return


def email_has_organization_access(connection, *, email: str | None) -> bool:
    normalized_email = normalize_email_for_access(email)
    if not normalized_email:
        return False
    if normalized_email in configured_superadmin_emails() and not configured_access_suppressed(
        connection, email=normalized_email, access_kind="superadmin"
    ):
        return True

    ensure_configured_organizations(connection)

    for org_code, emails in configured_org_admin_emails().items():
        if normalized_email not in emails:
            continue
        if configured_access_suppressed(
            connection, email=normalized_email, access_kind="organization_admin", organization_code=org_code,
        ):
            continue
        configured_access = connection.execute(
            """
            SELECT 1
            FROM organizations organization
            LEFT JOIN users user_row ON LOWER(user_row.email) = %s
            LEFT JOIN configured_organization_membership_suppressions suppression
              ON suppression.user_id = user_row.id
             AND suppression.organization_id = organization.id
            WHERE organization.code = %s
              AND organization.is_active = TRUE
              AND suppression.user_id IS NULL
            LIMIT 1
            """,
            (normalized_email, org_code),
        ).fetchone()
        if configured_access:
            return True

    membership_rows = connection.execute(
        """
        SELECT DISTINCT om.organization_id, om.role, om.admission_source
        FROM organization_memberships om
        JOIN organizations o ON o.id = om.organization_id
        JOIN users u ON u.id = om.user_id
        LEFT JOIN user_identities ui ON ui.user_id = u.id
        WHERE o.is_active = TRUE
          AND (
            LOWER(u.email) = %s
            OR LOWER(ui.email) = %s
          )
        """,
        (normalized_email, normalized_email),
    ).fetchall()
    if any(row["role"] == ORG_ADMIN_ROLE for row in membership_rows):
        return True
    member_rows = [
        row for row in membership_rows
        if row["role"] == ORG_MEMBER_ROLE and row["admission_source"] in EXPLICIT_MEMBER_ADMISSION_SOURCES
    ]
    return len(member_rows) == 1


def has_superadmin_access(connection, user) -> bool:
    if user is None:
        return False
    email = normalize_email_for_access(getattr(user, "email", None))
    return email == LOCAL_SUPERADMIN_EMAIL or (
        email in configured_superadmin_emails()
        and not configured_access_suppressed(connection, email=email, access_kind="superadmin")
    )


def get_admin_scope(connection, user) -> AdminScope:
    if user is None:
        return AdminScope()
    if has_superadmin_access(connection, user):
        return AdminScope(is_superadmin=True)
    email = normalize_email_for_access(getattr(user, "email", None))

    if is_platform_protected_account(connection, email=email, user_id=int(user.id)):
        return AdminScope()

    assign_user_organization_from_email(connection, user_id=int(user.id), email=email)
    rows = connection.execute(
        """
        SELECT membership.organization_id
        FROM organization_memberships membership
        JOIN organizations organization ON organization.id = membership.organization_id
        WHERE membership.user_id = %s
          AND membership.role = %s
          AND organization.is_active = TRUE
        ORDER BY membership.organization_id ASC
        """,
        (int(user.id), ORG_ADMIN_ROLE),
    ).fetchall()
    return AdminScope(organization_ids=tuple(int(row["organization_id"]) for row in rows))


def admin_scope_sql(scope: AdminScope, *, user_alias: str = "u") -> tuple[str, tuple]:
    if scope.is_superadmin:
        return "", ()
    if not scope.organization_ids:
        return " AND FALSE", ()
    return (
        f"""
        AND EXISTS (
            SELECT 1
            FROM organization_memberships report_org_scope
            WHERE report_org_scope.user_id = {user_alias}.id
              AND report_org_scope.organization_id = ANY(%s)
        )
        """,
        (list(scope.organization_ids),),
    )
