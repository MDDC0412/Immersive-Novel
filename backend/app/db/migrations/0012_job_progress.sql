-- M5.1：任务进度与召回强度。
-- 1) task_jobs 增加 progress/detail/stage：任务中心要能看到「正在向量化 120/300 块」，
--    而不是只有一个 running。进度由处理器自己上报，0-100。
-- 2) chats 增加 retrieval_json：书灵的召回强度按会话保存（向量路 / BM25 路 / 重排条数）。
-- 3) 任务列表要按 kind + ref_id 反查章节标题，补一个索引。

ALTER TABLE task_jobs ADD COLUMN progress INTEGER NOT NULL DEFAULT 0;
ALTER TABLE task_jobs ADD COLUMN detail TEXT NOT NULL DEFAULT '';
ALTER TABLE task_jobs ADD COLUMN stage TEXT NOT NULL DEFAULT '';

ALTER TABLE chats ADD COLUMN retrieval_json TEXT NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS ix_task_jobs_kind_ref ON task_jobs(kind, ref_id);
CREATE INDEX IF NOT EXISTS ix_task_jobs_status ON task_jobs(status);
