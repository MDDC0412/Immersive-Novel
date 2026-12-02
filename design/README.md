# 设计文档索引

> 这套文档描述**当前代码**是怎么组织的、为什么这么组织。改动代码后请顺手更新对应章节。
> 需求与验收口径在 [`../docs/00-requirements.md`](../docs/00-requirements.md)，
> 开发规范在 [`../AGENTS.md`](../AGENTS.md)。

| 文档 | 回答什么问题 |
|---|---|
| [architecture.md](architecture.md) | 系统长什么样：分层、运行时约束、检索与存储、前端结构、降级矩阵、启动顺序 |
| [features.md](features.md) | 每个功能解决什么、怎么做的、取舍在哪 |
| [flows.md](flows.md) | 关键流程的时序：入库、索引、问答、朗读、插图、删书、供应商体检、梗概导入 |
| [data-model.md](data-model.md) | 有哪些表、表之间什么关系、每个关键字段什么含义 |
| [decisions.md](decisions.md) | 为什么不用向量库 / 为什么自写 BM25 / 为什么单进程……以及什么时候该推翻 |

也可以直接打开 [index.html](index.html)（可视化导航页，离线可看）。

---

## 一分钟版本

- **一个进程**：FastAPI + SQLite，前端是 Vue 3 SPA。
- **五类模型能力全部可选**，缺哪类就降级哪类，界面上永远看得到当前状态。
- **检索**：向量（NumPy 精确）+ BM25（jieba / bigram 两路）+ 章节摘要，三路 RRF 融合，可选重排。
- **问答**：SSE 流式，带执行轨迹与可跳转的原文引用；陪读模式按阅读进度做剧透过滤。
- **朗读**：句级 TTS，两路降级（服务端 → 浏览器），支持预取与整章预生成。
- **插图**：摘要顺带产出场景 → 场景落表 → 生图任务队列 → 阅读器背景/场景卡。
- **一切长任务**走 SQLite 任务队列：可见、可取消、可重试、受预算闸门约束。

## 目录

```
backend/app/
  api/        路由：校验 + 编排
  services/   业务逻辑（按域分包）
  providers/  出站 HTTP 唯一出口
  workers/    任务队列 + CPU 进程池
  db/         模型 / 会话 / 迁移
  core/       错误 / 路径 / 日志 / 加密 / 时间
frontend/src/
  views/ components/ stores/ composables/ api/ styles/
design/       本文档（mockups/ 是早期视觉稿，不进仓库）
docs/         需求、验收、交接记录
```
