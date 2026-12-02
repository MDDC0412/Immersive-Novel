-- M5：提示词模板。
-- 原来提示词是代码里的常量，改一句话要改代码、重启、还没法对比。
-- 这里把它们抽成表：内置项由代码种子化（is_builtin=1），用户改过的保存为新版本。
-- chapter_summaries 记录生成时用的是哪一版，出问题能追溯。

CREATE TABLE prompt_templates (
  key TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  content TEXT NOT NULL,
  is_builtin INTEGER NOT NULL DEFAULT 1,
  version INTEGER NOT NULL DEFAULT 1,
  updated_at DATETIME NOT NULL
);

ALTER TABLE chapter_summaries ADD COLUMN prompt_key TEXT NOT NULL DEFAULT '';
ALTER TABLE chapter_summaries ADD COLUMN prompt_version INTEGER NOT NULL DEFAULT 0;
