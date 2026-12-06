from __future__ import annotations

from Api.org_access import LOCAL_SUPERADMIN_EMAIL, configured_superadmin_emails, normalize_email_for_access


def has_platform_permission(connection, user, permission_code: str, *, global_only: bool = False) -> bool:
    if user is None:
        return False
    email = normalize_email_for_access(getattr(user, "email", None))
    if email == LOCAL_SUPERADMIN_EMAIL or email in configured_superadmin_emails():
        return True
    row = connection.execute(
        """
        SELECT 1
        FROM user_platform_roles assignment
        JOIN platform_role_permissions role_permission
          ON role_permission.platform_role_id = assignment.platform_role_id
        JOIN platform_permissions permission
          ON permission.id = role_permission.permission_id
        WHERE assignment.user_id = %s
          AND assignment.revoked_at IS NULL
          AND permission.code = %s
          AND (NOT %s OR assignment.organization_id IS NULL)
        LIMIT 1
        """,
        (int(user.id), permission_code, global_only),
    ).fetchone()
    return row is not None


def require_platform_permission(connection, user, permission_code: str, *, global_only: bool = False) -> None:
    if not has_platform_permission(connection, user, permission_code, global_only=global_only):
        raise PermissionError(f"Platform permission required: {permission_code}")
