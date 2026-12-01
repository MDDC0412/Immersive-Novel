-- M3 ②：索引层。检索单元（块）、向量、两套 BM25 倒排、章节摘要、人物别名、任务队列、阅读进度。
-- 所有挂到书/章/块上的外键一律 ON DELETE CASCADE：删书只需删 books 一行，
-- 其余由数据库清干净（AGENTS.md §4.3）。
-- 注意：迁移执行器按分号切语句、跳过以 -- 开头的整行，所以这里不写触发器与存储过程。

-- ---------------------------------------------------------------------------
-- 书目层：全局模式（不绑定某本书）需要「一本书 = 一个向量」
-- ---------------------------------------------------------------------------
ALTER TABLE books ADD COLUMN book_summary TEXT NOT NULL DEFAULT '';
ALTER TABLE books ADD COLUMN book_summary_vec BLOB;
ALTER TABLE books ADD COLUMN book_summary_dim INTEGER NOT NULL DEFAULT 0;
ALTER TABLE books ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE books ADD COLUMN chunk_strategy TEXT NOT NULL DEFAULT 'recursive';

-- ---------------------------------------------------------------------------
-- 块：检索与引用的基本单元。seg_start/seg_end 是章内段落序号区间，
-- 前端点引用角标就靠它跳到那一段并高亮。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    seg_start INTEGER NOT NULL DEFAULT 0,
    seg_end INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    is_confirmed INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_chunks_book ON chunks(book_id, idx);
CREATE UNIQUE INDEX IF NOT EXISTS ux_chunks_chapter_idx ON chunks(chapter_id, idx);

-- ---------------------------------------------------------------------------
-- 块向量：float32 BLOB + 预先算好的模长，检索时用 np.dot 批量算余弦
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chunk_vectors (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL,
    norm REAL NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    quant TEXT NOT NULL DEFAULT 'f32'
);

-- ---------------------------------------------------------------------------
-- BM25 倒排：词级与字符 bigram 两套共用这三张表，靠 kind 区分。
-- 全库共享一张倒排，所以跨书关键词检索是一次查询，不需要按书重建。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bm25_terms (
    token TEXT NOT NULL,
    kind TEXT NOT NULL,
    chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    tf INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (token, kind, chunk_id)
);
CREATE TABLE IF NOT EXISTS bm25_stats (
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
    length INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (book_id, kind, chunk_id)
);
CREATE TABLE IF NOT EXISTS bm25_dict (
    token TEXT NOT NULL,
    kind TEXT NOT NULL,
    df INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (token, kind)
);

-- ---------------------------------------------------------------------------
-- 章节摘要层：检索的第二层（先定位章，再在章内检块）。
-- entities_json / scenes_json 与 summary 由**同一次** LLM 调用产出。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chapter_summaries (
    chapter_id INTEGER PRIMARY KEY REFERENCES chapters(id) ON DELETE CASCADE,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    summary TEXT NOT NULL DEFAULT '',
    entities_json TEXT NOT NULL DEFAULT '{}',
    scenes_json TEXT NOT NULL DEFAULT '[]',
    model TEXT NOT NULL DEFAULT '',
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ---------------------------------------------------------------------------
-- 人物与别名：别名在**查询期**归并，索引期保留原文分词，不重建索引
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    canonical_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    first_chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    source TEXT NOT NULL DEFAULT 'llm',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_entities_book_name ON entities(book_id, canonical_name);
CREATE TABLE IF NOT EXISTS entity_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    alias TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_alias_book_name ON entity_aliases(book_id, alias);

-- ---------------------------------------------------------------------------
-- 任务队列：领取靠带条件的 UPDATE，幂等靠 kind + ref_id
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS task_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    book_id INTEGER REFERENCES books(id) ON DELETE CASCADE,
    ref_id INTEGER,
    priority INTEGER NOT NULL DEFAULT 2,
    status TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    payload_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    retryable INTEGER NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at DATETIME,
    finished_at DATETIME
);
CREATE INDEX IF NOT EXISTS ix_jobs_pick ON task_jobs(status, priority, created_at);
CREATE INDEX IF NOT EXISTS ix_jobs_kind_ref ON task_jobs(kind, ref_id);
CREATE INDEX IF NOT EXISTS ix_jobs_book ON task_jobs(book_id, status);

-- ---------------------------------------------------------------------------
-- 阅读进度：陪读模式的剧透边界靠它（chapter_no <= 当前进度）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reading_progress (
    book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
    chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    chapter_idx INTEGER NOT NULL DEFAULT 0,
    seg_id INTEGER,
    utterance_idx INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'text',
    audio_ms INTEGER NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
