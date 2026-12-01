-- M4：角色卡与每幕出场角色。
-- 角色卡 = 每个角色一条「外貌/服饰描述 + 固定 seed」，选「角色卡」档位时拼进提示词；
-- 出场角色默认按正文里出现的名字/别名自动识别，用户可以手动覆盖（scene_cast + cast_locked）。
-- 外键一律 ON DELETE CASCADE：删书/删场景时一起清干净。

-- ---------------------------------------------------------------------------
-- 角色卡字段：挂在 entities 上（一书一角色一条，天然一对一）
-- appearance 用英文写，主流程图模型对英文外貌描述更稳；seed 空 = 按名字派生
-- ---------------------------------------------------------------------------
ALTER TABLE entities ADD COLUMN appearance TEXT NOT NULL DEFAULT '';
ALTER TABLE entities ADD COLUMN image_seed INTEGER;

-- ---------------------------------------------------------------------------
-- 每幕的手动出场名单：只有 cast_locked=1 时才以这张表为准，否则用自动识别
-- ---------------------------------------------------------------------------
ALTER TABLE scenes ADD COLUMN cast_locked INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS scene_cast (
    scene_id INTEGER NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (scene_id, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_scene_cast_entity ON scene_cast(entity_id);
