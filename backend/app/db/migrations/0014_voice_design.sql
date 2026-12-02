-- 2026-12-02：文生音色（voice design）的记录。
-- 和克隆分开存：克隆是参考音频，设计是提示词；两者都能生成 voice_id，但来源不同。

ALTER TABLE voice_profiles ADD COLUMN design_prompt TEXT NOT NULL DEFAULT '';
ALTER TABLE voice_profiles ADD COLUMN design_status TEXT NOT NULL DEFAULT '';
