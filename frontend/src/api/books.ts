import type { components } from "./openapi";
import { del, getJson, postForm, request } from "./http";

// 类型全部来自后端 OpenAPI 生成，禁止手写契约（AGENTS.md §2.8）
export type Book = components["schemas"]["BookOut"];
export type ChapterSummary = components["schemas"]["ChapterSummary"];
export type ChapterDetail = components["schemas"]["ChapterDetail"];
export type Segment = components["schemas"]["SegmentOut"];
export type Capability = components["schemas"]["CapabilityOut"];
export type Utterance = components["schemas"]["UtteranceOut"];
export type ChapterSpeech = components["schemas"]["ChapterSpeech"];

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
};
