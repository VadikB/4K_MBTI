"""Инвентаризация, предпросмотр и адресное снятие программ на общем TEST."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

from Api import assessment_program_retirement as retirement
from Api.shared_test_target import _require_test_connection, _require_test_environment


ROOT = Path(__file__).resolve().parents[1]


def _checkout(expected):
    head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{40}", expected) or head != expected or subprocess.run(
        ["git", "-C", str(ROOT), "diff", "--quiet", "HEAD", "--"], check=False,
    ).returncode:
        raise ValueError("PROGRAM_RETIREMENT_CHECKOUT_MISMATCH")
    return head


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--inventory", action="store_true", help="Прочитать редакции и агрегаты")
    modes.add_argument("--preview", type=Path, metavar="SCOPE_JSON", help="Проверить поимённые действия")
    modes.add_argument("--apply", type=Path, metavar="REVIEWED_PLAN_JSON", help="Применить подтверждённый предпросмотр")
    parser.add_argument("--expected-sha", required=True, help="Действующий подтверждённый SHA TEST")
    parser.add_argument("--publisher-user-id", required=True, type=int)
    args = parser.parse_args(argv)
    if args.publisher_user_id < 1:
        parser.error("--publisher-user-id must be positive")
    sha = _checkout(args.expected_sha)
    _require_test_environment()
    if args.apply:
        saved = json.loads(args.apply.read_text(encoding="utf-8"))
        if saved.get("sha") != sha or saved.get("mode") != "preview":
            raise ValueError("PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED")
    from Api.database import get_connection

    with get_connection() as connection:
        if not args.apply:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL lock_timeout='2s'")
        connection.execute("SET LOCAL statement_timeout='15s'")
        _require_test_connection(connection)
        if args.apply:
            result = retirement.apply(connection, reviewed=saved["result"], actor_user_id=args.publisher_user_id)
        else:
            retirement.require_operator(connection, args.publisher_user_id)
            if args.preview:
                scope = json.loads(args.preview.read_text(encoding="utf-8"))
                result = retirement.preview(connection, scope=scope)
            else:
                result = retirement.inventory(connection)
        connection.commit()
    mode = "apply" if args.apply else "preview" if args.preview else "inventory"
    print(json.dumps({"sha": sha, "mode": mode, "result": result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
