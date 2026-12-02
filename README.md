# 沉浸式小说

本地优先、能力可选的「读 + 听 + 看图 + 聊」一体应用。
上传小说 → 结构化切章 → 阅读 / 配音朗读 / 场景插图 / 基于原著的问答。

**每一层能力都可单独缺失，缺失时降级而不是报错。**

---

## 现在做到哪一步了

| 期 | 内容 | 状态 |
|---|---|---|
| — | 需求冻结、实现方案、开发规范、视觉方向 | ✅ 完成 |
| M1 | 骨架 + 书架 + 解析切章 + 阅读器 + 能力总览 + Docker | ✅ 完成 |
| M2 | TTS 播放器 + 句级高亮同步 | ✅ 完成 |
| M3 | 索引 + 三路召回 + 双层检索 + 双模式问答 | ✅ 完成 |
| M4 | 场景切分 + 生图预生成队列 + 插图播放 | ✅ 完成 |
| M5 | 记账与预算 + 多音色/克隆 + 预生成与缓存 + 提示词/产出物管理 | 🚧 进行中（前后端已完成，待本机验收） |

---

## 文档

| 文档 | 内容 |
|---|---|
| [docs/00-requirements.md](docs/00-requirements.md) | 要什么：定位、流程、已确认决策、降级矩阵、分期验收 |
| [docs/01-design.md](docs/01-design.md) | 怎么做：技术栈、目录、数据表、检索路由、接口、任务模型 |
| [AGENTS.md](AGENTS.md) | 开发规范：硬约束、分层职责、测试与 DoD |

视觉样张：`design/mockups/`（`index.html` 是总览页，三张可直接打开）

---

## 技术栈

Python 3.12（conda 环境 `novel312`）+ FastAPI + SQLAlchemy 2 async + SQLite
向量：SQLite BLOB + NumPy 精确检索（**不使用向量数据库**，理由见设计文档 §3.5）
全文：`bm25s` + jieba 词级 / 字符 bigram 两套分词器
前端：Vite + Vue 3 + TS + Element Plus + Pinia

---

## 快速开始

```powershell
# 1. 环境
conda create -n novel312 python=3.12 -y
conda activate novel312
pip install -r requirements-dev.txt

# 2. 配置
copy .env.example .env        # 按需填写，留空即该能力不可用

# 3. 后端（必须单进程）
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 4. 前端（另开一个终端）
cd frontend
pnpm install
pnpm dev                      # http://localhost:5173，/api 已代理到 8000

# 5. 验证
Invoke-RestMethod http://127.0.0.1:8000/api/health
```

接口文档：`http://127.0.0.1:8000/api/docs`

### Docker

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
# 访问 http://localhost:8080
```

数据落在 `./data`（数据库、上传原文件、后续的音频与图片）。

无论从仓库根还是从 `backend/` 启动，数据目录都固定在**仓库根**的 `data/`：
`APP_DATA_DIR` 的相对路径按仓库根解析，不按当前工作目录。
`data/.secret.key` 是数据库字段加密密钥，首次启动自动生成，**换掉它等于所有已存的供应商密钥作废**（需要重填）。
---

## 目录

```
backend/app/
  api/        路由层：只做校验与编排
  services/   业务逻辑（ingest / indexing / retrieval / chat / tts / image / cost）
  providers/  出站 HTTP 与协议适配（llm / embed / rerank / tts / image）
  workers/    任务队列、CPU 池、IO 池
  db/         模型、会话、迁移
  core/       错误、路径、日志、加密、时间
frontend/src/
  views/ components/ stores/ api/ router/ styles/
docs/         需求与设计
design/       视觉样张
data/         运行时数据（gitignore）
```

---

## 已知限制

| 项 | 说明 |
|---|---|
| `.doc`（Word 97-2003） | **不承诺支持**。Python 没有可靠的纯 Python 解析器；若环境里装了 LibreOffice 或 antiword，会尽力转换，否则明确报错并提示另存为 `.docx`。 |
| 扫描版 PDF | 不支持，也不计划支持（无 OCR）。 |
| 进程内 Office 自动化 | 已移除。COM 转换功能可用，但会让解释器在退出时崩溃，对单进程后端是致命风险。 |

---

## 致谢与许可

本项目优先使用**活跃维护的开源项目**；以下组件按 AGENTS.md §3.1 登记。

| 组件 | 用途 | 许可证 | 项目地址 |
|---|---|---|---|
| FastAPI | Web 框架 | MIT | https://github.com/fastapi/fastapi |
| uvicorn | ASGI 服务器 | BSD-3-Clause | https://github.com/encode/uvicorn |
| SQLAlchemy | ORM | MIT | https://github.com/sqlalchemy/sqlalchemy |
| aiosqlite | SQLite 异步驱动 | MIT | https://github.com/omnilib/aiosqlite |
| Pydantic | 数据校验 | MIT | https://github.com/pydantic/pydantic |
| pydantic-settings | 配置加载 | MIT | https://github.com/pydantic/pydantic-settings |
| httpx | 出站 HTTP 客户端（供应商统一出口） | BSD-3-Clause | https://github.com/encode/httpx |
| cryptography | Fernet 加密供应商密钥 | Apache-2.0 / BSD-3-Clause | https://github.com/pyca/cryptography |
| jieba | 中文分词 | MIT | https://github.com/fxsjy/jieba |
| bm25s | BM25 检索 | MIT | https://github.com/xhluca/bm25s |
| NumPy | 向量运算 | BSD-3-Clause | https://github.com/numpy/numpy |
| python-docx | .docx 解析 | MIT | https://github.com/python-openxml/python-docx |
| ebooklib | .epub 解析 | **AGPL-3.0-or-later** | https://github.com/aerkalov/ebooklib |
| markdown-it-py | Markdown 解析 | MIT | https://github.com/executablebooks/markdown-it-py |
| charset-normalizer | 编码识别 | MIT | https://github.com/jawah/charset_normalizer |
| edge-tts | 免费 TTS 兜底（朗读降级链最后一级） | **LGPL-3.0** | https://github.com/rany2/edge-tts |
| tzdata | Windows / slim 镜像的时区数据（预算周期按本地自然日切分） | Apache-2.0 | https://github.com/python/tzdata |
| Vue | 前端框架 | MIT | https://github.com/vuejs/core |
| Vite | 构建工具 | MIT | https://github.com/vitejs/vite |
| Pinia | 状态管理 | MIT | https://github.com/vuejs/pinia |
| Element Plus | 组件库 | MIT | https://github.com/element-plus/element-plus |
| @element-plus/icons-vue | 界面图标（线性图标集） | MIT | https://github.com/element-plus/element-plus-icons |

字体（拟采用，待最终确认）：

| 字体 | 用途 | 许可证 | 项目地址 |
|---|---|---|---|
| 霞鹜文楷 LXGW WenKai | 阅读器标题/正文候选 | OFL-1.1 | https://github.com/lxgw/LxgwWenKai |
| 思源宋体 Noto Serif SC | 正文候选 | OFL-1.1 | https://github.com/notofonts/noto-cjk |

---

## 许可

**AGPL-3.0-or-later。**

原因：`.epub` 解析依赖 `ebooklib`，其许可证为 AGPL-3.0。按 copyleft 规则，本项目作为整体沿用同一许可证。
非商用、开源使用不受任何额外限制；若你修改后分发、或将本项目部署为网络服务，需一并公开源码。
