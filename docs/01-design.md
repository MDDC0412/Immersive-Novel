# 实现方案（v0.1）

> 依据：[需求冻结文档](00-requirements.md)。技术栈已定稿，本文给出目录、数据表、接口、任务模型。
> 状态：待评审，未编码。

---

## 一、技术栈（定稿）

| 层 | 选型 | 备注 |
|---|---|---|
| 运行时 | Python 3.12（**conda 环境**） | 与 RAG 项目习惯一致（那边是 3.11），本项目的环境名建议 `novel312` |
| 依赖管理 | **conda 建环境 + pip + `requirements.txt`** | 不引入 uv。`requirements.txt` 与 `requirements-dev.txt` 双文件；锁版本用 `pip freeze` 产物 `requirements.lock.txt` |
| Web | FastAPI + uvicorn | 单进程（见约束） |
| 数据 | SQLAlchemy 2（async）+ aiosqlite | 与 RAG 项目一致 |
| 校验 | Pydantic v2 + pydantic-settings | |
| 向量 | **SQLite BLOB + NumPy 精确检索**（见 §3.5） | 不用 Chroma/Qdrant |
| 全文 | jieba 词级 + 字符 bigram，自实现 BM25 | 沿用 RAG 项目思路，加 bigram 一路 |
| 文档解析 | python-docx / ebooklib / markdown-it-py / charset-normalizer；`.doc` 不承诺支持（有 LibreOffice/antiword 时子进程尽力转换） | |
| 编排 | **手写**（无 LangChain / LangGraph） | 流程固定为四个节点 |
| 前端 | Vite + Vue 3 + TS + Element Plus + Pinia + vue-router | 与 RAG 项目一致 |
| 类型同步 | `openapi-typescript` 从 `/openapi.json` 生成 | CI 校验生成结果与提交版一致 |
| 部署 | Docker Compose（backend + nginx 托管前端静态资源） | 生产只引用镜像 |

### 关键约束

1. **后端单进程**。SQLite 单写者 + 进程内向量缓存，不允许多 worker，不允许第二进程指同一 `data/`。
2. **CPU 密集任务一律进 `ProcessPoolExecutor`**：解析、切章、jieba 分词、bigram 倒排、BM25 IDF 重算。`async def` 里禁止直接调用。
3. **网络类长任务进 IO 池**：embedding、重排、LLM、TTS、生图。
4. **本地 GPU 任务共用一把锁**：本地 TTS 与本地生图串行，避免 6GB 卡互抢。

---

## 二、目录结构

```
backend/
  app/
    main.py               入口：生命周期、异常、CORS、静态挂载
    config.py             pydantic-settings，读 .env
    api/                  路由层，只做校验与编排
      books.py            上传/书架/删除/进度
      chapters.py         章节列表、正文、切章修正
      chat.py             会话、消息、SSE
      providers.py        五类供应商 CRUD + 体检
      voices.py           音色槽、试听、克隆上传
      images.py           场景、插图、重新生成
      jobs.py             任务队列查询/取消/重试
      settings.py         全局设置、能力总览
    services/
      ingest/             解析 → 切章 → 段落 → 预览修正
        dispatch.py       按格式分派
        txt.py md.py docx.py doc.py epub.py
        chapter_split.py  三层降级切章
        segment.py        段落切分 + 锚点
      indexing/           分块、向量、BM25、摘要
      retrieval/          三路召回、RRF、重排、剧透过滤
      chat/               历史窗口、query 改写、SSE、引用
      tts/                分句、句子分类、音色路由、合成、缓存
      image/              场景卡、预生成队列、一致性策略
      cost/               计价与预估
      capability.py       能力探测与降级决策（全项目唯一真相源）
    providers/
      base.py             HTTP 出口、错误翻译、连通性测试
      llm.py embed.py rerank.py tts.py image.py
    workers/
      queue.py            任务表 + 领取 + 重试 + 优先级
      cpu.py              ProcessPool 入口
      io.py               IO 池
    db/
      base.py models.py session.py seed.py
    core/
      errors.py logger.py crypto.py time.py paths.py
    schemas/              请求/响应模型（OpenAPI 由此生成）
    prompts/              内置提示词常量
  tests/
  Dockerfile

frontend/
  src/
    views/               书架、阅读器、对话、供应商、音色、任务、设置
    components/          阅读器、播放器、场景卡、引用气泡、能力徽标
    stores/              book、reader、player、chat、capability
    api/                 接口封装 + SSE 解析 + 生成的 types.ts
    router/
    styles/
  Dockerfile  nginx.conf

docs/                   本目录
data/                   运行时数据（gitignore）
```

---

## 三、数据表

### 3.1 内容

> **块的锚点（M3 落地口径）**：`chunks.seg_start / seg_end` 是**章内段落序号区间**。
> 引用角标要能跳到「第几段」并高亮，所以分块**绝不跨章**——跨章区间就失去了意义。
> 块尺寸以**字符**计（默认 400，可配 100–2000），不用 token：中文小说按字数更可预测，
> 也免掉 `tiktoken` 依赖（它首次使用要从网上下 BPE 词表，离线环境直接废）。

```sql
books(
  id, title, author, source_format, file_path, file_sha256 UNIQUE,
  total_chars, chapter_count, status,            -- uploading|parsing|ready|failed
  cover_path, created_at,
  book_summary,                                   -- 全书梗概（LLM，缺省为空）
  book_summary_vec BLOB, book_summary_dim,        -- 书目层向量
  tags_json                                       -- 类型标签，供书目层 BM25
)

chapters(
  id, book_id, idx, title,
  char_start, char_end,
  split_source,                                   -- heading|regex|weak|fallback|manual
  created_at
)

segments(                                         -- 段落，一切锚点的基础
  id, book_id, chapter_id, idx,
  text, char_offset,
  kind                                            -- para|heading|quote|blank
)

chunks(                                           -- 检索单元（原文）
  id, book_id, chapter_id,
  idx, text, seg_start, seg_end,
  is_confirmed, created_at
)

chunk_vectors(
  chunk_id PRIMARY KEY, dim, vec BLOB, norm,
  model, quant                                      -- f32|f16|i8
)

bm25_terms(                                       -- 倒排（词级与 bigram 两套）
  token, kind,                                      -- word|bigram
  chunk_id, tf,
  PRIMARY KEY(token, kind, chunk_id)
)
bm25_stats(book_id, kind, chunk_id, length)
bm25_dict(token, kind, df)

chapter_summaries(                                -- 第二层检索单元
  chapter_id PRIMARY KEY, book_id,
  summary, entities_json, scenes_json,
  model, tokens_in, tokens_out, created_at
)
```

### 3.1.1 分块策略（M3 落地）算法复用自用户另一个项目 `RAG/backend/app/services/chunking.py`（同一作者，算法直接搬），
针对小说做了三处改造：**尺寸单位 token → 字符**、**元数据 `page_no` → 章内段落区间**、
**去掉依赖 LangChain 的两种策略**。

| strategy | 边界依据 | 需要 Embedding | 说明 |
|---|---|---|---|
| `recursive` | 段落 → 句末 → 逗号，逐级下切后聚合 | 否 | **默认**。叙事文本通用性最好 |
| `sentence` | 一律先断句再聚合 | 否 | 对白密集、段落里混着旁白与对话的章 |
| `paragraph` | 以段为单位聚合，段超目标两倍才下切 | 否 | 引用最贴近作者原分段 |
| `semantic` | 相邻句向量相似度 < 阈值处断开 | **是** | 话题跳跃频繁的书；**默认关**，开则入库成本约翻倍 |

`RAG` 里还有两种策略没有搬过来，原因记在案：

- `fixed`（定长硬切）：会把句子切断，引用会指到半句话中间，对小说是负收益。
- `markdown`（按 `#` 标题分节）：依赖 `langchain_text_splitters`，而 `AGENTS.md §2.9` 明令禁止
  LangChain；且章节结构已由 M1 的切章提供，不必再从标题推一遍。
- `parent_child`（小块检索 + 父块回填）：属于**检索侧**设计（§四 ③），等检索链路跑通再决定要不要加。

统一约束：**绝不跨章**；极小尾块（< 60 字）并入前一块；块内不切句，只有单句本身超长时才按逗号或硬切。

### 3.1.2 逐章结构化调用（M3 落地）

一次调用出四件套，字段与提示词见 `services/indexing/summarize.py`：

| 项 | 取值 | 理由 |
|---|---|---|
| 一章几次调用 | **1 次** | 拆成四次会让同一章文本反复计费，人物一致性还得靠再传上下文 |
| 单章输入上限 | **12,000 字** | 三体2 有 14 万字的「章」，硬塞会爆上下文、整章的钱白花；超限截断并在日志里标注 |
| 输出上限 | `max_tokens=3000` | 思考型模型会先把额度花在 reasoning 上，给少了 JSON 会被截断（实测 900 就会断） |
| 思考模式 | `disabled` | 结构化抽取不需要推理；实测耗时砍半 |
| 段落锚点 | 正文按 `[段号] 正文` 拼给模型 | 让它能直接引用段落区间；返回的区间会被夹到本章范围内，防越界引用 |

**实测（2026-12-01，`deepseek-v4.1-flash`，《三体》第 1 章 8,251 字 / 133 段）**：
耗时 **20.5 s**，tokens 进/出 = **5,826 / 2,901**；产出摘要 108 字、8 个人物（含 5 条别名）、
5 个场景（含英文画面提示词），段落区间正确。
注意输出里约有一半是 reasoning token —— 这是「混合思考」模型的固有开销，
换成非思考模型（如 `glm-5.3` / `mimo-v2.6-pro`）会更省更快，用户在界面上换默认供应商即可。

**实跑记录（2026-12-01，《三体》72 章）**

按「全量分块 + 向量化、摘要只做前 10 章」跑了一遍，过程中抓到两个真 bug（已修）：

| 现象 | 根因 | 修法 |
|---|---|---|
| 20 个向量化任务报 `400 请求参数不被接受` | 一次发 64 个 400 字的块（约 25K 字符），**条数没超、token 超了** | 按**条数 + 字符数**双限制切批（16 条 / 4000 字），且遇到 400 自动对半二分降级 |
| 向量只补齐到 1506/2142，剩下的大章永远补不齐 | 向量化任务只处理一批（64 块）就标记 done，而幂等规则又拦住再次入队 | 任务内**循环到底**（上限 50 批），并在日志里记录每批用量 |

最终结果：

| 项 | 数值 |
|---|---|
| 章节 / 块 / 向量 | 72 / **2,142** / **2,142（100%）** |
| 章节摘要 | 10 章（按约定只跑前 10 章） |
| 人物条目 | 51（含别名，如「大史→史强」「常将军→常伟思」） |
| 全书梗概 | 有 |
| 检索抽查 | 「叶文洁按下了发射键」→ 红岸发射系统那段，**0.6817**；「史强是个什么样的警察」→ 0.6035 |
| 任务 | 155 个全部 done / failed 0（最后一次重跑后） |

> 唯一没摘要成功的是「开篇」（版权页 + 内容简介，不是叙事文本），模型返回的不是合法 JSON。
> 这类非正文章节失败属于预期，不会影响正文索引。

### 3.1.3 解析与切章的实测加固（2026-12-01，用《三体》《剑来》《一人之下》真书验证）

真实长篇小说暴露了 M1 阶段没测到的问题，已修：

| # | 现象 | 根因 | 现在的做法 |
|---|---|---|---|
| 1 | 整本乱码、书名变成「内容简介：」、只切出 4 章 | `decode_bytes` 只把**前 512KB** 交给 charset-normalizer，它返回 `None` 后代码退回 UTF-8，把 GBK 字节硬解 | BOM（UTF-8 / UTF-16）→ **严格 UTF-8** → **严格 GB18030 + 汉字比例校验** → 探测库（喂整份字节）→ UTF-8 兜底 |
| 2 | 开篇整章挤成一整面墙的字 | 分段只认空行；该书是实体书转出的「**一行一段**」排版（11,948 行 / 仅 57 处空行） | **整章一次性判定**排版：非空行数 ≥ 空行块数 × 3、块中位长度 ≥ 200 字、**≥ 60% 的行以句末标点/收尾引号结尾**（第三条专门防「每 80 字硬折行」的 txt 被误判） |
| 3 | 只有 45 章，三体2 整部 33 万字被吞进「序章」 | 章节标记只认 `第X章/回/节/卷/集/部`，不认「**上部/中部/下部**」与「**【时间地点】**」场景标记 | 两种标记都纳入结构信号；只有标题没有正文的空章丢弃 |
| 4 | 《剑来》37.8MB 上传要 **64.4 秒** | 切章在事件循环里跑、30 万个 Segment 对象跨进程 pickle、段落逐条 ORM 插入 | 切章进进程池；进程池只回**纯元组**；段落 `executemany` 批量插入（5000 行/批）。**64.4s → 6.9s** |

实测数据（同一台机器）：

| 文件 | 大小 | 字数 | 章数 | 上传耗时 |
|---|---|---|---|---|
| 剑来.txt | 37.8 MB | 13,028,814 | 1,221 | **6.9 s** |
| 一人之下.txt | 7.0 MB | 3,286,931 | 982 | 22.5 s（优化前） |
| 三体三部曲.txt | 1.7 MB | 899,568 | 72 | **0.3 s** |

**仍然存在的限制**：三体2 的「上部/中部/下部」内部没有更细的章节标记（源文件如此），
因此会有 7–14 万字的大章。可在阅读器里手动拆分（`PUT /api/books/{id}/chapters` 按区间重建）；
索引侧对超长章按块处理，摘要层需单独给出上限策略（见 ②e）。

**已知技术债**：删书后 SQLite 不会自动回收磁盘空间（删了 69 MB 数据，`app.db` 还是 69 MB），
需要时手动 `VACUUM`。

### 3.1.4 BM25 双路倒排（M3 ③-2 落地）

**为什么自己实现而不用 `bm25s`**（`AGENTS.md §3.1` 允许的例外，理由必须写在这）：

`bm25s` 是「**一个语料库一份稀疏矩阵**」的模型：加一本书要重建整个矩阵，删一本书也要重建；
跨书检索要么把全库塞进一个矩阵（每次加书都全量重算），要么按书各存一份、查询时加载 N 份再合并。
而本项目的需求是「全库共享一张倒排、按书增量、跨书零额外成本」，两者模型不兼容。

所以按 §3.1 的三张表自己实现，打分公式就是**标准 Okapi BM25**（`k1=1.5, b=0.75`），没有魔改：

| 表 | 内容 |
|---|---|
| `bm25_terms(token, kind, chunk_id, tf)` | 倒排：某个 token 在某块里出现几次 |
| `bm25_stats(book_id, kind, chunk_id, length)` | 块长度（BM25 的归一化分母） |
| `bm25_dict(token, kind, df)` | 文档频率；建库后用一次全表 `GROUP BY` 重算，不逐条维护 |

**两路分词为什么要并存**（实测发现的真实差异）：

```
jieba 把「山门前」切成 → 门前          ← 「山门」这个地名丢了
字符 bigram 切出       → 山门、门前…   ← 不依赖词典，天然能匹配
```
词级对普通词更准，bigram 对**人名 / 门派 / 法宝名这类未登录词**是唯一兜底。两路各召回再融合（③-3 的 RRF）。

**IDF 用全局口径**：倒排全库共享，所以 `N` 与 `avgdl` 取所有已索引块的总数与平均长度；
书内检索只是加 `book_id` 过滤，不单独算一套统计——否则同一段文本换个范围就换一个分数，难以解释。

**实测（《三体》2,142 块，两路都建）**：耗时 **18.6 秒**，`app.db` 从 69.2 MB 涨到 **121.4 MB（+52 MB）**。
这是倒排的固有成本（字符 bigram 的条目数约等于正文字数）；要省空间只能砍掉 bigram 一路，
但那样专有名词就召回不到了，不值得。

检索抽查（同一本书、同样 k=3）：

| 查询 | 词级 Top1 | bigram Top1 |
|---|---|---|
| 叶文洁 红岸 | 11.79 · 红岸基地那段 | 16.98 · 同一段 |
| 古筝行动 | 11.07 · 纳米丝那段 | 10.79 · 同一段 |
| 智子 | 5.18 · 智子别墅 | 5.20 · 智子系统 |

### 3.1.5 删书：一个动作清干净

`DELETE /api/books/{id}` 一次调用带走全部，**不要求用户分别删索引**：

| 对象 | 谁来清 |
|---|---|
| `chapters / segments / chunks / chunk_vectors / utterances` | 外键 `ON DELETE CASCADE` |
| `bm25_terms`（挂在 `chunks` 上）、`bm25_stats / chapter_summaries / entities / entity_aliases / task_jobs / reading_progress`（挂在 `books` 上） | 外键 `ON DELETE CASCADE` |
| 上传原文件 | `services/library.delete_book` 显式 unlink |
| **进程内向量缓存** | 显式 `vector_store.invalidate(book_id)` |
| **BM25 的 df 统计** | 显式 `bm25.rebuild_doc_freq()`——倒排行被级联删掉了，但 df 是派生统计，不重算会留下「幽灵文档」把全库 IDF 拉偏 |
| 音频 / 插图缓存目录 | 显式 `shutil.rmtree(data/audio/<book_id>)` 与 `data/images/<book_id>` |

> 最后三样是**数据库管不到**的，2026-12-01 补上（此前确实漏了）。
> 对应的回归测试在 `tests/test_delete_cascade.py`：删完书后逐个断言上面每一类都归零，
> 连磁盘目录是否存在都检查。

**删完自动压缩磁盘（2026-12-01）**

SQLite 删行只是把页面标成「可复用」，**文件不会变小**。所以删书之后会自动排一个
`vacuum` 后台任务，跑 `VACUUM` + `PRAGMA wal_checkpoint(TRUNCATE)` 把空间真正还回去。

| 取舍 | 结论 |
|---|---|
| 为什么不用 `PRAGMA auto_vacuum = FULL` | 它每次提交都搬页面，索引 2000 个块的批量写入会被明显拖慢 |
| 为什么不用 `INCREMENTAL` | 只能回收文件末尾的空闲页，且必须建表前开启（或先整库 VACUUM 才能切换） |
| 为什么放后台任务而不是删书请求里同步跑 | VACUUM 要重写整个文件，大书库会「点删除转圈十几秒」；排成任务则接口立刻返回 |

**实测（真实库 121 MB）**：`VACUUM` + checkpoint 耗时 **1.39 秒**，
`app.db` 121.4 → 117.8 MB、`-wal` 40.2 → 0 MB，合计回收 **43.8 MB**。

> 两个踩过的坑：① aiosqlite 上一条语句的游标没关闭时，`VACUUM` 会报
> *"cannot VACUUM - SQL statements in progress"*（必须显式 `close()`）；
> ② WAL 模式下只量 `app.db` 会以为「一点没回收」，新内容其实是先进了 `-wal`。

### 3.1.6 检索链路（M3 ③-3 落地）

```
query
 ├─ 向量召回（需 Embedding）      ┐
 ├─ jieba 词级 BM25              ├─ RRF(k=60) ─→ 前 20 条 ─→ 重排（可降级）
 └─ 字符 bigram BM25             ┘                              │
                                                   最低分 < 0.35？→ 候选×3 再跑一轮
```

| 环节 | 取值 | 理由 |
|---|---|---|
| 每路候选数 | 30 | 再多也进不了重排窗口，只是多查几行 |
| RRF `k` | 60 | 论文经验值；压住「第一名远强于第二名」，让「两路都中游」赢过「一路第一」 |
| 重排窗口 | RRF 前 20 条 | 只发一次请求；重排是每问唯一花钱的环节，不宜全量送 |
| 扩召回阈值 | 重排分 < 0.35 | **只有重排分有绝对量纲**（0~1）；RRF 分没有绝对意义，拿它当阈值等于瞎猜 |
| 降级记录 | `degraded: ["embed" / "rerank" / "rerank_failed"]` | 缺能力必须让 UI 看得见（AGENTS.md §5） |

**实测（《三体》2,142 块，三路全开 + 真重排）**

| 查询 | 耗时 | 路径 | Top1（重排分） |
|---|---|---|---|
| 叶文洁按下发射键 | 1118 ms | vector + word + bigram | 红岸天线发射系统那段 · **0.9754** |
| 史强是个什么样的警察 | 353 ms | 三路 | 第 40 章史强对话 · 0.8244 |
| 三体人的智子是什么 | 345 ms | 三路 | 第 50 章 · 0.9204 |

> 无 Embedding / 无重排时的行为：`degraded` 里会写上 `embed`、`rerank`，
> 结果只来自关键词两路——功能照常可用，只是语义那条腿没了。

### 3.1.7 双层检索、全局路由与过程轨迹（M3 ③-4 落地）

**范围路由（全局模式）**：不指定书时先用两路挑候选书，再用 RRF 合并：

| 一路 | 依据 |
|---|---|
| 书级向量 | `books.book_summary_vec`（全书梗概的 embedding）与大致的语义近邻 |
| 全库关键词 | 三路倒排本来就全库共享，一次查询就能看出「哪几本书里有这些词」 |

**双层检索**：先用章节摘要挑 3 章，再在这些章里做块检索。
但有一条硬规则：**摘要覆盖率 < 50% 时不启用**。理由很实际——零星几章有摘要时按摘要过滤，
等于把正确答案挡在门外。实测《三体》14/72 章有摘要，所以现在是单层检索并在 `degraded` 里注明。

**过程轨迹（可视化用）**：检索层每跑一环就产出一条 `Step`，
字段与 RAG 项目的 SSE `step` 事件完全对齐（`name / label / status / detail / elapsed_ms`），
将来问答页右侧面板逐条点亮即可，不需要后端再改：

```
✓ 挑选相关书籍            822ms  书级向量 2 本，关键词 1 本
· 在章节摘要里定位相关章     4ms  摘要只覆盖 14/1293 章，按摘要过滤会漏，改用单层检索
✓ 向量召回                147ms  30 条
✓ 关键词召回（词级）          16ms  30 条
✓ 关键词召回（字符 bigram）   19ms  30 条
✓ RRF 融合三路结果           0ms  合并 56 个候选
✓ 重排精排                249ms  20 条，最高 0.975
```

状态只有四种：`done / skipped / failed / running`。**跳过与失败必须在面板上显示原因**
（例如「未配置 Embedding」「摘要覆盖不足」），否则用户会以为检索就是不好用。

**实测（两本书：三体 + 剑来，共 1,293 章 / 2,143 块）**

| 查询 | 路由结果 | Top1 | 备注 |
|---|---|---|---|
| 叶文洁按下发射键 | 三体、剑来 | 《三体》第 25 章 · 0.975 | 跨书路由正确 |
| 陈平安用剑 | 三体、剑来 | 《剑来》第 1 章 · 0.899 | 换了本书也能选对 |
| 智子是什么（章号上限 10） | 三体、剑来 | 《三体》第 2 章 · 0.405 | **剧透过滤生效**：只给前 10 章的内容，答案在后文所以分数偏低——这是陪读模式的正常代价 |

### 3.1.8 对话链路与 SSE 契约（M3 ④ 落地）

事件顺序（与 RAG 项目的可视化约定一致，前端右侧面板据此点亮）：

```
started → step* → retrieval → delta* → citations → done
                           └─ 没配 LLM 时走 fallback：只给检索列表，不编答案
```

| 事件 | 载荷 | 说明 |
|---|---|---|
| `started` | `{chat_id, message_id}` | 用户消息已落库 |
| `step` | `{name, label, status, detail, elapsed_ms}` | 与检索层 `Step` 完全一致 |
| `retrieval` | `{count, chapter_limit, chapter_limit_text, reranked, chapter_layer, degraded}` | 剧透边界如实告诉用户 |
| `delta` | `{text}` | 增量文本 |
| `citations` | `{items:[{n, chunk_id, book_id, book_title, chapter_idx, seg_start, seg_end, quote}]}` | 点角标跳原文 |
| `done` | `{mode, degraded, tokens_in, tokens_out, elapsed_ms}` | `mode ∈ llm \| fallback` |

**实测（《三体》，陪读模式，进度第 3 章）**

| 问题 | 耗时 | tokens | 结果 |
|---|---|---|---|
| 汪淼是谁 | 9.6 s | 2463 / 303 | 带 `[1][4][5]` 引用的分点回答 |
| 他为什么害怕倒计时 | 11.5 s | 2420 / 361 | 追问改写成功；模型答「这段原文里没有提到倒计时……你读到的部分还没到那儿」 |

第二问最能说明事情：**剧透边界生效时，模型会明确承认「没读到」，而不是瞎编**。

**三种范围模式（对话输入框旁切换）**

| 模式 | 检索范围 | 章号限制 | 入口 |
|---|---|---|---|
| 陪读 `companion` | 当前这本书 | 只到阅读进度 | 阅读器 |
| 全书 `analysis` | 当前这本书 | 不限 | 仅接口 |
| 全局 `global` | 所有已索引的书 | 不限 | 书架「对话」 |

**降级提示必须说人话**：后端给的是 `chapter_layer`、`rerank_failed` 这类代码，
前端统一翻成「章节摘要还不够，这次直接全文检索」「重排服务出错了，已退回融合顺序」。
只有真正需要用户去处理的（没配模型、生成中断）才标成警告色，其余是「换个办法接着干」，
不该吓人。全局模式下引用角标还要带书名，否则「[2] 第 40 章」看不出是哪本书。

### 3.1.9 成本预估（M3 ⑤ 落地）

`POST /api/cost/estimate` 返回「索引一本书 + 问 N 个问题」的估算，**开关一变金额就变**：

| 参数 | 作用 |
|---|---|
| `book_id` | 这本书的**全文字数 / 章数**（向量化按 `total_chars / 400` 估块，不看已入库多少） |
| `questions` | 问答与重排按次数累加 |
| `with_embedding` | 是否建向量索引；关掉就不出向量化那一行 |
| `with_summary` / `summary_whole_book` | 摘要按「前 10 章」还是「整本」算 |
| `with_rerank` | 关掉就少掉重排那一行 |
| `with_images` / `images_whole_book` / `images_per_chapter` | 生图张数与范围，与摘要范围各自独立 |
| `with_upscale` | 超分只在该 provider 声明支持时计入 |
| `with_tts` / `tts_whole_book` | 朗读按「正文字符数 × 元 / 百万字符」；范围可选前 10 章或全书 |

**2026-12-01 修正**：旧版用 `chunks` 表已有块数算向量化，书刚上架时整项为 0，用户看到的
就是「还没入库所以无法预估」。现在按 `books.total_chars / 400` 估全书块数，`indexed_chunks`
只写进备注。UI 按「上架入库 / 问答 / 插图」三组展示，每组标出走哪个模型。

**单价来自「模型供应商」里填的 `pricing`（元 / 百万 tokens），不预置任何价格。**
没填就按 0 计，并在 `unknown` 里逐条写明——**宁可显示「未配置单价」，也不假装免费**。
`assumptions` 里写清估算口径（每次问答约 2,500 入 / 400 出、每块 280 tokens 等），
因为用户看到金额时有权知道它是怎么算出来的。

实测估算常量取自《三体》真跑数据：单块 ≈ 280 tokens、单章摘要 ≈ 5,800 入 / 2,900 出。

### 3.2 人物与场景

```sql
entities(
  id, book_id, canonical_name, description,
  appearance, image_seed,                          -- M4 角色卡：英文外貌 + 固定 seed
  kind,                                            -- person|place|org|work|other（新索引由模型标注）
  in_library, locked, reference_path,              -- 角色库：导入 / 锁定 / 参考图
  first_chapter_id, source                         -- llm|rule
)
entity_aliases(
  id, entity_id, alias, UNIQUE(book_id, alias)
)

scene_cast(                                       -- M4 每幕手动出场名单
  scene_id, entity_id, PRIMARY KEY(scene_id, entity_id)
)

scenes(
  id, book_id, chapter_id, idx,
  seg_start, seg_end, beat, prompt,
  entity_ids_json, style, seed,
  image_path, image_status,                       -- pending|queued|generating|ready|failed
  error, attempts, created_at, UNIQUE(chapter_id, idx)
)
image_assets(                                     -- 同一场景的多张候选 / 重生成历史
  id, scene_id, book_id, path,
  prompt_used, provider_id, model, width, height, seed,
  is_current,                                     -- 阅读器正在铺的那张
  created_at
)
```

### 3.3 朗读

```sql
voice_profiles(                                    -- 音色档案：不限数量，名字用户自定义
  id, book_id,
  name,                                            -- 「旁白」「男主」……用户随便叫
  role,                                            -- narrator|character|extra（只影响默认分配顺序）
  entity_id,                                       -- 绑定角色卡（绑定关系只存这一份，角色卡界面读写它）
  provider_id, voice_id,                           -- 音色来源；provider_id 为空 = Edge 内置
  target_model,                                    -- 克隆音色的目标模型（千问要求与合成模型一致）
  speed, pitch, volume,
  clone_audio_path, clone_ref_text,                -- 克隆样本（相对 data/）
  clone_status,                                    -- ''|deploying|ok|failed（千问是异步审核）
  clone_voice_id,                                  -- 克隆返回的 voice_id
  preview_path, is_default, sort, created_at
)

utterances(
  id, book_id, chapter_id, seg_id, idx,
  text, kind,                                      -- narration|dialogue|inner
  speaker_id,                                      -- entities.id，可空
  voice_profile_id,                                -- 用哪个音色档案；空 = 按 default 解析
  voice,                                           -- 兼容字段：Edge 音色名 / 供应商 voice_id
  audio_path, audio_format, audio_bytes, duration_ms, status, error,
  created_at
)
```

> 多音色不需要改播放器：本来就是「一句一音频」，播放器逐句播 `audio_url`；
> M5 只是把「选哪条音色、用哪个供应商合成」前移到了 `voice_profiles`。

### 3.3.1 TTS 适配器与克隆（M5 落地）

`providers/tts.py` 按 `protocol` 分派，全部走 `providers/base.py` 的统一出口：

| protocol | 合成端点 | 响应 | 关键约束 |
|---|---|---|---|
| `openai` | `POST {base}/audio/speech` | 音频二进制 | 直接落盘 |
| `dashscope` | `POST {base}/services/audio/tts/SpeechSynthesizer` | `output.audio.url` / `data` | **Qwen-Audio-TTS 专用**；input 用 `text/voice/format/sample_rate`；**单次 ≤600 字**；按标点切分后拼接；WAV 头占位会按真实字节数修正时长 |
| `minimax` | `POST {base}/v1/t2a_v2` | `data.audio`（**hex**）或 `output_format=url` | 时长取 `extra_info.audio_length`（ms）；部分账号要 `GroupId` |
| `custom` | 用户配置的 URL | `binary / base64 / hex / url` 四选一 | 只允许白名单占位符，不执行表达式 |

**自定义 HTTP 配置**（存 `providers.extra_json["adapter"]`，UI 可视化编辑）：

```jsonc
{
  "method": "POST",
  "url": "https://api.example.com/v1/tts",
  "headers": { "Authorization": "Bearer {api_key}" },
  "body": { "model": "{model}", "text": "{text}", "voice": "{voice}", "speed": "{speed}" },
  "response": { "audio": "data.audio", "encoding": "hex",
                "duration_ms": "extra_info.audio_length", "chars": "usage_characters" },
  "limits": { "max_chars_per_request": 2000, "timeout_s": 120 }
}
```

- 占位符白名单：`{api_key}{model}{voice}{text}{speed}{pitch}{volume}`。
- 应用**不调用 LLM 生成配置**：设置页给一段可复制提示词（含 schema 与示例），
  用户拿去任意 AI 生成，粘回表单 → schema 校验 → 「试听一句」验证。
- 手动插件：`data/tts_plugins/*.py`，启动时加载，签名固定
  `async def synthesize(spec, text, voice, **params) -> TtsResult`；UI 标注「等同执行任意代码」。

**克隆**：

| 供应商 | 流程 | 状态 |
|---|---|---|
| 千问 | `POST {base}/services/audio/tts/customization`，`model=voice-enrollment`、`action=create_voice`、`audio=data:audio/wav;base64,...`；返回 `output.voice_id` | 异步审核：`DEPLOYING → OK / UNDEPLOYED`，后台任务轮询 `query_voice` |
| MiniMax | `POST /v1/files/upload`（multipart，`purpose=voice_clone`）→ `file_id`；`POST /v1/voice_clone`（`file_id` + 自定义 `voice_id`） | 一般同步返回；可带 `clone_prompt` 提升相似度 |

克隆失败不影响已有音色：`clone_status=failed` + 原因，UI 显示重试。

**音色设计（提示词，2026-12-02 加）**：

| 供应商 | 流程 | 返回 |
|---|---|---|
| 千问 | `POST {base}/services/audio/tts/customization`，`model=voice-enrollment`、`action=create_voice`、`voice_prompt`、`preview_text`、`target_model`、`prefix` | `output.voice_id` + `preview_audio.data`（Base64 wav）；创建免费，预览可能计费 |
| MiniMax | `POST {base}/voice_design`，`prompt` + `preview_text` | `voice_id` + `trial_audio`（hex）；预览按字符计费 |

- 千问 Qwen-Audio-TTS（3.0 / 3.1）与 CosyVoice 的当前文档都支持自定义音色；Qwen3-TTS 只支持系统音色。
  应用不硬编码模型白名单，`target_model` 由用户配置，上游拒绝时原样返回错误。
- 设计结果写 `voice_profiles.voice_id / design_prompt / design_status / preview_path`；
  预览按 `voice_design_preview` 记 TTS 用量。
- 千问试听文本 15–200 字，声音描述 ≤500 字；MiniMax 试听 ≤500 字。

### 3.4 存储与供应商

> **模型能力上限的来源顺序**（2026-12-01 确认）：
> ① 体检时网关 `/models` 自报了 `context_length / max_output_tokens` → 自动落库；
> ② 没自报 → 留空，由用户在界面上填（`context_window` / `max_output_tokens` 是接口的一等字段）；
> ③ 都没填 → 调用时用保守兜底 `DEFAULT_MAX_OUTPUT_TOKENS = 4096`，并在 UI 上提示「上限未知」。
> 绝不猜具体数字：拍错一个上下文长度会让分块与截断逻辑静默出错。
> `GET /api/providers/{id}/models` 把可用模型列表（含能识别到的上限）回给前端做下拉。
>
> **思考模式控制**（2026-12-01 实测 `deepseek-v4.1-flash`）：OpenAI 兼容层有**两套字段**——
> `{"thinking": {"type": "disabled"}}` 与 `{"reasoning_effort": "low|high|max"}`。
> 实测：默认 7.3s → `disabled` 3.2s，`reasoning_effort=high` 反而最慢（9.4s）。
> 但它是**混合思考**模型，`disabled` 只能把 reasoning token 从 161 压到 126，**到不了 0**，
> 所以界面与文档一律说「压低思考」，不说「关闭思考」。
> 结构化抽取（摘要 / 人物 / 场景）用 `disabled` + `json_mode` + `max_tokens ≥ 3000`；
> 问答回答用 `default` 或 `high`，按质量需要选。

```sql
providers(
  id, kind,                                        -- llm|embed|rerank|tts|image
  name, protocol, base_url,
  api_key_enc, model,
  extra_json,                                      -- 自定义 HTTP 适配器配置、音色表、默认参数
  pricing_json,                                    -- 计价
  capabilities_json,                               -- text_to_image|image_edit|reference_lock|clone
  cost_class,                                      -- free|paid|unknown：预算「仅保留免费」按它判断
  is_default, last_check_json, created_at
)

task_jobs(
  id, kind,                                        -- parse|chunk|embed|summary|book_summary|image|tts|bm25|vacuum|cleanup|book_delete
  book_id, ref_id, priority,                        -- 0 最高
  status,                                          -- queued|running|done|failed|canceled
  paused, paused_reason,                            -- 预算超限暂停：不删任务，领取时跳过
  progress, stage, detail,                         -- 0-100 + 当前阶段 + 人话（任务中心的进度条）
  attempts, max_attempts,
  payload_json, error, retryable,
  created_at, started_at, finished_at
)

budgets(                                           -- 日/周/月可同时存在，各自一条
  id, name, scope,                                 -- global|book
  book_id, period,                                 -- day|week|month（按 APP_TIMEZONE 切分）
  amount, currency,                                -- 0 = 不花钱（相当于全拦）
  on_exceed,                                       -- pause_paid_jobs|pause_kinds|free_only
  paused_kinds_json,                               -- pause_kinds 时停哪几类
  enabled, created_at
)

reading_progress(
  book_id PRIMARY KEY,
  chapter_id, seg_id, mode,                         -- text|audio
  audio_ms, updated_at
)

chats(
  id, book_id, title, mode, mem_mode, mem_size,
  retrieval_json,                                  -- 书灵召回强度：vector_k / bm25_k / rerank_n
  created_at
)                                                  -- mode: companion|analysis|global
messages(
  id, chat_id, role, content,
  citations_json, trace_json, tokens, created_at
)

usage_events(                                     -- 事后记账，成本面板的真相源
  id, book_id,                                    -- ON DELETE SET NULL：删书不删账单历史
  kind,                                           -- llm|embed|rerank|tts|image|upscale|clone
  action,                                         -- chat|summary|book_summary|embed|rerank|tts|tts_preview|image|upscale|voice_clone
  provider_id, model,                             -- 供应商与模型快照（供应商删了也要能看懂历史）
  qty, unit,                                      -- tokens|chars|images|requests
  unit_price,                                     -- 调用当时的单价快照（元 / 单位）
  cost, currency,                                 -- 金额（元）
  ref_type, ref_id,                               -- chapter|scene|utterance|message|voice
  note, created_at
)
```

### 3.5 向量检索方案（不用向量数据库）

**理由**：单本书 300 章 × 10 块 ≈ 3000 块，1024 维 float32 仅约 12 MB。在这个量级上，**ANN 索引纯属负担**——暴力余弦是精确解，且更快。

**但检索范围并不总是「一本书」。** 用户可能不记得是哪本书、直接问「哪本书里有个人叫韩立」。这不需要跨书扫向量，需要的是再加一层。

| 层 | 检索单元 | 规模 | 职责 |
|---|---|---|---|
| 书目层 | 一本书 = 1 个向量（书名 + 作者 + 全书梗概 + 主要人物 + 类型标签） | 100 本书 = 100 个向量 | 「不知道哪本」→ 候选 3–5 本 |
| 章节层 | 一章 = 1 个摘要 | 单本约 300 个 | 定位到若干章 |
| 段落层 | 一个块 = 1 个向量 | 单本约 3000 个 | 精确命中、引用原文 |

全局模式（不绑定书）的路由：

```
question
  → 书目层向量路由（语义，扫描 100 个向量，微秒级）   → 候选 A、C、F
  → 全库 BM25（关键词，倒排天然跨书，零额外成本）      → 候选 A、D
  → 合并候选书 → 在各候选书内加载块向量做段落层精检
```

BM25 这一路很关键：倒排表本就是全库共享的（一个 token 的 posting list 天然包含所有书的 chunk_id），所以「跨书关键词检索」不增加任何存储或查询成本，且对「记得名字、记不住情节」的提问比向量更准。

**内存约束的正确表述**：不是「永远只查一本书」，而是**任何一次检索只加载它需要的那一小部分向量**。

- 全局模式：100 个书级向量，约 0.4 MB；
- 书内模式：那一本的 3000 个块向量，约 12 MB；
- 两者都不需要把书架全量塞进内存。（50 本书全量常驻 = 15 万块 × 1024 维 × 4B ≈ 614 MB，那才需要 ANN + 量化。）

落地细节：

- 向量以 `BLOB`（float32 或 int8 量化）存 SQLite，随书一起。
- 检索时按 `book_id` 取出该书矩阵，`np.dot` 批量算余弦，取 top-k。
- 按 `book_id` 做 LRU 缓存（最多 2 本，约 25 MB），切书时重算。
- 全部收敛在 `VectorStore` 接口后：`upsert / search / delete_book / rebuild / search_books`。将来换 `sqlite-vec` 或 Qdrant 只改这一个实现。

这样「内存小」和「检索准」同时成立，且备份就是一个 `app.db` 文件。

**全局模式的已知弱点**：书级路由依赖书名/梗概，若提问命中的细节只存在于正文、梗概里没有，语义路会选错书。缓解是上面那第二路全库 BM25；若仍落空，向用户明示「未在你书架的梗中命中，以下是从正文关键词检索到的片段」，而不是硬答。

**M3 实测（2026-12-01，`qwen3.7-text-embedding-flash`）**：

| 项 | 数值 |
|---|---|
| 维度 | 1024 |
| 12 块（块均 432 字）向量化 | 497 ms / 3,413 tokens |
| 单次查询（含一次 embedding + 余弦） | 86–91 ms |
| 折算 | 约 3.7 万 tokens / 百万字 → 《三体》90 万字全量约 60 万 tokens |
| 质量抽查 | 「汪淼第一次见到那个便衣警察」→ 命中大史那段，score 0.6155；<br>问章内不存在的内容（红岸工程）→ 最高仅 0.2786，**低分本身就表示「这段不在本章」** |

实现：`services/indexing/vector_store.py`，向量 float32 存 BLOB、模长单独一列预存，
检索时按书加载矩阵做一次矩阵乘法（行已归一化，点积即余弦）；按 `book_id` LRU 缓存最多 2 本。

---

## 四、接口清单（M1 范围标注）

### 书架与内容（M1）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books` | 上传（multipart），返回 book + job_id |
| GET | `/api/books` | 书架列表（含状态、进度、插图数） |
| GET | `/api/books/{id}` | 详情 |
| DELETE | `/api/books/{id}` | 删书：返回 202 + `job_id`，后台任务级联清理，书架显示进度条 |
| GET | `/api/books/{id}/chapters` | 章节目录 |
| GET | `/api/books/{id}/chapters/{idx}` | 章节正文（段落数组 + 锚点） |
| PATCH | `/api/books/{id}/chapters` | 切章修正：改名 / 合并 / 拆分 |
| GET | `/api/books/{id}/progress` | 阅读/收听进度；`exists=false` 表示还没读过 |
| PUT | `/api/books/{id}/progress` | 更新进度；**只进不退**（见 §8.1） |
| POST | `/api/books/{id}/progress/mark` | 手动「读到这儿」；**允许倒退**，用于纠正「只是翻到某章」造成的虚高 |

### 索引与问答（M3）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{id}/index` | 入队索引（可按 `chapter_from` / `chapter_to` 限定范围；`with_summary=false` 只分块+向量化） |
| GET | `/api/books/{id}/index/status` | 进度与统计：章 / 块 / 向量 / 摘要 / 人物 + 任务分桶 |
| POST | `/api/chat` | 新建会话；`book_id` 可为空 = 全局模式（走三级路由）；含 `mode` |
| POST | `/api/chat/{id}/messages` | 提问，SSE 流式（trace + citations） |
| GET | `/api/chat/{id}/messages` | 历史 |
| PATCH | `/api/chat/{id}` | 切换 companion / analysis |

### 朗读（M2 / M5）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{id}/chapters/{idx}/speech` | 请求该章音频（返回 utterance 队列 + 就绪状态 + 每句音色） |
| GET | `/api/utterances/{id}/audio` | 取音频（支持 Range；mp3/wav 按 `audio_format` 回 content-type） |
| GET/POST | `/api/books/{id}/voices` | 音色档案列表 / 新建（不限数量，名字自定义） |
| PATCH/DELETE | `/api/voices/{id}` | 改名、改参数、绑定角色、删除 |
| POST | `/api/voices/{id}/clone` | 上传参考音频并克隆（千问 / MiniMax）；异步时返回 `deploying` |
| GET | `/api/voices/{id}/clone` | 查询克隆状态（千问审核轮询） |
| POST | `/api/voices/{id}/design` | 提示词设计音色（千问 / MiniMax），返回 voice_id + 预览音频 |
| POST | `/api/voices/{id}/preview` | 试听（**会计费**，返回本次金额与预算余量） |
| PATCH | `/api/characters/{id}` | 角色卡上绑定 `voice_profile_id`（沿用 M4 接口） |
| PATCH | `/api/utterances/{id}` | 手动纠正某句的说话人 / 音色 |
| POST | `/api/books/{id}/speech/prefetch` | 预生成：`scope=current\|next_n\|range\|all`；**>5 章必须带 `risk_ack`** |
| GET/PUT | `/api/tts/adapters` | 自定义 HTTP 适配器的配置（不含密钥） |
| POST | `/api/tts/adapters/test` | 用一句测试文本验证适配器（会计费） |

### 管理（M5）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/prompts` | 内置/自定义提示词列表（key、分类、版本、是否被改） |
| PUT | `/api/prompts/{key}` | 覆盖内容（保存为新版本） |
| POST | `/api/prompts/{key}/reset` | 恢复内置默认 |
| POST | `/api/prompts/{key}/test` | 用样章试跑（消耗 token，明确提示；只支持章节摘要） |
| GET | `/api/assets/overview` | 图片/音频总量、按书拆分、磁盘占用 |
| GET | `/api/assets/images` | 图片列表（按书过滤；含大小、是否当前生效） |
| POST | `/api/assets/images/delete` | 批量删图（数据库 + 磁盘，返回释放字节数） |
| GET | `/api/assets/audio` | 音频列表（按书过滤；含章节、时长、大小） |
| POST | `/api/assets/audio/delete` | 批量删音频（句子回到 pending） |
| GET | `/api/assets/orphans` | 孤儿扫描（文件在但没引用 / 有引用但文件没了） |
| POST | `/api/assets/orphans/delete` | 清理孤儿文件（删除前重新校验引用） |

### 图像（M4）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{id}/scenes/split` | 触发场景切分（入队）——**M4 未做**：场景来自 M3 摘要，不再重复切分 |
| GET | `/api/books/{id}/characters` | 角色库（导入前为空） |
| GET | `/api/books/{id}/characters/candidates` | 可导入候选（未入库 + 像人物；新索引按模型 type，存量按名字启发式） |
| POST | `/api/books/{id}/characters/import` | 把选中的候选导入角色库（重复导入无副作用） |
| PATCH | `/api/characters/{id}` | 改外貌 / seed / 锁定；锁定后改内容返回 409 |
| DELETE | `/api/characters/{id}` | 移出角色库（不删实体；锁定时 409） |
| POST | `/api/characters/{id}/reference` | 上传参考图（PNG/JPEG/WebP，≤8 MB） |
| DELETE | `/api/characters/{id}/reference` | 删除参考图 |
| GET | `/api/characters/{id}/reference` | 取参考图 |
| PATCH | `/api/scenes/{id}/cast` | 手动指定本幕出场角色（只能选库内角色）；`locked=false` 回到自动识别 |
| GET | `/api/books/{id}/chapters/{idx}/scenes` | 场景卡列表；另返回 `has_summary` / `scene_source`（llm/rule/none）/ `char_count`，让 UI 能说清「为什么没图」 |
| PATCH | `/api/scenes/{id}` | 改文案 / 提示词 / 风格 / seed（不动已生成的图） |
| POST | `/api/scenes/{id}/image` | 生成/重生成（按优先级入队，202）；body 可带 `aspect_ratio` / `upscale` |
| GET | `/api/scenes/{id}/image/file` | 取当前生效的那张图 |
| POST | `/api/books/{id}/images/prefetch` | 指定范围预生成：`scope=current_next\|range\|all` + 每章下限/上限 + `aspect_ratio` + `upscale` |
| GET | `/api/books/{id}/images/status` | 插图进度（pending/queued/generating/ready/failed） |
| GET | `/api/books/{id}/images/export` | 导出 zip（含 manifest.json） |

### 供应商与设置（M1 起）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST/PATCH/DELETE | `/api/providers` | 五类供应商 CRUD（密钥加密落库，接口只回打码值）；`cost_class`（free/paid/unknown）与 TTS `adapter`（自定义 HTTP 配置）是一等字段 |
| POST | `/api/providers/{id}/check` | 体检（延迟、模型列表、能力探测），结果存 `last_check_json` |
| GET | `/api/providers/{id}/models` | 模型列表 + 可识别到的能力上限，供前端下拉选择 |
| GET | `/api/capability` | **能力总览**：五类各自的可用/降级/未配置 |
| GET/PUT | `/api/settings` | 预生成默认范围、音频保留天数/当前章豁免/磁盘上限、音色风险确认 |
| POST | `/api/settings/cleanup` | 音频清理；`dry_run=true` 只预览不删（管理页默认先预览） |
| POST | `/api/cost/estimate` | **动态预估**：传入书的统计 + 当前开关组合，返回分项 / 合计 / 未计入项 / 预计耗时 |
| GET | `/api/usage` | 记账查询（按书 / 动作 / 时间；日周月聚合 + 预估 vs 实际） |
| GET/POST/PATCH/DELETE | `/api/budgets` | 预算策略 CRUD（日/周/月 × 全库/单本 × 三种超限动作） |
| GET | `/api/budgets/status` | 当前花费 / 余量 / 被暂停的任务数与种类 |
| POST | `/api/budgets/resume` | 一键恢复被预算暂停的任务 |
| GET | `/api/jobs` | 任务队列：`progress/stage/detail/ref_label/payload`；可按 `book_id` / `kind` / `ref_id` / `status` 过滤 |
| GET | `/api/jobs/{id}` | 单任务详情（书架删书进度、任务中心轮询） |
| POST | `/api/jobs/{id}/cancel` | 取消 |
| POST | `/api/jobs/{id}/retry` | 重新排队（失败/取消后人工重试） |
| POST | `/api/jobs/cleanup` | 批量删除终态任务：按 `ids` 或 `statuses`（done/failed/canceled）；运行中的绝不删 |
| GET | `/api/jobs/kinds` | 当前进程注册了哪些任务类型 |
| GET | `/api/jobs/books/{id}/summary` | 某本书的任务进度（入库进度可见） |

---

## 五、任务模型

- 一张 `task_jobs` 表，进程内两个池：

| 池 | 干什么 | 并发 |
|---|---|---|
| CPU 池（进程序列） | 解析、切章、分段、jieba/bigram 建倒排、IDF 重算 | `min(4, cpu_count)` |
| IO 池（协程） | embedding、摘要、重排、TTS、生图 | 8，且每类有限流 |

- 领取任务用带条件的 `UPDATE ... WHERE status='queued'` 保证原子性（沿用 RAG 项目）。
- 失败按指数退避重试，参数类错误（400/鉴权）不重试。
- 进程重启后重放 `running` 状态的孤儿任务。
- **优先级只有生图/朗读用**：`当前章=0`、`下一章=1`、`全书=2`；同优先级按入队时间。
- **进度**：处理器用 `report(session, job, progress, stage, detail)` 上报 0–100；`claim` 归零，
  完成时队列统一置 100。任务中心只看这三个字段，不猜。
- **删书**：`DELETE /api/books/{id}` 返回 202 + `job_id`，任务 `kind=book_delete` 的 `book_id` 为空、
  `ref_id` 指向书（否则会被级联删掉）；书架按 `job_id` 画进度条，完成后再刷新书架。

**M5 预算闸门（2026-12-01）**

- 队列新增 `paused` / `paused_reason`：预算超限时**不删除任务**，只标记；`claim()` 只领 `paused=0` 的任务。
- 两道闸：`enqueue` 时判一次（新任务直接带 `paused`），`claim` 前再判一次（长队列跑着跑着超限也能立刻停）。
- 判定按任务将要用到的供应商 `cost_class`（`summary→llm`、`embed→embed`、`image→image`、`tts→tts`；
  `chunk / bm25 / vacuum / cleanup` 纯本地，永远免费）。`unknown` 按付费处理。
- 同步请求（问答、试听、单张重画、克隆）在 service 里调 `budget.ensure_allowed()`，抛 `budget_exceeded`。
- 周期边界按 `APP_TIMEZONE`（默认 `Asia/Shanghai`）算自然日 / ISO 周 / 自然月；花费仍存 UTC。
- 恢复：用户点「恢复」或调高预算 → 清 `paused`；周期翻转时自动清一次（否则月初要手动点，很反人类）。
- **暂停必须可见**：`/api/budgets/status` 返回暂停任务数，前端顶栏常驻横幅。

**M3 落地（2026-12-01，`workers/queue.py`）**

| 规则 | 实现 |
|---|---|
| 单进程 | 队列就是几个 `asyncio` worker（默认 2 个），不跨进程抢任务；后端本身也必须单进程（AGENTS.md §2.1） |
| 抢占原子性 | 先按 `(priority, created_at, id)` 选候选，再 `UPDATE ... WHERE id=? AND status='queued'`，**只看影响行数**；被别的 worker 抢先就重来 |
| 幂等 | 同 `kind + ref_id` 已有 `queued/running/done` 的记录直接返回那条，不重复入队（避免同一章摘要被算两遍、烧两次钱） |
| 退避 | 可重试错误 → 状态改回 `queued`，该 worker 等 `backoff_base^attempts`（默认 2s→4s→8s，封顶 60s）后再领下一个；不可重试（鉴权、参数错）直接 `failed` |
| 孤儿 | `start()` 先把 `running` 全部改回 `queued`（`started_at` 清空） |
| 未知类型 | 入队时就拒绝并列出已注册类型，避免「排进去了永远不跑」 |

> 退避没有新增 `run_after` 列：单进程本地应用里，让那一个 worker 睡一会儿比加列 + 改文档更简单；
> 真要支持「定时几点跑」再上列不迟。

**并发调优（2026-12-01 实测后确定）**

先量了各阶段真实耗时（《三体》全量索引，72 章 / 2,142 块）：

| 任务 | 次数 | 单次中位 | 合计 |
|---|---|---|---|
| `chunk`（分块） | 72 | 0.0 s | **2.6 s** |
| `embed`（向量化） | 72 | 0.0 s | **12.6 s** |
| `summary`（章节摘要） | 10 | 16.3 s | **609.7 s** |
| `book_summary` | 1 | 43.8 s | 43.8 s |

**结论：瓶颈是「等 LLM」，不是 CPU。** 把分块改成多线程没有意义（它只占 0.4%）。

所以调的是并发：worker 从 2 提到 **6**（`APP_JOB_CONCURRENCY`），并按类型加信号量限流
（`summary` 3 / `embed` 6 / `chunk` 4 —— chunk 与进程池 worker 数对齐，多了只会在池里排队）。

| 场景 | 之前 | 之后 |
|---|---|---|
| 合成基准（30 个 0.2s 任务） | 3.49 s（并发 2） | **1.36 s（并发 6）**，2.6x |
| 真实 3 章摘要 | ≈ 72 s（串行） | **30.2 s**，2.4x |
| 推算 10 章摘要 | ≈ 610 s | ≈ 100 s |

顺带把 SQLite 切到 **WAL + busy_timeout=10s**：多个 worker 同时读写，默认 journal 模式很容易撞
`database is locked`。

**还能再快的地方**（不改代码）：摘要调用换**非思考模型**（`glm-5.3` / `mimo-v2.6-pro`），
单章从 20–30 s 降到 9 s 量级，输出 token 也少一半。

---

## 六、M1 交付清单（开工范围）

1. 项目骨架：uv + pyproject、FastAPI 入口、SQLite 建表与迁移、`.env`/`.env.example`/`.gitignore`/`data/`。
2. 上传与解析：5 种格式分派、编码识别（GBK/UTF-8）、SHA-256 去重、原文件落盘。
3. 切章三层降级 + 段落锚点 + 预览接口。
4. 切章修正：改名 / 合并 / 拆分。
5. 阅读器前端：目录、正文渲染、跳章、字号/主题、进度记忆，以及**双皮肤骨架（`data-skin` 切换 + `tokens.css`）**（不含朗读与插图）。
6. 任务队列与进度展示。
7. 供应商配置页 + `capability.py` 能力总览（此时只有"未配置"状态，但骨架必须真跑通）。
8. Docker compose + 单进程启动脚本。

**M1 验收**：五种格式各传一本，零 AI 配置下能完整读完一本书，切错的章节能手动修正，刷新后回到原位置。

> **M1 实际交付说明（2026-11-30）**：`task_jobs` 任务表与队列 UI **未在 M1 实现**，顺延到 M3。
> 原因：M1 的解析与切章是同步的（单本 100 万字实测数秒内完成），造一个只跑同步任务的队列表没有意义。
> 任务队列真正的用武之地是 M3 的批量向量化与 M4 的串行生图，届时再按 §5 的设计落地。
> 其余 M1 项均已交付并通过验证。

---

## 七、已拍板的小项（原「开工前仍需拍板」）

1. **量化档位**：默认 float32（一本书约 12 MB，无脑精确）；设置里可切 int8（约 3 MB），切换后该书的块向量需重建。
2. **阅读器渲染**：不整章一次性挂载。按段分组 + IntersectionObserver 分段挂载，保证 10 万字章节不卡。
3. **超长章**：不引入「节」这一层。章只作逻辑单位；单章超过 20000 字时在阅读器与索引时给「该章过长」提示，不强制切分。TTS 与生图按块批次处理，不依赖章的整体性。

---

## 八、播放进度与插图的实现约定

### 8.1 进度真相源：句子索引

- `utterances.idx` 是章内稳定序号；`reading_progress` 存 `(chapter_id, utterance_idx)`，**不存毫秒**。
- 播放中，高亮只由 `utterance_idx` 驱动；`audio.currentTime` 仅用于「句内进度条」与跳转定位。
- 拖动进度条：`target_ms` → 在该章 utterance 的**时长前缀和**上二分查找 → 得到目标 idx。
- 倍速：`playbackRate` 只改播放速率，不改 idx、不写库。
- 切章：先落库当前 idx，再加载下一章；若目标章音频未就绪，回落「阅读模式 + 待合成」提示，不假装在播。
- **因此每条 utterance 合成完必须写入 `duration_ms`**；缺失时按字符数估算并标 `estimated=true`，UI 上不隐藏这个标记。

**进度只进不退（2026-12-01 落地）**：`PUT /api/books/{id}/progress` 会忽略比当前记录更小的 `chapter_idx`。
理由：切章、朗读跳句、浏览器后退都会触发写入，一旦允许回退，一次误触就能把「已读到第 30 章」改回第 3 章，
陪读模式的剧透防线跟着失效。重读不倒退，只是不再往后记账。

**朗读音频按需合成（2026-12-01 修复）**：`POST /api/books/{id}/chapters/{idx}/speech` 只建句子表，
不阻塞合成；但 `UtteranceOut.audio_url` 在 `mode=edge` 时**始终**指向
`/api/utterances/{id}/audio`，即使 `ready=false`。前端点播放直接请求该地址，服务端现场合成并落盘。
旧实现只在 `audio_path` 存在时给 URL，前端拿不到 URL 就退回浏览器 `speechSynthesis`，
系统默认女声覆盖了 Edge 男声——试听正常、正文女声的根因。

**音频缓存跟音色走（2026-12-02 修复）**：缓存文件名是 `<idx>-<音色指纹>.<扩展名>`，
指纹由「供应商 + base_url + 模型 + 音色 ID + 语速/音调/音量」算 sha1 前 12 位
（`services/tts/voices.profile_signature`）。取音频时只有文件名的指纹与**当前解析出的音色**一致才算命中；
不一致（含旧的 `<idx>.mp3`）就先删旧文件再重合成。`audio_url` 同时带 `?v=<指纹>`，
换音色后 URL 变化，浏览器不会拿旧响应顶包。这样「换默认旁白 / 改音色 / 改模型」都不需要额外的失败队列，
也不会出现「切了 TTS 却还是上一个音色的声音」。

**预生成任务的重排与取消（2026-12-02）**：TTS 入队前先看这一章在当前音色下还缺不缺音频——
缺就 `force=True` 重排（否则队列的 `kind+ref_id` 幂等会把「已完成」直接挡回去，换音色后点预生成毫无反应）；
不缺就跳过并在响应里返回 `skipped`。跑动中的任务每句检查一次状态，取消后立即停，
任务收尾也不会把 `canceled` 覆盖成 `done`（否则界面显示成功，账单却已经花出去了）。

**预生成并发可调（2026-12-02）**：`SpeechPrefetchIn.concurrency`（1–6，默认 3）跟着任务写进
`payload_json`。执行时按「句」分批：批内每句各开一个 `SessionLocal` 会话合成、写自己的音频文件，
批间串行，进度按批上报，取消在批间生效。**每句仍是独立音频**，所以句级高亮、拖动跳句、逐句纠正
都不受影响；上游 429 限流时把并发调回 1–2。

**产出物按「书 → 章」分组（2026-12-02）**：`GET /api/assets/audio/summary` 只回章级汇总
（句子数 / 有音频数 / 当前音色就绪数 / 大小），展开某章再拉 `GET /api/assets/audio?chapter_id=`；
图片走 `GET /api/assets/images?offset=&limit=` 分页。列表项带 `current_voice`，
可以直接看出哪些音频是旧音色的、需要重合成。

**手动标记例外（2026-12-01 追加）**：`POST /api/books/{id}/progress/mark` 带 `force=True`，
允许把进度调回用户点击时的章与段。前端播放条上的「读到这儿」按钮调用它；自动进度仍只进不退。
判定逻辑：打开任意一章立即记该章；播放时当前句变化 2.5s 防抖再记章 + 句号；因此「翻到第 511 章看一眼」
也会被记成读到 511——这正是需要手动标记的原因。

**前后端的分工**：前端仍在 localStorage 存一份（刷新即恢复，不依赖网络），
后端这份是**权威**——打开书时取「本地与服务端的较大值」。服务端那份的唯一消费者是陪读模式的过滤，
M2 遗留的「进度只在前端」这条技术债到此关闭。

### 8.2 插图呈现：仅图片背景模式（2026-12-01 二次调整）

> 用户口径：**默认就是原来的背景，不出图**；只有打开「仅图片背景」才用插图当背景，
> 并把悬浮 UI 淡化。图片不跟白天/黑夜主题绑定，也不做任何放大/推拉动画。

- 阅读器容器内有一个 `SceneBackground` 层：`position: fixed`、铺满、`object-fit: cover`、
  `pointer-events: none`，默认 `opacity: 0`（完全不可见）。
- **仅图片背景**按钮打开后：显示「最近一个已触发的钩子（场景）」的图，顶栏与播放条降到
  `opacity: 0.16`（鼠标移入恢复 1）；关掉按钮立即回到正常背景。
- **钩子（场景）**决定换哪张图：当前可视段落进入某场景的 `seg_start` 之后，该场景成为当前图；
  下一个钩子到了就换图，新图未就绪时保持上一张，**不允许空窗/黑屏**。
- **背景蒙版强度可调**：`veil`（0–100）缩放蒙版不透明度；蒙版颜色随白天/黑夜主题变
  （白天=纸色，黑夜=暗色渐变），正文始终用当前主题。数值存 localStorage。
- 用户可随时关掉背景（同一个按钮），关掉不影响已生成图片与队列。
- 每章张数由用户设下限/上限（上限 0 = 关闭，1–4）：短章、可用场景不足、或上限为 0 时该章
  0 张，属正常状态而非失败（需求 §3.9）。
- 图还没生成好时显示**场景卡占位**（文案 + 「重新生成」），不出现黑屏/空窗；失败原因显示在卡片里，
  不弹窗、不阻塞阅读。
- 生图任务统一走 `kind="image"`，队列并发固定 1（`DEFAULT_KIND_LIMITS["image"] = 1`），
  与本地 TTS 共用 GPU 互斥。

### 8.3 画幅与超分（M4 落地）

- **画幅**由 `aspect_ratio` 决定，映射成 OpenAI 协议的 `size`：
  `16:9 → 960x540`、`3:2 → 960x640`、`1:1 → 960x960`、`2:3 → 640x960`（MOSS 长边 960 实测值）。
  云端服务会自己缩放，传 960 也不亏。
- **超分**不新增协议字段：本地 MOSS 用模型名 `-up` 后缀表示「生成后超分」，
  且 `size` 变成**目标尺寸**（如 `3840x2160`），服务内部按 1/4 生成再放大。
  供应商能力里的 `upscale` 从模型名（存在 `-up`）推断；没有就自动退回普通模型，不报错。
- 这两项写进 `task_jobs.payload_json`，worker 执行时读取；重画接口也接受同样的 body。
- 生图超时单独放宽到 **600 s 且只试一次**：本地 4 步约 50 s，50 步可达 5 分钟；
  超时重试只会让用户多等一倍（`providers/image.py::IMAGE_TIMEOUT`）。

### 8.4 书籍封面（2026-12-02 新增）

- **存储**：`data/images/<book_id>/cover-<随机>.<ext>`，`books.cover_path` 只存相对 `data/` 的路径。
  换封面（上传或生成）会删掉同一目录下的旧 `cover-*`，不留两份；删书时 `images/<book_id>/` 整目录清掉。
- **上传**：`POST /api/books/{id}/cover`（multipart）。按**文件头**认 PNG/JPG/WebP，不信 `content-type`；
  上限 8 MB。先写 `.part` 再改名，中途失败不留半张图。
- **生成**：`POST /api/books/{id}/cover/generate`（`description` 可选）。用当前默认图像模型，
  固定竖版 `2:3 → 640x960`；提示词 = 用户描述（不填则用书名/作者）+「no text / no lettering」后缀，
  避免模型把标题画成糊字。走 `budget.ensure_allowed`，成功后 `usage.record_image(ref_type="book")` 记账一次；
  失败不落半成品。同步返回（本地模型冷启可能 1–3 分钟），暂不入任务队列。
- **取图**：`GET /api/books/{id}/cover/file?v=<文件名随机串>`。版本号来自文件名，
  换封面 URL 就变，不需要额外清浏览器缓存；`BookOut.cover_url` 为空表示没有封面（前端用首字占位）。
- **孤儿扫描**：`books.cover_path` 计入「图片引用」，否则「清理孤儿」会把封面当垃圾删掉；
  文件丢了会作为坏引用单独报出来。

### 8.5 重复生成保护（2026-12-02）

同一样东西再生成一次就是再花一次钱。规则统一为「**默认只补缺失，重做要显式点头**」：

- **索引**（分块 / 向量 / 章节摘要 / 全书梗概）：`IndexRequest.force=False` 时按**内容**判断——
  已有块就不重新分块（重新分块会级联删向量，等于把向量化再来一遍）、已有摘要就不再调 LLM、
  已有全书梗概就不重写；只有缺口的章才排任务。`handle_chunk` / `handle_summary` /
  `handle_book_summary` 里再各自兜底检查一次，所以**任务历史被清理、队列重放、手动重试都不会重复计费**。
  用户勾「重做已完成的部分」= `force=True`，前端先弹「已有 N 块 / M 章摘要 / 全书梗概，费用会重新产生一次」的确认。
  关键词倒排是本地计算，只有这次真的动了分块才重建。
- **朗读**：音频缓存按音色指纹命中，预生成对「当前音色已就绪」的章返回 `skipped` 并跳过；
  弹窗里的金额按整章字数算是上限，实际不会为已就绪的句子重复计费。
- **插图**：预生成默认跳过 `ready` / 在队列里的场景；单张「重新生成」在已有图时先确认再调用模型。
- **试听**：云端音色已有试听文件时，重新试听先确认「会再合成一次并计费」；Edge / 浏览器音色免费，不打扰。

### 8.6 轻量摘要与梗概导入（2026-12-02）

摘要是一次「输入整章正文 + 输出结构化 JSON」的调用，钱主要花在输入与输出上，**没有可复用的前缀**：
system 提示虽然固定，但只占输入很小一部分，每章正文都不同，缓存基本命中不了；同一章默认只摘要一次，
也没有第二次调用去命中缓存。所以给了两个省钱的替代口径：

- **轻量版**（`summary_mode="lite"`）：换 `chapter_summary_lite` 提示词，只输出 `{"summary": ...}`，
  输出从约 2.9K tokens 降到约 0.5K（省约 80% 输出费）。代价是这些章没有新的角色卡与场景卡；
  已有 `entities_json` / `scenes_json` **保留不覆盖**，`scene_service.sync_chapter` 也不调用（否则会按空场景重建）。
  成本预估同步换成 `SUMMARY_TOKENS_OUT_LITE=500`，并在备注里写明「不产出人物/场景」。
- **导入梗概**（`POST /api/books/{id}/summaries/import`）：把外部免费模型生成的梗概贴进来，**零模型调用、零费用**。
  解析规则：带章号（`第12章` / `## 第12章` / `12.` / `[12]`，1 基）按目录编号落位；一个章号都没有时，
  按空行分段、从 `chapter_from` 顺序对应。范围三选一（单章 / 区间 / 全文），范围外条目计入 `out_of_range`。
  **「全文」= `chapter_to: null`，上界取这本书最后一章的索引**（不是起始章）。
  默认只补缺失，`overwrite=True` 才替换梗概（同样保留角色/场景增量）。写入行 `model="imported"`、`prompt_key="imported"`。
  可选 `refresh_book_summary`：导入后强制重算一次全书梗概（一次 LLM 调用），否则全局路由仍用旧梗概。
- **边界**：导入只补摘要层。章节层检索会把摘要命中的章选出来，但最终给模型的是**原文块**；
  所以这些章还需要分块 + 向量才能被问答引用。导入后接着点「开始 / 继续」即可，已有分块不会重做。

### 8.7 全量评审后的行为修正（2026-12-02）

用 `ocr`（Open Code Review）把整个仓库扫了一遍（184 文件 / 3.3 万行，589 条意见，报告在
`docs/ocr-review/`）。以下六处是已经确认并修掉的行为缺陷，口径在此固定，别再改回去：

| 位置 | 修正后的行为 | 测试 |
|---|---|---|
| 梗概导入的范围 | 「全文」= 上界取最后一章索引；此前 `chapter_to=None` 被当成 `= chapter_from`，只写第 1 章 | `test_import_summaries_all_scope_covers_whole_book` |
| 梗概导入的重复 | 同一批里多条指向同一章时，暂存行参与查重：不覆盖就跳过，不撞主键、不整批回滚；`imported` 按「实际写过的章数」计数 | `test_import_summaries_duplicate_chapter_in_one_batch_does_not_rollback` |
| 轻量 / 导入摘要的空场景 | `scenes_json="[]"` 表示「这次没产出场景」，不是「清空」：同步保留已有场景行与已出的图。**完整摘要**仍然按「少给就删尾部」处理 | `test_sync_chapter_keeps_scenes_for_sceneless_summaries` |
| 倒排重建 | BM25 入队不复用 `done` 任务；本轮动过分块、或倒排缺失 / 上次失败 / 被取消，都会重排。「开始 / 继续」可以修复坏掉的关键词检索 | `test_bm25_repair_when_previous_job_is_done_or_canceled` |
| 会话历史 | `list_messages` 取**最近** 200 条（倒序截断再翻回来），长会话不再只记得开头 | `test_list_messages_returns_latest_window` |
| 切书表单 | `SummaryImport` 按 `book.id` 加 `key`，A 书粘的梗概不会被提交到 B 书 | 前端 typecheck（组件级，无单测） |

### 8.8 并发竞态与事务顺序（2026-12-02，第二轮）

上一轮评审里占比最大的两类问题，不是零散 bug，是两种写法习惯。规则先立在这里，新代码照此写：

**前端：`composables/useLatest.ts`**
任何「`await` 之后还要改状态」的地方，先领一个序号，回来时确认自己还是最新的：

```ts
const latest = useLatest();
const token = latest.begin();
const data = await api.load(id);
if (!latest.isLatest(token)) return;   // 期间又发了新请求，这次结果作废
state.value = data;
```

已接入：`player`（`load` / `refreshSpeech`）、`Reader.loadChapter`、`ChatPanel`（会话列表 / 消息 / patch 回写）、
`ImageAssets`、`UsagePanel`、`ProviderForm.fetchModels`、`SceneBackground.swap`、`CoverDialog.removeCover`。

三条配套约定：

- **加载函数返回「是否真的落地」**：`Reader.loadChapter` 返回 `boolean`，自动连播据此决定要不要 `player.play()`，
  否则被手动跳转顶掉后会把旧章重新开播。
- **换章作废同章刷新，反向不成立**：`player.load()` 开始即 `refreshLatest.invalidate()`，在途的 `refreshSpeech` 结果不能盖住新章。
- **`finally` 里的复位要无条件**：`ProviderForm` 的 `loadingModels` 若跟着 token 走，抽屉一关就永久卡在「拉取中…」。
- **列表被顶掉要能被调用方感知**：`ChatPanel.loadChats` 返回 `boolean`，`ensureChat` / `removeChat` 据此收手，
  否则会拿旧书的列表开会话、甚至凭空建一个新会话。
- **离开页面要取消全局副作用**：`Reader` 卸载时既作废本地 token，也调 `player.cancelLoad()`，
  否则已发出的 `player.load()` 回来仍会改写全局播放器。

**后端：付费产物与它的下游一起提交**
摘要 / 梗概是花钱换来的，不能「文本已落库、下游没做完、重试却判定已完成」：

| 位置 | 修正 |
|---|---|
| 章节摘要 | 摘要行已提交但场景行缺失时，跳过路径用 `_repair_missing_scenes` 纯本地补齐（不再调模型），且只在这章一行场景都没有时补，避免覆盖手工改过的文案 |
| 全书梗概 | `book_summary` 与书级向量在同一次提交里落地；`report()` 会 commit，所以不能提前赋值 |
| 等待分块 | 等超时仍无分块时抛可重试错误，不再「假装做完了」 |
| 场景入队 | 先入队再改 `image_status="queued"`；入队失败不会把章永久卡在排队中 |
| 封面替换 | 先写新文件 → 提交新路径 → 再删旧文件（`_drop_stale`） |
| 素材删除 | 先提交数据库 → 再 unlink；先删文件会留下「库里有记录、磁盘上没有」。unlink 失败只记日志、且不计入 `freed_bytes` |
| 删书 | 删行 `flush` 后直接重算 df，与删书同一次提交；**失败必须 rollback**，否则书还在、状态却停在 `deleting`（调用方的 `_restore_status` 会找不到行） |
| 封面旧文件 | 只删「这次被替换掉的那一个」，不按 `cover-*` 通配——并发换封面时通配删除会把对方刚提交的新文件也删掉 |
| 场景状态回写 | 用条件 UPDATE（仅 `pending`/`failed` → `queued`），不直接赋值：worker 可能已经写入更晚的状态，无条件赋值会把它覆盖回「排队中」 |
| 梗概导入计数 | `imported` / `skipped_existing` 都按**章**去重计数，`unmatched` 按**条目**计数，三者不能互相推导 |

---

## 九、视觉系统：白天 / 黑夜两套外观

> 2026-12-01 晚：原「阅读=素笺 / 播放=银幕」的**「播放皮肤」概念取消**——它就是白天/黑夜切换。
> 插图背景与主题解耦：图片只由「钩子」和「仅图片背景」控制，见 §8.2。

方向不变：不是两套页面，是同一套组件配两套主题变量。

| | 白天 `skin-read` | 黑夜 `skin-play` |
|---|---|---|
| 参照样张 | `design/mockups/b-paper.html` | `design/mockups/c-screen.html` |
| 底色 | `#f2ece1` 纸色 + 纸纹 + 内阴影 | `#07080a` + **原「播放模式」的渐变底纹（常驻）**；仅图片背景时改铺插图 |
| 正文 | 宋体 19px / 2.02，首行缩进 2em，两端对齐 | 无衬线 17px / 1.95，窄栏 33em |
| 标题 | 楷体，居中，字距 .16em | 宋体，字距 .14em，金色眉题 |
| 强调色 | 靛 `#31485a` + 朱 `#a8412a`（当前句/印章） | 金 `#d6b072`（当前句/进度/波形） |
| 背景图 | 默认无；「仅图片背景」时铺满 + 纸色蒙版（强度可调） | 默认无；「仅图片背景」时铺满 + 暗色蒙版（强度可调） |
| 播放器 | 地脚书签带（纸色） | 悬浮玻璃胶囊 |

实现约定：

- 全部颜色、字号、行高、间距收敛在 `frontend/src/styles/tokens.css`，组件里禁止写死色值。
- 皮肤切换只改根节点上的 `data-skin="read|play"`，不做条件渲染分支。
- 切换用 300–500ms 交叉淡入；`prefers-reduced-motion` 下退化为直接切换。
- 字体：先用系统宋体/楷体（零体积）；正式版换 **霞鹜文楷 LXGW WenKai** + **思源宋体 Noto Serif SC**（OFL-1.1，可随项目分发并登记致谢）。

### 9.1 交互约定（2026-12-01 按可用性反馈确定）

| 场景 | 约定 | 为什么 |
|---|---|---|
| 书架删书 | 删除入口**平时不显示**；悬停卡片出现「⋯」，或直接**右键**呼出菜单（打开 / 删除…）；删除必须**二次确认**，且确认框**不预聚焦**确认按钮 | 书架是一眼扫过的地方，常驻的 `×` 手一抖就删掉一整本书。右键/悬停既不占版面，也不容易误触 |
| 翻章 | **顶栏常驻**「‹ 上一章 / 下一章 ›」（窄屏只留箭头）+ 章末保留一份 + 快捷键 `[` `]` | 章节动辄上千章（剑来 1221 章），翻页要滑到正文最底部是反人类操作 |
| 播放跟随 | 「歌词式」：当前句停在可视区正中，居中位置**扣掉 sticky 顶栏与 fixed 播放条**的高度；用户手动滚动（滚轮 / 触摸 / 方向键 / 翻页键）后**粘性暂停**——不自动恢复，必须点播放条上的「跟随」按钮或点章节名才回中；暂停状态记进 localStorage | `scrollIntoView({block:"center"})` 的「视口中心」正好压在播放条上；且「停手几秒自动回中」会在你正读到一段时把页面拽走，比不跟更烦人 |
| 连播 | 一章播完**自动进下一章并继续播**，默认开；播放条上有「连播」开关，状态记进 localStorage；自动进入下一章时从**第一句**开始 | 听长书时每章末尾都要手动点一下很打断。但这是偏好，所以做成开关而不是写死 |
| 播放键 | 句子表还没建好时**也不禁用**，点一下给出「正在准备」提示 | 之前把 `cursor` 误写成 `not-allowed`，鼠标一上去像「不能点」，其实能点 |
| 目录 | 顶部输入框**同时承担搜索与跳转**：输入标题片段即时过滤；输入纯数字按**章号**处理，回车直接跳转；列表**分批懒加载**（每批 200 条，滚到底自动续），不再截断或提示「还有 N 条未列出」；每次打开自动滚到当前章 | 剑来 1221 章、三体 72 章，全量列表只能靠滚，但一次渲染上千个 DOM 又太卡 |
| 减少动效 | 跟随与皮肤切换都尊重 `prefers-reduced-motion`，退化为直接跳转 | 前庭敏感用户 |
| 音色 >3 | 新建第 4 个「非 Edge 内置」音色档案时弹**普通确认**：说明性能开销与多供应商账单会叠加；勾「不再提醒」后写入 localStorage，之后不再弹 | 这是配置行为，不是每次花钱，反复打断很烦 |
| 预生成 >5 章 | 弹**强确认**（见 §9.2）：必须手打「我已知晓风险」才能点确认，且**没有「不再提醒」** | 一点就是几十上百章的钱，必须让手停下来 |

### 9.2 强确认组件（StrongConfirm）

用途：预生成范围 > 5 章、未来其他「一次操作可能产生大额账单」的入口。

| 项 | 规定 |
|---|---|
| 关闭方式 | 只有「取消」按钮。**点遮罩、按 ESC、右上角 × 都不生效**（关闭图标禁用） |
| 确认前提 | 输入框内容去空格后**精确等于**「我已知晓风险」，确认按钮才从 disabled 变可用 |
| 内容 | 必须列出：章数、预计字符数、将使用的供应商、单价与按当前单价估算的金额、当前预算余量 |
| 记忆 | **不记忆、不提供「不再提醒」**；每次触发都要重新输入 |
| 取消 | 取消后表单保持原样，不自动改成安全值（避免「帮你改小了但你不知道」） |
| 可访问性 | 输入框自动聚焦；`aria-modal`；确认按钮不预聚焦 |

实现位置：`components/StrongConfirm.vue`（通用），由 `VoicePanel.vue` / 预生成对话框复用。
