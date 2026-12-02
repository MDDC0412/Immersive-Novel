/** 产出物管理：总览、图片/音频列表、批量删除、孤儿扫描。 */

import type { components } from "./openapi";
import { getJson, postJson } from "./http";

export type AssetsOverview = components["schemas"]["AssetsOverviewOut"];
export type ImageAsset = components["schemas"]["ImageAssetOut"];
export type AudioAsset = components["schemas"]["AudioAssetOut"];
export type OrphanScan = components["schemas"]["OrphanScanOut"];
export type DeleteAssets = components["schemas"]["DeleteAssetsOut"];
export type ImageAssets = components["schemas"]["ImageAssetListOut"];
export type AudioAssets = components["schemas"]["AudioAssetListOut"];
export type AudioChapterGroup = components["schemas"]["AudioChapterGroupOut"];

function query(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === "" || value === false) continue;
    search.set(key, String(value));
  }
  return search.toString();
}

export const assetsApi = {
  overview: () => getJson<AssetsOverview>("/api/assets/overview"),

  /** 图片：按书筛选 + 只看当前生效 + 分页（offset/limit）。 */
  images: (params: { bookId?: number; onlyCurrent?: boolean; offset?: number; limit?: number } = {}) =>
    getJson<ImageAssets>(
      `/api/assets/images?${query({
        book_id: params.bookId,
        only_current: params.onlyCurrent,
        offset: params.offset ?? 0,
        limit: params.limit ?? 60,
      })}`,
    ),

  /** 音频分组：书 → 章，先看这一层再展开。 */
  audioSummary: (bookId?: number) =>
    getJson<AudioChapterGroup[]>(`/api/assets/audio/summary?${query({ book_id: bookId })}`),

  /** 某一章的句子音频（分页 + 文本搜索 + 只看待重合成）。 */
  audio: (
    chapterId: number,
    params: { keyword?: string; onlyStale?: boolean; offset?: number; limit?: number } = {},
  ) =>
    getJson<AudioAssets>(
      `/api/assets/audio?${query({
        chapter_id: chapterId,
        keyword: params.keyword,
        only_stale: params.onlyStale,
        offset: params.offset ?? 0,
        limit: params.limit ?? 60,
      })}`,
    ),

  deleteImages: (ids: number[]) =>
    postJson<DeleteAssets>("/api/assets/images/delete", { ids }),
  /** 删音频：给 ids 删选中的句子；给 chapterId 整章清空。 */
  deleteAudio: (payload: { ids?: number[]; chapterId?: number }) =>
    postJson<DeleteAssets>("/api/assets/audio/delete", {
      ids: payload.ids ?? [],
      chapter_id: payload.chapterId ?? null,
    }),
  orphans: () => getJson<OrphanScan>("/api/assets/orphans"),
  deleteOrphans: (paths: string[]) =>
    postJson<DeleteAssets>("/api/assets/orphans/delete", { paths }),
};
