"""Publish and retrieve immutable, versioned review files from saved evidence."""

from __future__ import annotations

import json
import logging

from Api import cycle_review_html, cycle_review_snapshot, cycle_review_store as store


logger = logging.getLogger(__name__)


def _save(connection, run, cycle, state):
    snapshot = cycle_review_snapshot.collect(connection, run, cycle, state)
    snapshot_bytes = store.encoded(snapshot)
    snapshot_key = store.digest(snapshot_bytes)
    prior = connection.execute("""SELECT version,html_sha256,status.state_key,status.snapshot_sha256
        FROM internal_cycle_review_files status WHERE run_no=%s ORDER BY version DESC LIMIT 1""",
        (run["run_no"],)).fetchone()
    if prior and prior["state_key"] == state["key"] and prior["snapshot_sha256"] == snapshot_key:
        return prior
    version = prior["version"] + 1 if prior else 1
    # Rendering the stored representation makes recovery independent of row factories, UUID and datetime types.
    html = cycle_review_html.render(json.loads(snapshot_bytes), version=version)
    store.put(connection, run["run_no"], snapshot)
    return connection.execute("""INSERT INTO internal_cycle_review_files
        (run_no,version,template_version,state_key,snapshot_sha256,html,html_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING version,html_sha256""",
        (run["run_no"], version, cycle_review_html.VERSION, state["key"], snapshot_key, store.pack(html),
         store.digest(html))).fetchone()


def _lock_run(connection, run_no):
    # Foreign-key checks for writes to the attempt store may proceed during rendering.
    return connection.execute("""SELECT * FROM internal_cycle_review_runs WHERE run_no=%s
        FOR NO KEY UPDATE""", (run_no,)).fetchone()


def publish_pending(connection_factory):
    with connection_factory() as connection:
        if not store.available(connection):
            return 0
        runs = connection.execute("SELECT run_no FROM internal_cycle_review_runs ORDER BY created_at").fetchall()
    published = 0
    for row in runs:
        try:
            with connection_factory() as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                run = _lock_run(connection, row["run_no"])
                if not run:
                    continue
                cycle, state = cycle_review_snapshot.current_state(connection, run)
                if state and not connection.execute("""SELECT 1 FROM internal_cycle_review_files
                        WHERE run_no=%s AND state_key=%s LIMIT 1""", (run["run_no"], state["key"])).fetchone():
                    _save(connection, run, cycle, state)
                    published += 1
        except Exception as exc:
            logger.warning("Cycle review publication deferred run=%s error=%s", row["run_no"], type(exc).__name__)
    return published


def checkpoint(connection, actor, run_no, *, step, reason):
    store.authorized_run(connection, actor, run_no)
    run = _lock_run(connection, run_no)
    cycle, state = cycle_review_snapshot.current_state(connection, run, manual={"step": step, "reason": reason})
    return _save(connection, run, cycle, state)


def export(connection, actor, run_no, *, version=None):
    store.authorized_run(connection, actor, run_no)
    file = connection.execute("""SELECT version,template_version,html,html_sha256,created_at
        FROM internal_cycle_review_files WHERE run_no=%s AND (%s::integer IS NULL OR version=%s)
        ORDER BY version DESC LIMIT 1""", (run_no, version, version)).fetchone()
    if not file:
        raise ValueError("INTERNAL_RUN_FILE_NOT_READY")
    file["html"] = store.unpack(file["html"])
    if store.digest(file["html"]) != file["html_sha256"]:
        raise ValueError("INTERNAL_RUN_FILE_CHECKSUM_MISMATCH")
    return file


def history(connection, actor, run_no):
    run = store.authorized_run(connection, actor, run_no)
    versions = connection.execute("""SELECT version,template_version,state_key,html_sha256,created_at
        FROM internal_cycle_review_files WHERE run_no=%s ORDER BY version""", (run_no,)).fetchall()
    _, state = cycle_review_snapshot.current_state(connection, run)
    return {"run_no": run_no, "assignment_id": run["assignment_id"], "cycle_id": run["cycle_id"],
            "state": state, "versions": versions}


def rebuild(connection, actor, run_no, *, version):
    store.authorized_run(connection, actor, run_no)
    file = connection.execute("""SELECT f.version,f.template_version,f.html_sha256,f.html,f.created_at,
        f.snapshot_sha256,c.body FROM internal_cycle_review_files f JOIN internal_cycle_review_content c
          ON c.run_no=f.run_no AND c.sha256=f.snapshot_sha256
        WHERE f.run_no=%s AND f.version=%s FOR UPDATE OF f""", (run_no, version)).fetchone()
    if not file:
        raise ValueError("INTERNAL_RUN_FILE_NOT_READY")
    if file["template_version"] != cycle_review_html.VERSION:
        raise ValueError("INTERNAL_RUN_TEMPLATE_UNAVAILABLE")
    snapshot = store.unpack(file["body"])
    if store.digest(snapshot) != file["snapshot_sha256"]:
        raise ValueError("INTERNAL_RUN_SNAPSHOT_CHECKSUM_MISMATCH")
    html = cycle_review_html.render(json.loads(snapshot), version=version)
    if store.digest(html) != file["html_sha256"]:
        raise ValueError("INTERNAL_RUN_REBUILD_CHECKSUM_MISMATCH")
    if bytes(file["html"]) != store.pack(html):
        connection.execute("UPDATE internal_cycle_review_files SET html=%s WHERE run_no=%s AND version=%s",
                           (store.pack(html), run_no, version))
    return {key: file[key] for key in ("version", "template_version", "html_sha256", "created_at")} | {"html": html}
