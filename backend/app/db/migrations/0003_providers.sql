-- 模型供应商：五类能力（llm/embed/rerank/tts/image）共用一张表，按 kind 区分。
-- api_key_enc 存 Fernet 密文，接口只回打码值（AGENTS.md §2.5）。
-- last_check_json 是体检快照，结构见 schemas/providers.py 的 ProviderCheck。
CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    protocol TEXT NOT NULL DEFAULT 'openai',
    base_url TEXT NOT NULL DEFAULT '',
    api_key_enc TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    extra_json TEXT NOT NULL DEFAULT '{}',
    pricing_json TEXT NOT NULL DEFAULT '{}',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    is_default INTEGER NOT NULL DEFAULT 0,
    last_check_json TEXT,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_providers_kind ON providers(kind);
-- 同一类能力只允许一个默认：靠部分唯一索引在库里兜住，而不是只靠 service 层自觉
CREATE UNIQUE INDEX IF NOT EXISTS ux_providers_default ON providers(kind) WHERE is_default = 1;
