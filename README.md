# 沉浸式小说

一个**本地优先、能力可选、融合RAG能力**的阅读器：把一本小说变成可以**听**、可以**问**、可以**配图**的沉浸式阅读体验。

上传 → 结构化切章 → 阅读 / 逐句朗读 / 场景插图 / 基于原著的问答。全部数据留在本机。

> **设计原则**：每一层模型能力都是可选的。没配 LLM 就退化成检索列表，没配 TTS 就用浏览器朗读，
> 没配图像模型就只显示场景卡——**缺失时降级，而不是报错**。

---

## 目录

- [能做什么](#能做什么)
- [快速开始](#快速开始)
- [配置](#配置)
- [使用流程](#使用流程)
- [架构](#架构)
- [目录结构](#目录结构)
- [接口概览](#接口概览)
- [数据与备份](#数据与备份)
- [测试](#测试)
- [Docker 部署](#docker-部署)
- [已知限制](#已知限制)
- [常见问题](#常见问题)
- [致谢与许可](#致谢与许可)
- [许可证](#许可证)

---

## 能做什么

| 功能 | 说明 |
|---|---|
| **书架** | 上传 `.txt` / `.docx` / `.epub` / `.md`，按 SHA-256 去重，支持封面（上传或生成） |
| **阅读器** | 白天「素笺」/ 黑夜「银幕」两套视觉，全站同步；连续滚动、目录懒加载、章号直达 |
| **逐句朗读** | 句级 TTS 与服务端同步高亮；播放条可直接切「音色 / Edge-TTS / 浏览器朗读」，支持整章预生成、预取后 4 句、多音色（含克隆与音色设计） |
| **原著问答** | 三路召回（向量 / 关键词 / 章节摘要）+ RRF 融合 + 可选重排；SSE 流式输出，带执行轨迹与可跳转引用 |
| **不剧透** | 陪读模式按阅读进度过滤召回范围；没有进度时按第 0 章处理 |
| **场景插图** | 摘要顺带产出场景卡，按阅读进度排队生图；支持一致性档位、画幅、超分、打包导出 |
| **角色库** | 从摘要里挑角色入库，填外貌 / seed / 参考图，让同一角色在各章长得一样 |
| **成本与预算** | 调用前预估、调用后记账、按日 / 周 / 月设额度并在超限时暂停任务 |
| **任务中心** | 所有长任务可见、可取消、可重试，失败指数退避 |
| **资源管理** | 按数据库引用统计音频 / 图片，孤儿文件扫描与一键清理 |

---

## 快速开始

### 前置

| 项 | 要求 |
|---|---|
| Python | 3.12（推荐 conda 环境 `novel312`） |
| Node.js | ≥ 20（前端构建） |
| Git | ≥ 2.41 |

### 1. 后端

```powershell
conda create -n novel312 python=3.12 -y
conda activate novel312
pip install -r requirements-dev.txt   # 含运行与测试依赖

copy .env.example .env                # 按需填写；留空 = 该能力不可用
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

> ⚠️ **必须单进程**：SQLite 单写者 + 进程内向量缓存。不要加 `--workers N`，也不要同时起两个指向同一 `data/` 的进程。

### 2. 前端

```powershell
cd frontend
npm install
npm run dev                           # http://localhost:5173（/api 已代理到 8000）
```

### 3. 验证

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod http://127.0.0.1:8000/api/capability   # 看五类能力各自的状态
```

接口文档：<http://127.0.0.1:8000/api/docs>

---

## 配置

配置文件是**仓库根**的 `.env`（已被 gitignore，绝不提交）。留空表示该能力不可用，应用会降级。

| 变量 | 默认 | 说明 |
|---|---|---|
| `APP_ENV` | `dev` | 运行环境标识 |
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / `8000` | 监听地址 |
| `APP_DATA_DIR` | `data` | 数据目录；**相对路径按仓库根解析**，不按当前工作目录 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `APP_JOB_CONCURRENCY` | `6` | 后台任务并发（同类任务另有信号量限流） |
| `APP_ACCESS_PASSWORD_HASH` | 空 | 填了才启用访问口令；建议存 bcrypt 哈希，不要填明文 |
| `APP_SECRET_KEY` | 空 | HttpOnly cookie 的签名密钥 |
| `APP_PUBLIC_ORIGIN` | 空 | 对外访问地址（CORS 白名单）；留空仅本机 |
| `SEED_LLM_*` / `SEED_EMBED_*` / `SEED_RERANK_*` / `SEED_TTS_*` / `SEED_IMAGE_*` | 空 | 仅**首次启动**种子写入；之后以界面配置为准，改这里不会覆盖界面上的修改 |

供应商的地址、密钥、模型也可以全部在界面「模型供应商」里配置，密钥会加密存库，接口只返回打码值。

> `data/.secret.key` 是字段加密密钥，首次启动自动生成。**换掉它等于所有已存密钥作废**（需要重填）。

---

## 使用流程

1. **上传**一本书，自动切章分段；切得不对可以手工改章节标题或范围。
2. **配一个供应商**（可选）：LLM 用于摘要与问答，Embedding 用于语义检索，TTS 用于朗读，图像用于插图。
3. **入库**：点「开始 / 继续」把章节分块、向量化；想省钱可以先只跑关键词索引。
4. **读**：目录跳转、进度自动记录、可开启「自动连播」。
5. **问**：阅读器右侧问答栏，陪读模式只答你读过的部分；点引用可跳回原文。
6. **配图 / 听书**：场景面板按需或预生成插图；播放条逐句朗读并高亮。
7. **看账**：用量页按日 / 周 / 月看花费，设置预算后超限会自动暂停任务。

---

## 架构

```
浏览器（Vue 3 SPA）
      │ HTTP / SSE
单进程 FastAPI ── api → services → providers / db
      │            workers（任务队列 + CPU 进程池）
      │            core（错误 / 路径 / 加密 / 日志 / 时间）
      ├── SQLite（data/app.db）
      └── 文件系统（data/uploads、audio、images）
```

详细设计见 [`design/`](design/README.md)：

| 文档 | 内容 |
|---|---|
| [architecture.md](design/architecture.md) | 分层、运行时约束、检索与存储、降级矩阵 |
| [features.md](design/features.md) | 每个功能的设计与取舍 |
| [flows.md](design/flows.md) | 关键流程时序图 |
| [data-model.md](design/data-model.md) | 表结构与字段含义 |
| [decisions.md](design/decisions.md) | 关键决策记录（为什么不用向量库等） |

---

## 目录结构

```
backend/
  app/
    api/         路由层：校验 + 编排，不含业务逻辑
    services/    业务逻辑：ingest / indexing / retrieval / chat / tts / images / cost …
    providers/   出站 HTTP 唯一出口：llm / embed / rerank / tts / image
    workers/     任务队列（SQLite 条件更新抢占）+ CPU 进程池
    db/          模型、会话、迁移（migrations/NNNN_*.sql）
    core/        错误码、路径、日志、加密、时间
  tests/         pytest 用例
frontend/
  src/
    views/       页面：Shelf / Reader / Providers / Voices / Usage / Tasks / Manage
    components/  组件：播放器、问答、场景、音色、供应商、资源…
    composables/ useLatest（请求竞态）/ useTheme（昼夜）/ useAutoCenter
    stores/      player（唯一播放器状态）/ capability
    api/         请求封装 + OpenAPI 生成的类型（openapi.ts 禁止手改）
    styles/      tokens.css（颜色/字号/间距唯一来源）
design/          架构与设计文档（mockups/ 为早期视觉稿，不入仓库）
docs/            需求、验收与交接记录
data/            运行时数据（gitignore）
```

---

## 接口概览

所有接口挂在 `/api` 下，交互式文档在 `/api/docs`。按域分组：

| 分组 | 主要接口 |
|---|---|
| 书与章节 | `GET/POST /books`、`DELETE /books/{id}`、`GET /books/{id}/chapters[/{idx}]`、`PUT /books/{id}/chapters` |
| 封面 | `POST /books/{id}/cover`、`POST /books/{id}/cover/generate`、`DELETE /books/{id}/cover` |
| 入库与摘要 | `POST /books/{id}/index`、`GET /books/{id}/index/status`、`POST /books/{id}/summaries/import` |
| 检索问答 | `POST /search`、`POST /chats`、`POST /chats/{id}/messages`（SSE） |
| 朗读 | `POST /books/{id}/chapters/{idx}/speech`、`GET /utterances/{id}/audio`、`POST /books/{id}/speech/prefetch` |
| 插图 | `GET /books/{id}/chapters/{idx}/scenes`、`POST /images/prefetch`、`GET /books/{id}/images/export` |
| 角色 | `GET /books/{id}/characters/candidates`、`POST /books/{id}/characters/import` |
| 任务 | `GET /jobs`、`POST /jobs/{id}/cancel`、`POST /jobs/{id}/retry` |
| 成本 | `POST /cost/estimate`、`GET /usage`、`GET/PUT /budgets` |
| 配置 | `GET/POST /providers`、`POST /providers/{id}/check`、`GET/PUT /prompts`、`GET /capability` |
| 资源 | `GET /assets/overview`、`GET /assets/orphans`、`POST /assets/orphans/delete` |

错误统一返回：

```json
{ "error": { "code": "provider_auth_failed", "message": "…", "detail": null } }
```

前端按 `code` 分支，不解析提示文本。

---

## 数据与备份

```
data/
  app.db          SQLite 数据库（WAL）
  uploads/        上传原文件（UUID 命名）
  audio/          TTS 音频缓存
  images/         插图与封面
  .secret.key     Fernet 密钥（首次启动自生成）
```

- **备份**：停掉后端，整目录拷贝 `data/` 即可（`.secret.key` 必须一起拷，否则密钥字段解不开）。
- **恢复**：把 `data/` 放回原位置，启动后端会自动执行缺失的迁移。
- **清理**：资源管理页可做孤儿扫描；删书会级联清理记录、原文件、音频、图片与向量缓存。

---

## 测试

```powershell
conda activate novel312
cd backend
python -m pytest -q

# 代码规范（仓库根执行）
ruff check .
ruff format --check .

# 前端类型与构建
cd frontend
npm run typecheck
npm run build
```

覆盖重点：切章三层降级、分句（省略号 / 引号嵌套 / 破折号）、BM25 两套分词打分、RRF 融合与重排降级、
剧透过滤、成本预估、导入梗概的边界（全文范围 / 重复章号 / 冲突回滚）、事务顺序（先提交后删文件）。

---

## Docker 部署

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
# 访问 http://localhost:8080
```

容器里同样是**单进程** uvicorn；数据通过卷映射到 `./data`。

构建说明：

- 后端镜像的**构建上下文是仓库根**（`requirements.txt` 在根目录，Dockerfile 在 `backend/`），
  所以必须在仓库根执行上面的命令；根目录的 `.dockerignore` 已把前端、文档、`data/` 排除掉。
- 前端镜像用 **npm**（`package-lock.json`）构建，不依赖 pnpm。

> **口令哈希里的 `$` 要转义。** 用 bcrypt 生成的口令哈希形如 `$2b$12$xxxx...`，
> 而 docker compose 会把 `.env` 里的 `$xxx` 当成变量插值（表现为
> `The "xxx" variable is not set` 警告，且哈希被改坏导致口令永远不对）。
> 在 `.env` 里把每个 `$` 写成 `$$` 即可，例如 `APP_ACCESS_PASSWORD_HASH=$$2b$$12$$xxxx...`。

---

## 已知限制

| 项 | 说明 |
|---|---|
| `.doc`（Word 97-2003） | **不承诺支持**。Python 没有可靠的纯 Python 解析器；环境里有 LibreOffice 或 antiword 时会尽力转换，否则明确报错并提示另存为 `.docx` |
| 扫描版 PDF | 不支持（无 OCR），也不计划支持 |
| 进程内 Office 自动化 | 已移除。COM 转换会让解释器退出时崩溃，对单进程后端是致命风险 |
| 单用户 | 为本地单用户设计；多人使用需要先换成 PostgreSQL 并处理并发写 |
| 长会话 | 记忆窗口取最近 200 条消息；更早的对话不在上下文里 |

---

## 常见问题

**Q：不配任何模型能用吗？**
能。上传、切章、阅读、关键词检索都可用；语义检索、摘要、朗读、插图会降级或不可用，界面上会明确标注。

**Q：为什么必须单进程？**
SQLite 是单写者，向量缓存也在进程内。起第二个进程会同时写库、缓存互不可见，最终数据错乱。

**Q：密钥存在哪？安全吗？**
供应商密钥用 Fernet 加密后存数据库，接口只返回打码值，日志不出现明文。加密密钥是 `data/.secret.key`。

**Q：索引很慢 / 很贵怎么办？**
先只跑关键词索引（免费，纯 CPU）；摘要可以选「轻量版」（输出费省约 80%），或用「导入梗概」把外部生成的摘要贴进来（零调用）。

**Q：换机器怎么迁移？**
停后端 → 拷 `data/` 整个目录（含 `.secret.key`）→ 新机器装依赖后启动。

**Q：插图一直显示占位？**
看任务中心的失败原因：常见是图像供应商未配置、额度不足、或上游 5xx。修好后点重试即可。

---

## 致谢与许可

本项目优先使用**活跃维护的开源项目**。

| 组件 | 用途 | 许可证 | 项目地址 |
|---|---|---|---|
| FastAPI | Web 框架 | MIT | https://github.com/fastapi/fastapi |
| uvicorn | ASGI 服务器 | BSD-3-Clause | https://github.com/encode/uvicorn |
| SQLAlchemy | ORM | MIT | https://github.com/sqlalchemy/sqlalchemy |
| aiosqlite | SQLite 异步驱动 | MIT | https://github.com/omnilib/aiosqlite |
| Pydantic / pydantic-settings | 数据校验与配置 | MIT | https://github.com/pydantic/pydantic |
| httpx | 出站 HTTP 客户端（供应商统一出口） | BSD-3-Clause | https://github.com/encode/httpx |
| cryptography | Fernet 加密供应商密钥 | Apache-2.0 / BSD-3-Clause | https://github.com/pyca/cryptography |
| jieba | 中文分词 | MIT | https://github.com/fxsjy/jieba |
| bm25s | BM25 参考实现 | MIT | https://github.com/xhluca/bm25s |
| NumPy | 向量运算 | BSD-3-Clause | https://github.com/numpy/numpy |
| python-docx | `.docx` 解析 | MIT | https://github.com/python-openxml/python-docx |
| ebooklib | `.epub` 解析 | **AGPL-3.0-or-later** | https://github.com/aerkalov/ebooklib |
| markdown-it-py | Markdown 解析 | MIT | https://github.com/executablebooks/markdown-it-py |
| charset-normalizer | 编码识别（GBK 等） | MIT | https://github.com/jawah/charset_normalizer |
| edge-tts | 免费 TTS 兜底（朗读降级链最后一级） | **LGPL-3.0** | https://github.com/rany2/edge-tts |
| tzdata | Windows / slim 镜像的时区数据 | Apache-2.0 | https://github.com/python/tzdata |
| Vue | 前端框架 | MIT | https://github.com/vuejs/core |
| Vite | 构建工具 | MIT | https://github.com/vitejs/vite |
| Pinia | 状态管理 | MIT | https://github.com/vuejs/pinia |
| Element Plus | 组件库 | MIT | https://github.com/element-plus/element-plus |
| @element-plus/icons-vue | 界面图标 | MIT | https://github.com/element-plus/element-plus-icons |

字体（阅读器可选，需自行安装）：

| 字体 | 用途 | 许可证 | 项目地址 |
|---|---|---|---|
| 霞鹜文楷 LXGW WenKai | 阅读器标题/正文候选 | OFL-1.1 | https://github.com/lxgw/LxgwWenKai |
| 思源宋体 Noto Serif SC | 正文候选 | OFL-1.1 | https://github.com/notofonts/noto-cjk |

---

## 许可证

**AGPL-3.0-or-later。**

原因：`.epub` 解析依赖 `ebooklib`，其许可证为 AGPL-3.0，按 copyleft 规则本项目作为整体沿用同一许可证。
个人、非商用、开源使用不受额外限制；若你修改后分发，或将本项目部署为网络服务，需一并公开源码。
