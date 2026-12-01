-- M4：角色库。
-- 摘要阶段抽出来的 entities 混着人物/地点/组织/作品；这里加类型（新索引由模型标注，
-- 存量用启发式），并加「是否已导入角色库 / 是否锁定 / 角色参考图」三件事。
-- 角色卡只在 in_library=1 时出现在列表与自动出场里；删除 = 移出库，不删实体。

ALTER TABLE entities ADD COLUMN kind TEXT NOT NULL DEFAULT '';
ALTER TABLE entities ADD COLUMN in_library INTEGER NOT NULL DEFAULT 0;
ALTER TABLE entities ADD COLUMN locked INTEGER NOT NULL DEFAULT 0;
ALTER TABLE entities ADD COLUMN reference_path TEXT NOT NULL DEFAULT '';
