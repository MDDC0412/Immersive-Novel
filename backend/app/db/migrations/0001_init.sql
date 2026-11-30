-- 0001 初始表：books / chapters / segments
-- 约定：时间存 UTC；文本路径相对 data/

CREATE TABLE IF NOT EXISTS books (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         VARCHAR(200) NOT NULL,
    author        VARCHAR(120) NOT NULL DEFAULT '',
    source_format VARCHAR(16)  NOT NULL,
    file_path     VARCHAR(300) NOT NULL,
    file_sha256   VARCHAR(64)  NOT NULL UNIQUE,
    total_chars   INTEGER      NOT NULL DEFAULT 0,
    chapter_count INTEGER      NOT NULL DEFAULT 0,
    status        VARCHAR(16)  NOT NULL DEFAULT 'ready',
    warnings_json TEXT         NOT NULL DEFAULT '[]',
    created_at    DATETIME     NOT NULL
);

CREATE TABLE IF NOT EXISTS chapters (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id      INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    idx          INTEGER NOT NULL,
    title        VARCHAR(200) NOT NULL DEFAULT '',
    char_start   INTEGER NOT NULL DEFAULT 0,
    char_end     INTEGER NOT NULL DEFAULT 0,
    char_count   INTEGER NOT NULL DEFAULT 0,
    split_source VARCHAR(16) NOT NULL DEFAULT 'regex'
);

CREATE INDEX IF NOT EXISTS ix_chapters_book ON chapters(book_id);

CREATE TABLE IF NOT EXISTS segments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id     INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    chapter_id  INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    text        TEXT    NOT NULL,
    char_offset INTEGER NOT NULL DEFAULT 0,
    kind        VARCHAR(16) NOT NULL DEFAULT 'para'
);

CREATE INDEX IF NOT EXISTS ix_segments_book ON segments(book_id);
CREATE INDEX IF NOT EXISTS ix_segments_chapter ON segments(chapter_id);
