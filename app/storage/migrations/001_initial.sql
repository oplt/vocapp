CREATE TABLE IF NOT EXISTS learning_progress (
    word_id TEXT PRIMARY KEY,
    repetitions INTEGER NOT NULL DEFAULT 0,
    interval_days INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS lesson_progress (
    course_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    completed_exercises INTEGER NOT NULL DEFAULT 0,
    total_exercises INTEGER NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (course_id, pack_id)
);

CREATE TABLE IF NOT EXISTS lesson_answers (
    course_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    exercise_id TEXT NOT NULL,
    word_id TEXT NOT NULL,
    answer TEXT NOT NULL,
    is_correct INTEGER NOT NULL,
    answered_at TEXT NOT NULL,
    PRIMARY KEY (course_id, pack_id, exercise_id)
);

CREATE INDEX IF NOT EXISTS ix_lesson_answers_word
    ON lesson_answers (course_id, word_id);

CREATE TABLE IF NOT EXISTS review_events (
    event_id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL,
    word_id TEXT NOT NULL,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 0 AND 5),
    occurred_at TEXT NOT NULL,
    device_id TEXT NOT NULL,
    received_at TEXT NOT NULL,
    payload TEXT,
    uploaded INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS word_review_state (
    course_id TEXT NOT NULL,
    word_id TEXT NOT NULL,
    due_at TEXT NOT NULL,
    interval_days INTEGER NOT NULL DEFAULT 0,
    repetitions INTEGER NOT NULL DEFAULT 0,
    ease REAL NOT NULL DEFAULT 2.5,
    scheduler_version INTEGER NOT NULL DEFAULT 1,
    last_reviewed_at TEXT,
    PRIMARY KEY (course_id, word_id)
);

CREATE INDEX IF NOT EXISTS ix_word_review_state_due
    ON word_review_state (course_id, due_at);