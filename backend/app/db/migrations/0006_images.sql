-- M4：场景与插图。
-- scenes 是「场景 → 一张图」的正式表：M3 已经让 LLM 在 chapter_summaries.scenes_json
-- 里产出场景（para_range / beat / visual_prompt），这里把它落地成可编辑、可排队的行，
-- 并一次性回填已有数据——不重复做场景切分（M4 交接 §6.2）。
-- 外键一律 ON DELETE CASCADE：删书只删 books 一行，场景、图片记录、磁盘文件由
-- library.delete_book 收尾（AGENTS.md §4.3）。
-- 注意：迁移执行器按分号切语句、跳过以 -- 开头的整行，所以不写触发器和存储过程。

-- ---------------------------------------------------------------------------
-- 场景：一个章节内的段落区间 [seg_start, seg_end] 对应一幕。
-- 一个场景可以有多张候选图（image_assets），当前生效的那张由 image_path 指回。
-- image_status: pending | queued | generating | ready | failed
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS scenes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    seg_start INTEGER NOT NULL DEFAULT 0,
    seg_end INTEGER NOT NULL DEFAULT 0,
    beat TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    entity_ids_json TEXT NOT NULL DEFAULT '[]',
    style TEXT NOT NULL DEFAULT '',
    seed INTEGER,
    image_path TEXT NOT NULL DEFAULT '',
    image_status TEXT NOT NULL DEFAULT 'pending',
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(chapter_id, idx)
);
CREATE INDEX IF NOT EXISTS ix_scenes_book ON scenes(book_id, chapter_id, idx);

-- ---------------------------------------------------------------------------
-- 图片资产：同一场景的多张候选、重生成历史、seed 与提示词快照。
-- is_current=1 表示这一张就是阅读器正在铺的那张；重生成只切指针，不删旧图。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS image_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scene_id INTEGER NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    prompt_used TEXT NOT NULL DEFAULT '',
    provider_id INTEGER REFERENCES providers(id) ON DELETE SET NULL,
    model TEXT NOT NULL DEFAULT '',
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    seed INTEGER,
    is_current INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_image_assets_scene ON image_assets(scene_id, created_at);

-- ---------------------------------------------------------------------------
-- 回填：chapter_summaries.scenes_json 是 [{para_range:[a,b], beat, visual_prompt}]
-- 用 SQLite 内置 JSON1 展开，一次写进 scenes；idx 取数组下标。
-- ---------------------------------------------------------------------------
INSERT INTO scenes (book_id, chapter_id, idx, seg_start, seg_end, beat, prompt, image_status)
SELECT
    cs.book_id,
    cs.chapter_id,
    CAST(je.key AS INTEGER),
    COALESCE(json_extract(je.value, '$.para_range[0]'), 0),
    COALESCE(json_extract(je.value, '$.para_range[1]'), 0),
    COALESCE(json_extract(je.value, '$.beat'), ''),
    COALESCE(json_extract(je.value, '$.visual_prompt'), ''),
    'pending'
FROM chapter_summaries AS cs, json_each(cs.scenes_json) AS je
WHERE cs.scenes_json IS NOT NULL
  AND cs.scenes_json <> '[]'
  AND je.type = 'object';
