# 关键流程设计

> 时序图用 Mermaid 写，GitHub / VS Code / Typora 都能直接渲染。
> 相关：[架构设计](architecture.md) · [功能设计](features.md) · [数据模型](data-model.md)

---

## 1. 入库：上传 → 可读

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/books
    participant I as services/ingest
    participant DB as SQLite
    participant F as data/uploads

    U->>A: POST /api/books（文件）
    A->>A: 计算 SHA-256，查重
    alt 已存在
        A-->>U: 409 duplicate_book
    end
    A->>F: 落盘（UUID 命名）
    A->>I: dispatch(格式)
    I->>I: 切章（三层降级）→ 分段
    I->>DB: books / chapters / segments
    A-->>U: 201 书 + 章数
```

要点：**文件名不参与路径**；切章失败必须给出「为什么失败」而不是空书架。

---

## 2. 索引：分块 → 向量 → 摘要 → 倒排

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/indexing
    participant Q as workers/queue
    participant W as 任务处理器
    participant P as providers
    participant DB as SQLite

    U->>A: POST /api/books/{id}/index
    A->>Q: 入队 chunk / embed / (summary) / book_summary / bm25
    A-->>U: 202（返回任务列表）

    loop 每个任务，条件更新抢占
        Q->>W: claim() → status=running
        alt chunk
            W->>DB: 写入 chunks（级联删旧向量）
        else embed
            W->>W: 等分块齐（超时则重试，不假装完成）
            W->>P: /embeddings（批量）
            W->>DB: chunk_vectors（BLOB）
        else summary
            W->>P: /chat/completions（整章正文）
            W->>DB: chapter_summaries + entities
            W->>DB: scenes（从 scenes_json 落行）
        else bm25
            W->>W: 进程池分词（jieba + bigram）
            W->>DB: bm25_terms / stats → 重算 df
        end
        W-->>Q: report(progress, stage)
        Q->>DB: status=done / failed(退避)
    end
```

要点：
- `chunk` 会级联删掉对应向量 → 必须重新 `embed`；
- 倒排只在「动过分块 / 缺失 / 上次失败或被取消」时重建，避免空转；
- 摘要写入与场景同步**不是**一次原子操作，所以重试命中「已有摘要」时要补场景（纯本地，不调模型）。

---

## 3. 问答：检索 → 融合 → 生成（SSE）

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/chat
    participant R as services/retrieval
    participant V as vector_store
    participant B as bm25
    participant P as providers/llm

    U->>A: POST /api/chats/{id}/messages
    A-->>U: SSE started
    A->>R: 查询改写（可选）
    par 三路召回
        R->>V: 向量 top-k（按剧透边界过滤）
        R->>B: BM25 top-k（词级 + bigram）
        R->>A: 章节摘要命中 → 章集合
    end
    R->>R: RRF 融合 →（可选）Rerank 重排
    R-->>A: 命中块（含章/段引用）
    A-->>U: SSE steps（执行轨迹）
    A->>P: 组装提示词（记忆窗口 + 命中块）
    loop 流式
        P-->>A: token 增量
        A-->>U: SSE delta
    end
    A-->>U: SSE done（引用 / 降级说明）
```

要点：
- **没配 LLM** 时不报错：把检索到的文章列表 + 原文片段直接返回；
- **剧透边界**：陪读模式过滤 `chapter_idx > reading_progress`；没有进度按第 0 章；
- 引用带 `chapter_idx + seg_idx`，前端点击可跳到原文并高亮该段。

---

## 4. 朗读：句级合成 + 预取

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/speech
    participant T as services/tts
    participant P as providers/tts
    participant S as 浏览器 speechSynthesis

    U->>A: POST /books/{id}/chapters/{idx}/speech
    A->>T: 确保 utterances 存在（分段 → 切句）
    T->>T: 解析每句音色（手动 > 角色 > 旁白）
    alt 服务端 TTS 可用
        T-->>A: utterances（ready=false, audio_url 待生成）
        A-->>U: 句子表
        loop 按需 / 预取
            A->>P: /audio/speech
            A->>A: 落盘 data/audio/<book>/<utt>.mp3
            A-->>U: 可播放 URL
        end
    else 无 TTS
        T-->>A: mode=browser
        A-->>U: 句子表（mode=browser）
        U->>S: 逐句朗读
    end
```

要点：
- 换音色只重合成「音色变了的那几句」，不整章重来；
- 预取只对**后面几帧**且同一章内，跨章不预取（避免用户没往下读也烧钱）。

---

## 5. 插图：场景 → 排队 → 出图

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/images
    participant S as services/images
    participant Q as workers/queue
    participant P as providers/image

    U->>A: POST /api/images/prefetch（每章张数 / 画幅 / 超分）
    A->>S: 按阅读进度算优先级
    loop 每章
        S->>S: sync_chapter（摘要场景 / 规则场景）
        S->>Q: 入队 image（ref_id=scene.id）
        Q->>S: 抢占 → status=queued → generating
        S->>P: /images/generations（含参考图，若该档位需要）
        alt 成功
            S->>S: 落盘 data/images/<book>/chNNNN_sXX_<hash>.png
            S->>S: scene.image_status=ready
        else 失败
            S->>S: image_status=failed + 上游原因（占位卡）
        end
    end
    U->>A: GET /api/books/{id}/images/export
    A-->>U: zip
```

要点：
- 场景状态用**条件更新**回写（只允许 `pending/failed → queued`），避免覆盖 worker 更晚写入的状态；
- 失败不阻塞阅读，UI 明确显示未生成原因并可重试。

---

## 6. 删书：级联清理

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/books
    participant L as services/library
    participant Q as workers/queue
    participant DB as SQLite
    participant F as data/

    U->>A: DELETE /api/books/{id}
    A->>Q: 先取消该书的排队任务
    A->>L: delete_book(on_step=进度上报)
    L->>DB: delete(book) + flush（不提交）
    L->>L: vector_store.invalidate(book_id)
    L->>DB: 重算 bm25_dict.df → commit
    Note over L: 失败则 rollback，书还在、状态可恢复
    L->>F: 删 audio/<id>/、images/<id>/
    L->>F: 删 uploads/ 原文件（失败只记日志）
```

要点：**删除顺序 = 数据库先提交，文件后删**。反过来会出现「库里有记录、磁盘上没文件」。

---

## 7. 供应商配置与体检

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as api/providers
    participant P as providers/base
    participant DB as SQLite

    U->>A: POST /api/providers（明文 key）
    A->>A: Fernet 加密 → api_key_enc
    A->>DB: 落库（只存密文）
    A-->>U: 返回打码值（sk-…abcd）

    U->>A: POST /api/providers/{id}/check
    A->>P: 实调一次（最小请求）
    alt 可达
        P-->>A: 模型列表 / 能力上限（若有）
        A->>DB: last_check_json = ok
    else 失败
        P-->>A: 翻译成 AppError（鉴权/超时/不可用）
        A->>DB: last_check_json = 失败原因
    end
    A-->>U: 结果（永不回显密钥）
```

---

## 8. 梗概导入（零模型调用）

```mermaid
flowchart LR
    A[粘贴文本 / JSON] --> B{能解析出章号?}
    B -- 有章号 --> C[按目录编号落位]
    B -- 没有 --> D[按空行分段<br/>从起始章顺序对应]
    C --> E{范围内?}
    D --> E
    E -- 否 --> F[out_of_range + 1]
    E -- 是 --> G{该章已有摘要?}
    G -- 是且不覆盖 --> H[skipped_existing + 1]
    G -- 是且覆盖 --> I[只换梗概<br/>保留角色/场景增量]
    G -- 否 --> J[新建摘要行]
    I --> K[可选：强制重算全书梗概]
    J --> K
```

要点：范围三选一（单章 / 区间 / 全文），**「全文」的上界是最后一章**；
计数口径：`imported` / `skipped_existing` 按章，`unmatched` 按条目。
