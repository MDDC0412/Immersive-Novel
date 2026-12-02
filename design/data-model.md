# 数据模型

> 全部表结构由 `backend/app/db/migrations/NNNN_*.sql` 按版本号顺序执行，
> 启动时写在 `schema_migrations` 里。**不允许用 `create_all` 当正式迁移。**
> 相关：[架构设计](architecture.md) · [功能设计](features.md)

---

## 1. 表清单

| # | 迁移 | 表 | 说明 |
|---|---|---|---|
| 0001 | init | `books` `chapters` `segments` | 书 / 章 / 段 |
| 0002 | utterances | `utterances` | 句子（朗读的最小单位） |
| 0003 | providers | `providers` | 五类模型供应商（密钥加密） |
| 0004 | indexing | `chunks` `chunk_vectors` `bm25_terms` `bm25_stats` `bm25_dict` `chapter_summaries` `entities` `entity_aliases` `task_jobs` `reading_progress` | 检索层与任务队列 |
| 0005 | chat | `chats` `messages` | 会话与消息（含引用、轨迹） |
| 0006 | images | `scenes` `image_assets` | 场景卡与图片资产 |
| 0007 | cast | `scene_cast` | 每幕出场角色 |
| 0008 | character_library | —（`entities` 加列） | 角色库：`kind/in_library/locked/reference_path` |
| 0009 | usage_budget | `usage_events` `budgets` `app_settings` | 记账、预算、全局设置 |
| 0010 | voices | `voice_profiles` | 音色档案（取代固定 7 槽） |
| 0011 | prompts | `prompt_templates` | 可编辑的内置提示词 |
| 0012 | job_progress | —（`task_jobs` 加列） | 任务进度与阶段 |
| 0013/0014 | voice_* | —（`voice_profiles` 加列） | 手动音色绑定、音色设计 |
| 0015 | book_cover | —（`books` 加列） | 封面路径 |

---

## 2. 核心关系

```mermaid
erDiagram
    books ||--o{ chapters : has
    chapters ||--o{ segments : has
    chapters ||--o{ chunks : has
    chunks ||--|| chunk_vectors : has
    chunks ||--o{ bm25_terms : indexed
    chapters ||--o| chapter_summaries : summary
    chapters ||--o{ scenes : scenes
    scenes ||--o{ image_assets : images
    scenes ||--o{ scene_cast : cast
    books ||--o{ chats : chats
    chats ||--o{ messages : messages
    books ||--o{ task_jobs : jobs
    books ||--|| reading_progress : progress
```

外键统一 `ON DELETE CASCADE`：删书会连带删掉章节、段落、块、向量、倒排、摘要、场景、图、会话、任务。

**唯一例外**是 `bm25_dict`（df 统计）：它不挂在 book 上，删书后需要显式重算，
否则残留的「幽灵文档」会把全库 IDF 拉偏。这是删书流程里必须做的一步。

---

## 3. 关键字段说明

### books

| 字段 | 说明 |
|---|---|
| `file_sha256` | 上传去重键 |
| `file_path` | `data/` 下的相对路径（UUID 命名，**不含原文件名**） |
| `chapter_count` | 冗余计数，书架列表直接显示 |
| `book_summary` / `book_summary_vec` / `book_summary_dim` | 全书梗概与书级向量（全局问答路由用） |
| `cover_path` | 封面相对路径 |

### chunk_vectors

| 字段 | 说明 |
|---|---|
| `vec` | `float32` 的 BLOB，进程内 NumPy 精确检索 |
| `norm` | 预存模长，余弦相似度 = 点积 / 模长，避免每次重算 |
| `dim` / `model` | 换 Embedding 模型后用来判定「这批向量过期了」 |

### task_jobs

| 字段 | 说明 |
|---|---|
| `kind` | `chunk / embed / summary / book_summary / image / tts / bm25 / vacuum / cleanup / book_delete` |
| `ref_id` | 幂等键的一半（章 id、场景 id、书 id…） |
| `status` | `queued / running / done / failed / canceled` |
| `payload_json` | 任务参数（`force`、`summary_mode`、画幅、超分…） |
| `progress` / `stage` / `detail` | 进度与阶段文案，界面上直接显示 |
| `attempts` / `max_attempts` | 指数退避重试 |
| `paused` / `paused_reason` | 预算闸门命中时带标记入队 |

### reading_progress

| 字段 | 说明 |
|---|---|
| `chapter_idx` / `seg_id` / `utterance_idx` | 读到哪儿（文本模式 / 按段 / 按句） |
| `mode` | `text` / `manual` / `audio` |
| 语义 | 默认「只进不退」；`mark` 接口允许用户显式改回更早的位置 |

### providers

| 字段 | 说明 |
|---|---|
| `kind` | `llm / embed / rerank / tts / image` |
| `api_key_enc` | Fernet 密文；接口只返回打码值 |
| `protocol` | `openai` / `openai-responses` / `siliconflow` / `cohere` / `dashscope` … |
| `last_check_json` | 最近一次体检结果（可达性 + 模型能力上限） |

### usage_events / budgets

| 字段 | 说明 |
|---|---|
| `usage_events.kind` | `llm / embed / tts / image / upscale` |
| `usage_events.qty` | tokens / 字符 / 张数，按 `kind` 解释 |
| `budgets.scope` | `day / week / month`（可再按 book 维度限） |
| `budgets.policy` | `pause`（超限停）等 |

---

## 4. 存储约定

| 项 | 约定 |
|---|---|
| 时间 | 一律 UTC 入库，序列化带时区 |
| 路径 | 只存**相对** `data/` 的路径，拼接一律走 `core/paths.py` |
| 密钥 | 只存密文；`data/.secret.key` 首次启动自生成，**换掉等于所有密钥作废** |
| 向量 | BLOB 存原始 `float32`，不存 base64 / JSON（体积与解析成本都更差） |
| 大文本 | 章节正文在 `chapters` / `segments`，摘要与梗概分表，避免大表拖慢列表查询 |
