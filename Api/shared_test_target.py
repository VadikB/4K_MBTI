"""Проверка контура общего TEST до публикации и при исполнении тестовой программы."""
import os
from pathlib import Path
import re
import stat
import sys


_TEST_CHECKOUT = Path("/home/vadim_bogachev/projects/Agent4K-Test")
_TEST_ORIGIN = "https://test.4k-assistant.ru"
_TEST_DATABASE = "agent4k_test"
_LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "::1"})
_LOOPBACK_HOSTS = _LOOPBACK_ADDRESSES | {"localhost"}


def _test_socket(host):
    """Private host-side directory of the restored LEGACY-04 TEST cluster."""
    if sys.platform != "linux" or not isinstance(host, str) or not re.fullmatch(
        r"/home/vadim_bogachev/\.legacy04-c132\.release\.[a-zA-Z0-9]{8}/socket", host
    ):
        return False
    try:
        directory = Path(host)
        parent, child = directory.parent.stat(), directory.stat()
        return (directory.resolve(strict=True) == directory
                and parent.st_uid == child.st_uid == os.geteuid()
                and stat.S_IMODE(parent.st_mode) == 0o700 and stat.S_IMODE(child.st_mode) in (0o700, 0o770)
                and stat.S_ISSOCK((directory / ".s.PGSQL.5432").lstat().st_mode))
    except OSError:
        return False


def _require_nonsynthetic_runtime() -> None:
    if any(os.getenv(flag) == "1" for flag in ("AGENT4K_ISOLATED_STAND", "AGENT4K_BROWSER_TEST_GATEWAY", "AGENT4K_SYNTHETIC_ONLY")):
        raise ValueError("STUDENT_TEST_RELEASE_SYNTHETIC_MODE")


def _require_configured_target(checkout: Path, origin: str | None, database: str, host: str) -> None:
    if checkout != _TEST_CHECKOUT:
        raise ValueError("STUDENT_TEST_RELEASE_CHECKOUT_REQUIRED")
    if origin != _TEST_ORIGIN:
        raise ValueError("STUDENT_TEST_RELEASE_ORIGIN_REQUIRED")
    if database != _TEST_DATABASE or (host not in _LOOPBACK_HOSTS and not _test_socket(host)):
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")


def _require_libpq_target() -> None:
    # libpq can use hostaddr even when the application pool supplies host.
    hostaddr = os.getenv("PGHOSTADDR")
    if (hostaddr and hostaddr not in _LOOPBACK_ADDRESSES) or os.getenv("PGSERVICE"):
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")


def _require_test_environment() -> str:
    if sys.platform != "linux" or Path(__file__).resolve().parents[1] != _TEST_CHECKOUT:
        raise ValueError("STUDENT_TEST_RELEASE_CHECKOUT_REQUIRED")
    _require_nonsynthetic_runtime()

    import pwd

    from Api.config import BASE_DIR, DEPLOYMENT_PUBLIC_ORIGIN, settings

    # Api.config loads the deployment dotenv, so check the mode again afterwards.
    _require_nonsynthetic_runtime()
    _require_configured_target(BASE_DIR, DEPLOYMENT_PUBLIC_ORIGIN, settings.db_name, settings.db_host)
    _require_libpq_target()
    return pwd.getpwuid(os.geteuid()).pw_name


def _require_test_connection(connection) -> None:
    if connection.info.dbname != _TEST_DATABASE:
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")
    if not connection.info.hostaddr and _test_socket(connection.info.host):
        from Api.config import settings

        if settings.db_host != connection.info.host or connection.info.port != 5432:
            raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")
        # Host-side private socket is bind-mounted as /c132-socket in PostgreSQL.
        actual = connection.execute("""SELECT 1 FROM pg_database
            WHERE datname=current_database() AND datname=%s
              AND pg_get_userbyid(datdba)=current_user
              AND inet_server_addr() IS NULL AND inet_client_addr() IS NULL
              AND current_setting('listen_addresses')=''
              AND '/c132-socket' = ANY(string_to_array(current_setting('unix_socket_directories'), ','))
              AND current_setting('server_version_num')::integer / 10000=16""", (_TEST_DATABASE,)).fetchone()
        if not actual:
            raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")
        return
    if connection.info.hostaddr not in _LOOPBACK_ADDRESSES:
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")
    actual = connection.execute("SELECT current_database() AS database_name").fetchone()
    if not actual or actual["database_name"] != _TEST_DATABASE:
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")
