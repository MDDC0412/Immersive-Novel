/** 提示词模板：列表、保存、恢复默认、样章试跑。 */

import type { components } from "./openapi";
import { getJson, postJson, putJson } from "./http";

export type Prompt = components["schemas"]["PromptOut"];
export type PromptTestIn = components["schemas"]["PromptTestIn"];
export type PromptTestOut = components["schemas"]["PromptTestOut"];

export const promptsApi = {
  list: () => getJson<Prompt[]>("/api/prompts"),
  save: (key: string, content: string) =>
    putJson<Prompt>(`/api/prompts/${key}`, { content }),
  reset: (key: string) => postJson<Prompt>(`/api/prompts/${key}/reset`, {}),
  /** 试跑会真的调 LLM，会计费。 */
  test: (key: string, body: PromptTestIn) =>
    postJson<PromptTestOut>(`/api/prompts/${key}/test`, body),
};
