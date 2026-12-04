# 架构设计

> 面向维护者。所有内容以仓库当前代码为准，改动代码后请同步更新本文。
> 相关：[功能设计](features.md) · [关键流程](flows.md) · [数据模型](data-model.md) · [决策记录](decisions.md)

---

## 1. 一句话架构

**单进程 FastAPI + SQLite + 进程内向量缓存**，前端是一个 Vue 3 SPA；
所有模型能力（LLM / Embedding / Rerank / TTS / 图像）都是**可选的出站 HTTP 调用**，缺了就降级。

```
┌──────────────────────────────────────────────────────────────┐
│ 浏览器：Vue 3 SPA（Vite / Pinia / Element Plus）              │
│  阅读器 · 书架 · 问答侧栏 · 音色 · 供应商 · 任务 · 资源       │
└───────────────┬──────────────────────────────────────────────┘
                │ HTTP / SSE
┌───────────────▼──────────────────────────────────────────────┐
│ 单进程后端（uvicorn，禁止 --workers）                         │
│                                                              │
│  api/        路由：校验 + 编排，不含业务                     │
│    ↓                                                         │
│  services/   业务逻辑（按域分包）                             │
│    ├─ ingest      入库：切章、分段                            │
│    ├─ indexing    分块、向量、BM25、摘要                      │
│    ├─ retrieval   三路召回 + RRF + 重排                       │
│    ├─ chat        SSE 问答、记忆窗口                          │
│    ├─ tts         句级合成、预取、音色解析                    │
│    ├─ images      场景卡、生图队列                            │
│    └─ …           cost / budget / library / assets / covers   │
│    ↓                                                         │
│  providers/  出站 HTTP 唯一出口（llm / embed / rerank / tts / │
│              image），统一超时、重试、错误翻译、密钥解密      │
│  db/         模型、会话、迁移                                 │
│  workers/    任务队列（SQLite 条件更新抢占）+ CPU 进程池       │
│  core/       错误、路径、日志、加密、时间                     │
└───────────────┬──────────────────────────────────────────────┘
                │
        ┌───────▼────────┐        ┌──────────────────┐
        │ SQLite (WAL)   │        │ data/ 文件系统    │
        │ data/app.db    │        │ uploads/audio/…  │
        └────────────────┘        └──────────────────┘
```

依赖方向只有一条：`api → services → providers / db`。反过来引用一律视为违规。

---

## 2. 运行时约束（违反会直接坏数据）

| 约束 | 原因 | 落地方式 |
|---|---|---|
| **后端必须单进程** | SQLite 单写者 + 进程内向量缓存；再起一个进程会同时写库、缓存互不可见 | 启动脚本不带 `--workers`；Docker 里也只有 1 个 uvicorn 进程 |
| **CPU 密集任务不进事件循环** | jieba 分词、bigram、切章、分块会阻塞整个事件循环 | 一律 `ProcessPoolExecutor`（`workers/cpu.py`），提交的函数必须是模块级、可 pickle |
| **不预置模型权重** | 仓库体积与许可 | 所有模型都通过外部 HTTP 地址接入 |
| **时间统一 UTC 入库** | 预算按自然日切分、跨时区不漂 | 模型层统一 `UTC`，序列化带时区 |
| **密钥只存密文** | 供应商 key 是用户隐私 | Fernet 加密存 `providers.api_key_enc`，`data/.secret.key` 首次启动自生成 |
| **`data/` 路径只经 `core/paths.py`** | 相对路径按仓库根解析，避免启动目录不同写错地方 | 任何模块不得自己拼字符串 |

---

## 3. 后端分层

### 3.1 `api/` — 只做 HTTP

- 解析请求 → 调 service → 返回 schema。
- 不写业务判断，不直接查库，不起后台任务（只入队）。
- 出错统一抛 `AppError`，由 `main.py` 的全局异常处理器转成
  `{"error": {"code", "message", "detail"}}`，前端按 `code` 分支。

### 3.2 `services/` — 业务逻辑

每个子包一个域，彼此不反向依赖。核心几个：

| 包 | 职责 | 关键文件 |
|---|---|---|
| `ingest/` | 解析上传文件 → 切章 → 分段 | `dispatch.py`、`chapter_split.py`、`segment.py` |
| `indexing/` | 分块、向量化、BM25 建库、章节摘要、全书梗概 | `indexer.py`（任务处理器）、`chunk.py`、`bm25.py`、`vector_store.py` |
| `retrieval/` | 向量 / 关键词 / 摘要三路召回 + RRF + 可选重排 | `service.py` |
| `chat/` | 会话、消息、SSE 流式回答 | `service.py` |
| `tts/` | 句子合成、预取、音色解析与档案 | `service.py`、`voices.py`、`prefetch.py` |
| `images/` | 场景卡同步、生图任务、画幅与超分 | `service.py`、`scenes.py`、`cast.py` |
| `cost/usage/budget` | 成本预估、用量记账、预算闸门 | `cost.py`、`usage.py`、`budget.py` |

### 3.3 `providers/` — 出站 HTTP 的唯一出口

五种能力共用一个 `ProviderSpec`：

```
origin / base_url / model / protocol / api_key(明文仅在内存) / timeout / 能力上限
```

- 统一 `httpx.AsyncClient`，禁止各模块自己 new client。
- 状态码翻译：`401/403` → 鉴权失败（不重试）；`429/5xx/超时` → 可重试；
  上游错误文本截断 200 字进 `detail`，绝不回显密钥。
- 「体检」把结果写回 `providers.last_check_json`，接口只返回打码后的值。

### 3.4 `workers/` — 任务队列

- 任务表 `task_jobs` 是唯一真相；**抢占靠条件更新**：
  `UPDATE task_jobs SET status='running' WHERE id=? AND status='queued'`，用影响行数判断是否抢到。
- 同类任务有信号量（`summary 3 / embed 6 / chunk 4`，图像 1）。**先等信号量再抢占**，避免占着任务干等。
- 幂等键是 `kind + ref_id`；`force=True` 才允许重跑已完成的任务。
- 失败指数退避；启动时把遗留的 `running` 重置为 `queued`（孤儿回收）。
- 预算不足时任务带 `paused` 标记入队，界面上可见、可恢复。

### 3.5 `core/` — 横切

`errors`（错误码表）、`paths`（data 目录解析）、`crypto`（Fernet）、`logging`（结构化、脱敏）、`time`（UTC）。

---

## 4. 检索与存储

### 4.1 向量

`chunk_vectors(chunk_id, dim, vec BLOB, norm)`：向量以 `float32` BLOB 存 SQLite，
进程内 `vector_store` 缓存整本书的矩阵，用 NumPy 做**精确**余弦检索。

选择理由见 [决策记录 §1](decisions.md)：个人书库规模（万级块）下，精确检索比近似索引更简单、更准、更好测。

### 4.2 关键词

自实现 BM25，三张表：

| 表 | 含义 |
|---|---|
| `bm25_terms(token, kind, chunk_id, tf)` | 倒排 |
| `bm25_stats(book_id, kind, chunk_id, length)` | 块长度（归一化分母） |
| `bm25_dict(token, kind, df)` | 文档频率，建库后全表 `GROUP BY` 重算 |

`kind` 两路：jieba 词级、字符 bigram（中文短查询的兜底）。

### 4.3 融合

三路召回（向量 / BM25 / 章节摘要命中）用 **RRF** 融合；配了 Rerank 再重排，
没配就按融合顺序（降级可见，不影响可用性）。

### 4.4 剧透边界

陪读模式读 `reading_progress`，召回只取 `chapter_idx <= 进度` 的块。
没有进度时按第 0 章处理（宁严勿松）。

---

## 5. 前端结构

```
src/
  api/          按域拆的请求封装 + OpenAPI 生成的类型（openapi.ts 禁止手改）
  components/   组件（阅读器、问答、场景、音色、供应商、资源…）
  composables/  useLatest（请求竞态）、useTheme（昼夜）、useAutoCenter、useActiveScene
  stores/       player（唯一播放器状态）、capability
  views/        Shelf / Reader / Providers / Voices / Usage / Tasks / Manage
  styles/       tokens.css（颜色/字号/间距唯一来源）+ app.css
```

三条前端硬规矩：

1. **播放器状态单一**：对外只暴露 `utteranceIdx`，组件不得各自维护 `currentTime`。
2. **样式只用 token**：颜色、间距、字号都从 `tokens.css` 取，组件里禁止写死色值。
3. **请求竞态统一防护**：`await` 之后要改状态的地方，一律 `useLatest` 领 token、回来先验。

### 5.1 移动端适配（2026-12-04）

手机与竖屏平板不是「把桌面缩小」，而是换一套交互。适配集中在
`styles/app.css` 末尾的「移动端」一节 + 各组件 scoped 样式里的同名断点。

| 断点 | 管什么 |
|---|---|
| `(hover: none) / (pointer: coarse)` | 触屏：悬停才出现的控件改成常显；可点目标抬到 40px |
| `≤ 1024px` | 播放条改两行（上排播放键 + 当前句，下排控件自动换行）。桌面「一行 9 个控件」在 768 的平板上会把章节名挤成竖排 |
| `≤ 900px` | 宽表在自己容器里横滑（单元格 nowrap）；顶栏文字按钮只留图标；页眉工具条另起一行 |
| `≤ 720px` | 手机主层：单列、抽屉铺满、播放条变成贴底的整宽条（只留「播放/上一句/下一句/朗读方式/语速」，其余进「⋯ → 播放选项」面板）、书架菜单变底部面板 |
| `≤ 480px` | 小屏手机再收一档留白；`tokens.css` 里把 `--fs-ui / --fs-micro` 抬到 12/11px |

两条踩过的坑，别再踩：

- **横向滚动藏按钮 = 按钮不存在。** 播放条一开始把「更新书签 / 预生成 / 连播 / 跟随」
  放在可横滑的控件区里，结果它们永远在屏幕外，而文案还在说「跟随已暂停」——
  用户知道有问题却没有地方点。手机上宁可少摆几个控件，也不要摆到看不见的地方：
  高频的留在条上，低频的收进 `PlayerOptions.vue` 的底部面板。
- **`innerWidth` 会被内容撑大。** 手机浏览器（含 Chrome 移动模拟）在内容横向溢出时会把
  布局视口撑宽，于是「`≤720px` 才生效」的规则刚好失效，表格撑宽就再也回不来，页面卡在
  736px 这种半吊子宽度上。所以「让内容变宽」的规则（宽表横滑）放在 900，而不是 720。
- **flex 行里的中文按钮会被挤成竖排。** `.ghost` / `.pager button` 统一 `white-space: nowrap`，
  各页页眉的工具条在窄屏一律换行另起一行。
- 顶栏与播放条用 `env(safe-area-inset-*)`（`viewport-fit=cover`）让开刘海与底部横条。

---

## 6. 降级矩阵

任何一类能力缺失，应用都必须还能用：

| 缺失能力 | 表现 |
|---|---|
| LLM | 问答退化为「检索结果列表 + 原文片段」；摘要类任务明确报「未配置」并不重试 |
| Embedding | 只用 BM25 关键词检索；向量相关进度显示 0 并标注不可用 |
| Rerank | 跳过重排，按 RRF 融合顺序返回 |
| TTS | 退化为浏览器 `speechSynthesis` 逐句朗读 |
| 图像 | 场景卡照常显示，只没有图（占位卡 + 明确原因） |
| 全部缺失 | 仍可上传、切章、阅读、做关键词检索 |

`GET /api/capability` 把每类能力的状态（`ready / degraded / missing`）与原因一次性告诉前端，
界面上不允许「静默失效」。

---

## 7. 启动顺序（`lifespan`）

1. 解析 `data/` 路径，确保目录存在；
2. 初始化数据库、按版本号顺序执行迁移；
3. 种入内置提示词（已存在的用户版本不覆盖）；
4. 回填 `scenes` 行（幂等，只有第一次真的写）；
5. 注册任务处理器，启动任务队列与 CPU 进程池；
6. 把遗留 `running` 任务重置为 `queued`；
7. 服务就绪。

退出时反序关闭：停止接单 → 等任务收尾 → 关进程池 → 关数据库。
