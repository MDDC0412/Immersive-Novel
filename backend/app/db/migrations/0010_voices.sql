-- M5：音色档案（取代固定 7 槽）。
-- 不限数量、名字用户自定义；provider_id 为空 = Edge 内置音色。
-- target_model 是克隆音色的目标模型：千问要求「复刻用的模型」与「合成用的模型」一致，
-- 不一致会直接合成失败，所以必须随音色一起存。
-- clone_status: ''（未克隆）| deploying（千问异步审核）| ok | failed。

CREATE TABLE voice_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'character',
  entity_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL,
  provider_id INTEGER NULL REFERENCES providers(id) ON DELETE SET NULL,
  voice_id TEXT NOT NULL DEFAULT '',
  target_model TEXT NOT NULL DEFAULT '',
  speed REAL NOT NULL DEFAULT 1.0,
  pitch REAL NOT NULL DEFAULT 0.0,
  volume REAL NOT NULL DEFAULT 1.0,
  clone_audio_path TEXT NOT NULL DEFAULT '',
  clone_ref_text TEXT NOT NULL DEFAULT '',
  clone_status TEXT NOT NULL DEFAULT '',
  clone_voice_id TEXT NOT NULL DEFAULT '',
  preview_path TEXT NOT NULL DEFAULT '',
  is_default INTEGER NOT NULL DEFAULT 0,
  sort INTEGER NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL
);

CREATE INDEX ix_voice_profiles_book ON voice_profiles(book_id);

ALTER TABLE utterances ADD COLUMN speaker_id INTEGER NULL REFERENCES entities(id) ON DELETE SET NULL;
ALTER TABLE utterances ADD COLUMN voice_profile_id INTEGER NULL REFERENCES voice_profiles(id) ON DELETE SET NULL;
ALTER TABLE utterances ADD COLUMN audio_format TEXT NOT NULL DEFAULT 'mp3';
ALTER TABLE utterances ADD COLUMN audio_bytes INTEGER NOT NULL DEFAULT 0;
