/** 设置与音频清理。 */

import type { components } from "./openapi";
import { getJson, postJson, putJson } from "./http";

export type AppSettings = components["schemas"]["SettingsOut"];
export type SettingsUpdate = components["schemas"]["SettingsUpdate"];
export type CleanupResult = components["schemas"]["CleanupOut"];

export const settingsApi = {
  get: () => getJson<AppSettings>("/api/settings"),
  update: (body: SettingsUpdate) => putJson<AppSettings>("/api/settings", body),
  /** dryRun=true 只预览；管理页先预览，用户确认后再真删。 */
  cleanup: (dryRun = true) =>
    postJson<CleanupResult>(`/api/settings/cleanup?dry_run=${dryRun ? "true" : "false"}`, {}),
};
