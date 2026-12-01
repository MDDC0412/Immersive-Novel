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
export type IndexStatus = components["schemas"]["IndexStatusOut"];
export type IndexRequest = components["schemas"]["IndexRequest"];
export type IndexEnqueued = components["schemas"]["IndexEnqueued"];
export type JobList = components["schemas"]["JobListOut"];
// items 在生成物里是可选数组，这里取数组元素类型
export type Job = NonNullable<JobList["items"]>[number];
export type Progress = components["schemas"]["ProgressOut"];
export type ProgressIn = components["schemas"]["ProgressIn"];

export const booksApi = {
  list: () => getJson<Book[]>("/api/books"),
  get: (id: number) => getJson<Book>(`/api/books/${id}`),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return postForm<Book>("/api/books", form);
  },
  remove: (id: number) => del(`/api/books/${id}`),
  chapters: (id: number) => getJson<ChapterSummary[]>(`/api/books/${id}/chapters`),
  chapter: (id: number, idx: number) =>
    getJson<ChapterDetail>(`/api/books/${id}/chapters/${idx}`),
  capability: () => getJson<Capability>("/api/capability"),
  prepareSpeech: (id: number, idx: number) =>
    request<ChapterSpeech>(`/api/books/${id}/chapters/${idx}/speech`, { method: "POST" }),

  // ---- 阅读进度 ----
  progress: (id: number) => getJson<Progress>(`/api/books/${id}/progress`),
  saveProgress: (id: number, body: ProgressIn) =>
    putJson<Progress>(`/api/books/${id}/progress`, body),

  // ---- 索引 ----
  indexStatus: (id: number) => getJson<IndexStatus>(`/api/books/${id}/index/status`),
  startIndex: (id: number, body: IndexRequest) =>
    postJson<IndexEnqueued>(`/api/books/${id}/index`, body),
  jobs: (params: { book_id?: number; status?: string; limit?: number }) => {
    const query = new URLSearchParams();
    if (params.book_id !== undefined) query.set("book_id", String(params.book_id));
    if (params.status) query.set("status", params.status);
    query.set("limit", String(params.limit ?? 50));
    return getJson<JobList>(`/api/jobs?${query.toString()}`);
  },
  retryJob: (jobId: number) => postJson<Job>(`/api/jobs/${jobId}/retry`, {}),
  cancelJob: (jobId: number) => postJson<Job>(`/api/jobs/${jobId}/cancel`, {}),
};
