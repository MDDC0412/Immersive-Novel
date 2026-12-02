import type { components } from "./openapi";
import { del, getJson, patchJson, postForm, postJson, putJson, request } from "./http";

// 类型全部来自后端 OpenAPI 生成，禁止手写契约（AGENTS.md §2.8）
export type Book = components["schemas"]["BookOut"];
export type ChapterSummary = components["schemas"]["ChapterSummary"];
export type ChapterDetail = components["schemas"]["ChapterDetail"];
export type Segment = components["schemas"]["SegmentOut"];
export type Capability = components["schemas"]["CapabilityOut"];
export type Utterance = components["schemas"]["UtteranceOut"];
export type ChapterSpeech = components["schemas"]["ChapterSpeech"];
export type ChapterSpeechStats = components["schemas"]["ChapterSpeechStats"];
export type IndexStatus = components["schemas"]["IndexStatusOut"];
export type IndexRequest = components["schemas"]["IndexRequest"];
export type IndexEnqueued = components["schemas"]["IndexEnqueued"];
export type JobList = components["schemas"]["JobListOut"];
// items 在生成物里是可选数组，这里取数组元素类型
export type Job = NonNullable<JobList["items"]>[number];
export type Progress = components["schemas"]["ProgressOut"];
export type ProgressIn = components["schemas"]["ProgressIn"];
export type BookDelete = components["schemas"]["BookDeleteOut"];
export type JobCleanup = components["schemas"]["JobCleanupOut"];
export type CoverGenerateIn = components["schemas"]["CoverGenerateIn"];
export type SummaryImportIn = components["schemas"]["SummaryImportIn"];
export type SummaryImportOut = components["schemas"]["SummaryImportOut"];

/** 朗读引擎：auto/cloud=按音色配置（云端计费）；edge=免费 Edge；browser=浏览器本机 */
export type SpeechEngine = "auto" | "browser" | "edge" | "cloud";
/** 朗读策略：读到「本章还有句子没预生成」时怎么办；inherit = 跟随全局设置 */
export type TtsPolicy = "inherit" | "ask" | "browser" | "edge" | "cloud";

export const booksApi = {
  list: () => getJson<Book[]>("/api/books"),
  get: (id: number) => getJson<Book>(`/api/books/${id}`),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return postForm<Book>("/api/books", form);
  },
  /** 删书现在是后台任务：返回 job_id，书架按它显示进度条。 */
  remove: (id: number) => del<BookDelete>(`/api/books/${id}`),
  chapters: (id: number) => getJson<ChapterSummary[]>(`/api/books/${id}/chapters`),
  chapter: (id: number, idx: number) =>
    getJson<ChapterDetail>(`/api/books/${id}/chapters/${idx}`),
  capability: () => getJson<Capability>("/api/capability"),
  prepareSpeech: (id: number, idx: number, engine?: SpeechEngine) =>
    request<ChapterSpeech>(
      `/api/books/${id}/chapters/${idx}/speech${engine ? `?engine=${engine}` : ""}`,
      { method: "POST" },
    ),
  /** 本书的朗读策略；inherit = 跟随全局设置。 */
  setTtsPolicy: (id: number, policy: TtsPolicy) =>
    patchJson<Book>(`/api/books/${id}/tts-policy`, { policy }),
  /** 每章「当前音色已合成句数 / 总句数」，目录用它加粗已预生成的章节。 */
  speechStats: (id: number) =>
    getJson<ChapterSpeechStats[]>(`/api/books/${id}/speech/stats`),

  // ---- 封面 ----
  uploadCover: (id: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return postForm<Book>(`/api/books/${id}/cover`, form);
  },
  /** 同步生成，可能等几十秒（本地模型首次冷启更久）；会走预算并记账。 */
  generateCover: (id: number, body: CoverGenerateIn) =>
    postJson<Book>(`/api/books/${id}/cover/generate`, body),
  deleteCover: (id: number) => del<Book>(`/api/books/${id}/cover`),

  // ---- 阅读进度 ----
  progress: (id: number) => getJson<Progress>(`/api/books/${id}/progress`),
  saveProgress: (id: number, body: ProgressIn) =>
    putJson<Progress>(`/api/books/${id}/progress`, body),
  /** 手动「读到这儿」：允许把进度调回真实位置（显式操作才允许倒退）。 */
  markProgress: (id: number, body: ProgressIn) =>
    postJson<Progress>(`/api/books/${id}/progress/mark`, body),

  // ---- 索引 ----
  indexStatus: (id: number) => getJson<IndexStatus>(`/api/books/${id}/index/status`),
  startIndex: (id: number, body: IndexRequest) =>
    postJson<IndexEnqueued>(`/api/books/${id}/index`, body),
  /** 导入外部生成好的章节梗概：不调模型、不计费。 */
  importSummaries: (id: number, body: SummaryImportIn) =>
    postJson<SummaryImportOut>(
      `/api/books/${id}/summaries/import`,
      body as unknown as Record<string, unknown>,
    ),
  jobs: (params: { book_id?: number; kind?: string; ref_id?: number; status?: string; limit?: number }) => {
    const query = new URLSearchParams();
    if (params.book_id !== undefined) query.set("book_id", String(params.book_id));
    if (params.kind) query.set("kind", params.kind);
    if (params.ref_id !== undefined) query.set("ref_id", String(params.ref_id));
    if (params.status) query.set("status", params.status);
    query.set("limit", String(params.limit ?? 50));
    return getJson<JobList>(`/api/jobs?${query.toString()}`);
  },
  job: (jobId: number) => getJson<Job>(`/api/jobs/${jobId}`),
  retryJob: (jobId: number) => postJson<Job>(`/api/jobs/${jobId}/retry`, {}),
  cancelJob: (jobId: number) => postJson<Job>(`/api/jobs/${jobId}/cancel`, {}),
  cleanupJobs: (body: { ids?: number[]; statuses?: string[]; book_id?: number }) =>
    postJson<JobCleanup>("/api/jobs/cleanup", body),
};
