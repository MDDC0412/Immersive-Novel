-- M5：记账与预算。
-- 1) usage_events 是成本面板的真相源：每次真实调用一条，单价是**调用当时的快照**。
--    book_id 用 SET NULL 而不是 CASCADE：删书不能把账单历史一起删掉。
-- 2) budgets 支持日/周/月 × 全库/单本，各自一条；超限动作三选一。
-- 3) task_jobs 加 paused：超限时只暂停、不删任务，领取时跳过（可见、可恢复）。
-- 4) providers.cost_class：预算里的「免费/付费」判定依据；unknown 按付费处理。

CREATE TABLE usage_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER NULL REFERENCES books(id) ON DELETE SET NULL,
  kind TEXT NOT NULL,
  action TEXT NOT NULL,
  provider_id INTEGER NULL REFERENCES providers(id) ON DELETE SET NULL,
  model TEXT NOT NULL DEFAULT '',
  qty REAL NOT NULL DEFAULT 0,
  unit TEXT NOT NULL DEFAULT '',
  unit_price REAL NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  currency TEXT NOT NULL DEFAULT 'CNY',
  ref_type TEXT NOT NULL DEFAULT '',
  ref_id INTEGER NULL,
  note TEXT NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL
);

CREATE INDEX ix_usage_events_created ON usage_events(created_at);
CREATE INDEX ix_usage_events_book_created ON usage_events(book_id, created_at);
CREATE INDEX ix_usage_events_kind_created ON usage_events(kind, created_at);

CREATE TABLE budgets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL DEFAULT '',
  scope TEXT NOT NULL DEFAULT 'global',
  book_id INTEGER NULL REFERENCES books(id) ON DELETE CASCADE,
  period TEXT NOT NULL DEFAULT 'month',
  amount REAL NOT NULL DEFAULT 0,
  currency TEXT NOT NULL DEFAULT 'CNY',
  on_exceed TEXT NOT NULL DEFAULT 'free_only',
  paused_kinds_json TEXT NOT NULL DEFAULT '[]',
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL
);

CREATE INDEX ix_budgets_scope ON budgets(scope, book_id);

CREATE TABLE app_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT '',
  updated_at DATETIME NOT NULL
);

ALTER TABLE providers ADD COLUMN cost_class TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE task_jobs ADD COLUMN paused INTEGER NOT NULL DEFAULT 0;
ALTER TABLE task_jobs ADD COLUMN paused_reason TEXT NOT NULL DEFAULT '';
