"""DDL и узкое чтение сохранённых прежних черновиков; старых writers нет."""
from Api.assessment.legacy_situation_history import _as_row

def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS assessment_answer_drafts (
        assessment_situation_db_id BIGINT NOT NULL REFERENCES m5_assessment_situations(id) ON DELETE CASCADE,
        owner_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        slot_id TEXT NOT NULL,
        version BIGINT NOT NULL DEFAULT 0 CHECK(version >= 0),
        revision TEXT NOT NULL DEFAULT '',
        content_text TEXT NOT NULL DEFAULT '' CHECK(char_length(content_text) <= 10000),
        consumed BOOLEAN NOT NULL DEFAULT FALSE,
        expires_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY(assessment_situation_db_id,owner_user_id,slot_id)
    )""")
    connection.execute("CREATE INDEX IF NOT EXISTS ix_answer_drafts_expiry ON assessment_answer_drafts(expires_at)")


def read(connection, *, assessment_situation_id, owner_user_id, **_ignored):
    situation=_as_row(connection,assessment_situation_id)
    cycle=connection.execute('SELECT cycle_id,owner_user_id FROM m5_cycles WHERE id=%s',
                             (situation['cycle_db_id'],)).fetchone()
    if int(cycle['owner_user_id'])!=int(owner_user_id):raise ValueError('DRAFT_OWNER_MISMATCH')
    rows=[dict(x) for x in connection.execute("""SELECT slot_id,version,revision,content_text,consumed,expires_at
        FROM assessment_answer_drafts WHERE assessment_situation_db_id=%s AND owner_user_id=%s
        ORDER BY expires_at DESC,version DESC,slot_id""",(situation['id'],owner_user_id)).fetchall()]
    latest=rows[0] if rows else {}
    return {'historical':True,'owner_id':str(owner_user_id),'cycle_id':str(cycle['cycle_id']),
            'assessment_situation_id':assessment_situation_id,'slot_id':latest.get('slot_id'),
            'version':latest.get('version',0),'revision':latest.get('revision',''),
            'text':latest.get('content_text',''),'drafts':rows}
