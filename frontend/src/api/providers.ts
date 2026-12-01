import type { components } from "./openapi";
import { del, getJson, postJson, request } from "./http";

export type Provider = components["schemas"]["ProviderOut"];
export type ProviderIn = components["schemas"]["ProviderIn"];
export type ProviderUpdate = components["schemas"]["ProviderUpdate"];
export type ProviderCheck = components["schemas"]["ProviderCheck"];
export type ModelList = components["schemas"]["ModelListOut"];

export const providersApi = {
  list: () => getJson<Provider[]>("/api/providers"),
  create: (body: ProviderIn) => postJson<Provider>("/api/providers", body),
  update: (id: number, body: ProviderUpdate) =>
    request<Provider>(`/api/providers/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  remove: (id: number) => del(`/api/providers/${id}`),
  /** 体检：真打一次上游，结果落 last_check */
  check: (id: number) => postJson<Provider>(`/api/providers/${id}/check`, {}),
  /** 拉模型列表给下拉用；limits_detected=false 表示网关没自报能力上限，要人填 */
  models: (id: number) => getJson<ModelList>(`/api/providers/${id}/models`),
};
