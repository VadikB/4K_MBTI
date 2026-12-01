"""Проверить комплект студенческого выпуска или явно опубликовать его на общем TEST."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


_TEST_CHECKOUT = Path("/home/vadim_bogachev/projects/Agent4K-Test")
_TEST_ORIGIN = "https://test.4k-assistant.ru"
_TEST_DATABASE = "agent4k_test"
_LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "::1"})
_LOOPBACK_HOSTS = _LOOPBACK_ADDRESSES | {"localhost"}


def _require_nonsynthetic_runtime() -> None:
    if any(os.getenv(flag) == "1" for flag in ("AGENT4K_ISOLATED_STAND", "AGENT4K_BROWSER_TEST_GATEWAY")):
        raise ValueError("STUDENT_TEST_RELEASE_SYNTHETIC_MODE")


def _require_configured_target(checkout: Path, origin: str | None, database: str, host: str) -> None:
    if checkout != _TEST_CHECKOUT:
        raise ValueError("STUDENT_TEST_RELEASE_CHECKOUT_REQUIRED")
    if origin != _TEST_ORIGIN:
        raise ValueError("STUDENT_TEST_RELEASE_ORIGIN_REQUIRED")
    if database != _TEST_DATABASE or host not in _LOOPBACK_HOSTS:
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
    if connection.info.dbname != _TEST_DATABASE or connection.info.hostaddr not in _LOOPBACK_ADDRESSES:
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")
    actual = connection.execute("SELECT current_database() AS database_name").fetchone()
    if not actual or actual["database_name"] != _TEST_DATABASE:
        raise ValueError("STUDENT_TEST_RELEASE_DATABASE_REQUIRED")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--publish", action="store_true", help="Явно опубликовать выпуск на общем TEST")
    parser.add_argument("--publisher-user-id", type=int, help="Идентификатор уполномоченного издателя")
    args = parser.parse_args(argv)
    if args.publish and (args.publisher_user_id is None or args.publisher_user_id <= 0):
        parser.error("--publish требует положительный --publisher-user-id")
    if not args.publish and args.publisher_user_id is not None:
        parser.error("--publisher-user-id применяется только с --publish")

    if args.publish:
        principal = _require_test_environment()

        from scripts.student_pilot_test_bundle import load_test_release, publish_test_release

        bundle = load_test_release()

        from Api.database import get_connection

        with get_connection() as connection:
            _require_test_connection(connection)
            result = publish_test_release(connection, bundle, publisher=args.publisher_user_id, principal=principal)
    else:
        from scripts.student_pilot_test_bundle import load_test_release, preview_test_release

        result = preview_test_release(load_test_release())
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
