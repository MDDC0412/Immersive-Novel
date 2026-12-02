/** 记账与预算：用量查询、策略 CRUD、超限状态与恢复。 */

import type { components } from "./openapi";
import { del, getJson, patchJson, postJson } from "./http";

export type UsageOut = components["schemas"]["UsageOut"];
export type UsageBucket = components["schemas"]["UsageBucket"];
export type Budget = components["schemas"]["BudgetOut"];
export type BudgetIn = components["schemas"]["BudgetIn"];
export type BudgetUpdate = components["schemas"]["BudgetUpdate"];
export type BudgetStatus = components["schemas"]["BudgetStatusOut"];
export type ApplyResult = components["schemas"]["ApplyResultOut"];

export interface UsageQuery {
  from?: string;
  to?: string;
  book_id?: number;
  group_by?: "action" | "kind" | "model";
}

export const usageApi = {
  summary: (params: UsageQuery = {}) => {
    const query = new URLSearchParams();
    if (params.from) query.set("from", params.from);
    if (params.to) query.set("to", params.to);
    if (params.book_id !== undefined) query.set("book_id", String(params.book_id));
    if (params.group_by) query.set("group_by", params.group_by);
    const suffix = query.toString();
    return getJson<UsageOut>(`/api/usage${suffix ? `?${suffix}` : ""}`);
  },

  budgets: () => getJson<Budget[]>("/api/budgets"),
  status: () => getJson<BudgetStatus>("/api/budgets/status"),
  create: (body: BudgetIn) => postJson<Budget>("/api/budgets", body),
  update: (id: number, body: BudgetUpdate) => patchJson<Budget>(`/api/budgets/${id}`, body),
  remove: (id: number) => del(`/api/budgets/${id}`),
  resume: () => postJson<ApplyResult>("/api/budgets/resume", {}),
};
