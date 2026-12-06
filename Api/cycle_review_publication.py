"""Publish and retrieve immutable, versioned review files from saved evidence."""

from __future__ import annotations

import json
import logging

from psycopg.types.json import Jsonb

from Api import cycle_review_html, cycle_review_snapshot, cycle_review_store as store


logger = logging.getLogger(__name__)


def _save(connection, run, state, snapshot_bytes, *, snapshot_key=None):
    if snapshot_key is None:
        snapshot_key = store.put_bytes(connection, run["run_no"], snapshot_bytes)
    prior = connection.execute("""SELECT version,html_sha256,state_key,snapshot_sha256
        FROM internal_cycle_review_files WHERE run_no=%s ORDER BY version DESC LIMIT 1""",
        (run["run_no"],)).fetchone()
    if prior and prior["state_key"] == state["key"] and prior["snapshot_sha256"] == snapshot_key:
        return prior
    version = prior["version"] + 1 if prior else 1
    # Rendering the stored representation makes recovery independent of row factories, UUID and datetime types.
    html = cycle_review_html.render(json.loads(snapshot_bytes), version=version)
    return connection.execute("""INSERT INTO internal_cycle_review_files
        (run_no,version,template_version,state_key,snapshot_sha256,html,html_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING version,html_sha256""",
        (run["run_no"], version, cycle_review_html.VERSION, state["key"], snapshot_key, store.pack(html),
         store.digest(html))).fetchone()


def _lock_run(connection, run_no, *, skip_locked=False):
    # Foreign-key checks for writes to the attempt store may proceed during rendering.
    suffix = " SKIP LOCKED" if skip_locked else ""
    return connection.execute("""SELECT * FROM internal_cycle_review_runs WHERE run_no=%s
        FOR NO KEY UPDATE""" + suffix, (run_no,)).fetchone()


def _has_file(connection, run_no, state_key):
    return connection.execute("""SELECT 1 FROM internal_cycle_review_files
        WHERE run_no=%s AND state_key=%s LIMIT 1""", (run_no, state_key)).fetchone()


def queue_terminal(connection, marked_run, *, state=None, interrupted=False):
    """Freeze a marked terminal state in the transaction which records it."""
    if not marked_run:
        return
    run_no = marked_run["run_no"]
    run = connection.execute(
        "SELECT * FROM internal_cycle_review_runs WHERE run_no=%s", (run_no,),
    ).fetchone()
    if not run:
        return
    if state is not None or interrupted:
        cycle, pipeline = cycle_review_snapshot.cycle_details(connection, run)
        state = {**(cycle_review_snapshot.interruption(cycle) if interrupted else state), "pipeline": pipeline}
    else:
        cycle, state = cycle_review_snapshot.current_state(connection, run)
    if not state or _has_file(connection, run_no, state["key"]):
        return
    pending = connection.execute("""INSERT INTO internal_cycle_review_pending(run_no,state_key,state,event_through)
        VALUES(%s,%s,%s,(SELECT COALESCE(max(id),0) FROM internal_cycle_review_events WHERE run_no=%s))
        ON CONFLICT(run_no,state_key) DO NOTHING RETURNING id,event_through""",
        (run_no, state["key"], Jsonb(state, dumps=store.encoded), run_no)).fetchone()
    if not pending:
        return
    try:
        # Keep the terminal fact durable even if an optional report source cannot be read.
        with connection.transaction():
            snapshot = cycle_review_snapshot.collect(connection, run, cycle, state, event_through=pending["event_through"])
            snapshot_key = store.put_bytes(connection, run_no, store.encoded(snapshot))
            connection.execute("""UPDATE internal_cycle_review_pending SET snapshot_sha256=%s WHERE id=%s""",
                               (snapshot_key, pending["id"]))
    except Exception as exc:
        logger.warning("Cycle review snapshot deferred run=%s error=%s", run_no, type(exc).__name__)


def _publish_run(connection, run):
    run_no = run["run_no"]
    jobs = connection.execute("""SELECT p.*,c.body FROM internal_cycle_review_pending p
        LEFT JOIN internal_cycle_review_content c ON c.run_no=p.run_no AND c.sha256=p.snapshot_sha256
        WHERE p.run_no=%s ORDER BY p.id""", (run_no,)).fetchall()
    published = 0
    for job in jobs:
        state = job["state"]
        if state is None and len(jobs) == 1:
            # One-time recovery for an old writer with a terminal state but no outbox.
            cycle, state = cycle_review_snapshot.current_state(connection, run)
        if state and not _has_file(connection, run_no, state["key"]):
            if job["snapshot_sha256"]:
                snapshot_bytes = store.unpack(job["body"])
                if store.digest(snapshot_bytes) != job["snapshot_sha256"]:
                    raise ValueError("INTERNAL_RUN_SNAPSHOT_CHECKSUM_MISMATCH")
            else:
                if job["state"] is not None:
                    cycle, _ = cycle_review_snapshot.cycle_details(connection, run)
                    state = {**state, "late_source_read": True}
                snapshot_bytes = store.encoded(cycle_review_snapshot.collect(
                    connection, run, cycle, state, event_through=job["event_through"],
                ))
            _save(connection, run, state, snapshot_bytes, snapshot_key=job["snapshot_sha256"])
            published += 1
        connection.execute("DELETE FROM internal_cycle_review_pending WHERE id=%s", (job["id"],))
    return published


def publish_pending(connection_factory):
    with connection_factory() as connection:
        if not store.available(connection):
            return 0
        runs = connection.execute("""SELECT run_no FROM internal_cycle_review_pending
            GROUP BY run_no ORDER BY min(id) LIMIT 64""").fetchall()
    published = 0
    for row in runs:
        try:
            with connection_factory() as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                run = _lock_run(connection, row["run_no"], skip_locked=True)
                if run:
                    count = _publish_run(connection, run)
                    connection.commit()
                    published += count
        except Exception as exc:
            logger.warning("Cycle review publication deferred run=%s error=%s", row["run_no"], type(exc).__name__)
    return published


def checkpoint(connection, actor, run_no, *, step, reason):
    store.authorized_run(connection, actor, run_no)
    run = _lock_run(connection, run_no)
    _publish_run(connection, run)
    cycle, state = cycle_review_snapshot.current_state(connection, run, manual={"step": step, "reason": reason})
    return _save(connection, run, state, store.encoded(cycle_review_snapshot.collect(connection, run, cycle, state)))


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
    template = cycle_review_html
    if file["template_version"] == "1":
        from Api import cycle_review_html_v1

        template = cycle_review_html_v1
    elif file["template_version"] == "2":
        from Api import cycle_review_html_v2

        template = cycle_review_html_v2
    if file["template_version"] != template.VERSION:
        raise ValueError("INTERNAL_RUN_TEMPLATE_UNAVAILABLE")
    snapshot = store.unpack(file["body"])
    if store.digest(snapshot) != file["snapshot_sha256"]:
        raise ValueError("INTERNAL_RUN_SNAPSHOT_CHECKSUM_MISMATCH")
    html = template.render(json.loads(snapshot), version=version)
    if store.digest(html) != file["html_sha256"]:
        raise ValueError("INTERNAL_RUN_REBUILD_CHECKSUM_MISMATCH")
    if bytes(file["html"]) != store.pack(html):
        connection.execute("UPDATE internal_cycle_review_files SET html=%s WHERE run_no=%s AND version=%s",
                           (store.pack(html), run_no, version))
    return {key: file[key] for key in ("version", "template_version", "html_sha256", "created_at")} | {"html": html}
