"""Историческая схема черновиков до физического удаления в LEGACY-04."""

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
