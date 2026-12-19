"""Проверить комплект студенческого выпуска или явно опубликовать его на общем TEST."""

from __future__ import annotations

import argparse
import json
from Api.shared_test_target import (
    _require_configured_target, _require_libpq_target, _require_nonsynthetic_runtime,
    _require_test_connection, _require_test_environment,
)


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
