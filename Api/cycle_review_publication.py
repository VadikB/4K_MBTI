"""Чтение сохранённых файлов исторического разбора оценки."""

from Api import cycle_review_snapshot, cycle_review_store as store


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
