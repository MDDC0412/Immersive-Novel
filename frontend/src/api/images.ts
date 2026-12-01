/** 插图接口：场景卡、预生成、重画、导出。类型来自 OpenAPI 生成物。 */

import type { components } from "./openapi";
import { getJson, patchJson, postJson } from "./http";

export type SceneOut = components["schemas"]["SceneOut"];
export type SceneList = components["schemas"]["SceneListOut"];
export type SceneUpdate = components["schemas"]["SceneUpdate"];
export type ImageProvider = components["schemas"]["ImageProviderOut"];
export type ImageStatus = components["schemas"]["ImageStatusOut"];
export type PrefetchRequest = components["schemas"]["PrefetchRequest"];
export type PrefetchResult = components["schemas"]["PrefetchResult"];
export type RegenerateRequest = components["schemas"]["RegenerateRequest"];

export const imagesApi = {
  /** 某章的场景卡（后端会顺带把新摘要里的场景同步进来）。 */
  scenes: (bookId: number, chapterIdx: number) =>
    getJson<SceneList>(`/api/books/${bookId}/chapters/${chapterIdx}/scenes`),
  status: (bookId: number) => getJson<ImageStatus>(`/api/books/${bookId}/images/status`),
  prefetch: (bookId: number, body: PrefetchRequest) =>
    postJson<PrefetchResult>(`/api/books/${bookId}/images/prefetch`, body),
  regenerate: (sceneId: number, body: RegenerateRequest = { aspect_ratio: "16:9", upscale: true, tier: "auto" }) =>
    postJson<{ job_id: number; status: string; priority: number }>(
      `/api/scenes/${sceneId}/image`,
      body,
    ),
  updateScene: (sceneId: number, body: SceneUpdate) =>
    patchJson<SceneOut>(`/api/scenes/${sceneId}`, body),
  /** 导出是浏览器直接下载，不需要 fetch 包一层。 */
  exportUrl: (bookId: number) => `/api/books/${bookId}/images/export`,
};
