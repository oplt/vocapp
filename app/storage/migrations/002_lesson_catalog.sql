CREATE TABLE IF NOT EXISTS lesson_catalog (
    course_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    title TEXT NOT NULL,
    course_title TEXT NOT NULL,
    proficiency_level TEXT NOT NULL,
    word_count INTEGER NOT NULL,
    content_version TEXT NOT NULL DEFAULT '',
    pack_path TEXT NOT NULL,
    pack_mtime_ns INTEGER NOT NULL,
    pack_size_bytes INTEGER NOT NULL,
    course_path TEXT NOT NULL,
    course_mtime_ns INTEGER NOT NULL,
    course_size_bytes INTEGER NOT NULL,
    PRIMARY KEY (course_id, pack_id)
);

CREATE INDEX IF NOT EXISTS ix_lesson_catalog_level
    ON lesson_catalog (proficiency_level, course_id, pack_id);

CREATE TABLE IF NOT EXISTS lesson_catalog_terms (
    course_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    term TEXT NOT NULL,
    PRIMARY KEY (course_id, pack_id, term),
    FOREIGN KEY (course_id, pack_id)
        REFERENCES lesson_catalog (course_id, pack_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_lesson_catalog_terms_prefix
    ON lesson_catalog_terms (term COLLATE NOCASE, course_id, pack_id);
