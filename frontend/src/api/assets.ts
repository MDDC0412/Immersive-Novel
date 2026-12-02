/** 产出物管理：总览、图片/音频列表、批量删除、孤儿扫描。 */

import type { components } from "./openapi";
import { getJson, postJson } from "./http";

export type AssetsOverview = components["schemas"]["AssetsOverviewOut"];
export type ImageAsset = components["schemas"]["ImageAssetOut"];
export type AudioAsset = components["schemas"]["AudioAssetOut"];
export type OrphanScan = components["schemas"]["OrphanScanOut"];
export type DeleteAssets = components["schemas"]["DeleteAssetsOut"];

export const assetsApi = {
  overview: () => getJson<AssetsOverview>("/api/assets/overview"),
  images: (bookId?: number, limit = 200) => {
    const query = new URLSearchParams({ limit: String(limit) });
    if (bookId !== undefined) query.set("book_id", String(bookId));
    return getJson<ImageAsset[]>(`/api/assets/images?${query.toString()}`);
  },
  audio: (bookId?: number, limit = 200) => {
    const query = new URLSearchParams({ limit: String(limit) });
    if (bookId !== undefined) query.set("book_id", String(bookId));
    return getJson<AudioAsset[]>(`/api/assets/audio?${query.toString()}`);
  },
  deleteImages: (ids: number[]) =>
    postJson<DeleteAssets>("/api/assets/images/delete", { ids }),
  deleteAudio: (ids: number[]) =>
    postJson<DeleteAssets>("/api/assets/audio/delete", { ids }),
  orphans: () => getJson<OrphanScan>("/api/assets/orphans"),
  deleteOrphans: (paths: string[]) =>
    postJson<DeleteAssets>("/api/assets/orphans/delete", { paths }),
};
