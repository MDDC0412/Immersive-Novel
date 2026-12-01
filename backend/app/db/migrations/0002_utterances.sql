-- 0002 朗读单元：utterance
-- 一句话 = 一个 utterance；它是播放进度的唯一真相源（docs/01 §8.1）

CREATE TABLE IF NOT EXISTS utterances (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id     INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    chapter_id  INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    seg_idx     INTEGER NOT NULL,          -- 所属段落在章内的序号
    idx         INTEGER NOT NULL,          -- 章内句子序号，进度就存它
    text        TEXT    NOT NULL,
    kind        VARCHAR(16) NOT NULL DEFAULT 'narration',  -- narration|dialogue
    char_start  INTEGER NOT NULL DEFAULT 0, -- 在本段文本内的起止，供前端切片高亮
    char_end    INTEGER NOT NULL DEFAULT 0,
    voice       VARCHAR(64) NOT NULL DEFAULT '',
    audio_path  VARCHAR(300),
    duration_ms INTEGER,
    status      VARCHAR(16) NOT NULL DEFAULT 'pending'      -- pending|ready|failed
);

CREATE INDEX IF NOT EXISTS ix_utterances_chapter ON utterances(chapter_id, idx);
CREATE INDEX IF NOT EXISTS ix_utterances_book ON utterances(book_id);
