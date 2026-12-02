-- 2026-12-02：区分「手动指定音色」与「合成时自动记下的音色」。
-- 旧逻辑 ensure_audio 会把解析出的 profile id 写回 utterance.voice_profile_id，
-- 于是用户把默认旁白换成浏览器音色/新音色后，旧句子仍优先用旧 profile，听起来
-- 像「选了浏览器音色却还是服务端声音」。新增 voice_manual，只有逐句手动纠正才为真。

ALTER TABLE utterances ADD COLUMN voice_manual INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS ix_utterances_voice_profile ON utterances(voice_profile_id);
