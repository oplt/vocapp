CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

ALTER TABLE lesson_catalog
    ADD COLUMN topics_indexed INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS lesson_catalog_topics (
    course_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    PRIMARY KEY (course_id, pack_id, topic),
    FOREIGN KEY (course_id, pack_id)
        REFERENCES lesson_catalog (course_id, pack_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_lesson_catalog_topics_topic
    ON lesson_catalog_topics (topic COLLATE NOCASE, course_id, pack_id);
