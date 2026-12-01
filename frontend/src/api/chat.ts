import type { components } from "./openapi";
import { del, getJson, patchJson, postJson, request } from "./http";

const BASE = import.meta.env.VITE_API_BASE ?? "";

export type Chat = components["schemas"]["ChatOut"];
export type ChatIn = components["schemas"]["ChatIn"];
export type Message = components["schemas"]["MessageOut"];
export type Citation = components["schemas"]["CitationOut"];
// 生成物里数组字段是可选的，取元素类型要先去掉 undefined
export type ChatStep = NonNullable<Message["steps"]>[number];
export type SearchResult = components["schemas"]["SearchResultOut"];
export type SearchHit = NonNullable<SearchResult["hits"]>[number];

/** SSE 里的一步轨迹与事件名。与后端 docs/01-design.md §3.1.8 一一对应。 */
export interface RetrievalMeta {
  count: number;
  mode?: string;
  chapter_limit: number | null;
  chapter_limit_text: string;
  reranked: boolean;
  chapter_layer: boolean;
  degraded: string[];
}

export interface DoneMeta {
  mode: "llm" | "fallback";
  degraded: string[];
  tokens_in?: number;
  tokens_out?: number;
  elapsed_ms?: number;
}

export interface StreamHandlers {
  onStarted?: (data: { chat_id: number; message_id: number }) => void;
  onStep?: (step: ChatStep) => void;
  onRetrieval?: (meta: RetrievalMeta) => void;
  onDelta?: (text: string) => void;
  onCitations?: (items: Citation[]) => void;
  onDone?: (meta: DoneMeta) => void;
}

/**
 * 读一条 SSE 流。
 *
 * 为什么不用 EventSource：它只支持 GET，也带不了 JSON 请求体。
 * 这里手工切 `\n\n` —— SSE 的帧分隔就这一个规则，没必要引库。
 */
export async function streamAsk(
  chatId: number,
  question: string,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(`${BASE}/api/chats/${chatId}/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ question }),
    signal,
  });
  if (!resp.ok || !resp.body) {
    const text = await resp.text().catch(() => "");
    throw new Error(text || `提问失败（HTTP ${resp.status}）`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const dispatch = (frame: string) => {
    let event = "";
    const dataLines: string[] = [];
    for (const line of frame.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (!event || !dataLines.length) return;
    let payload: unknown;
    try {
      payload = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    switch (event) {
      case "started":
        handlers.onStarted?.(payload as { chat_id: number; message_id: number });
        break;
      case "step":
        handlers.onStep?.(payload as ChatStep);
        break;
      case "retrieval":
        handlers.onRetrieval?.(payload as RetrievalMeta);
        break;
      case "delta":
        handlers.onDelta?.((payload as { text: string }).text);
        break;
      case "citations":
        handlers.onCitations?.((payload as { items: Citation[] }).items);
        break;
      case "done":
        handlers.onDone?.(payload as DoneMeta);
        break;
      default:
        break;
    }
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index = buffer.indexOf("\n\n");
    while (index >= 0) {
      dispatch(buffer.slice(0, index));
      buffer = buffer.slice(index + 2);
      index = buffer.indexOf("\n\n");
    }
  }
  if (buffer.trim()) dispatch(buffer);
}

export const chatApi = {
  /** 列会话：按书列，或 `globalOnly` 只要跨书对话（书架入口用它）。 */
  list: (params?: { bookId?: number | null; globalOnly?: boolean }) => {
    const query = new URLSearchParams();
    if (params?.bookId != null) query.set("book_id", String(params.bookId));
    if (params?.globalOnly) query.set("global_only", "true");
    const suffix = query.toString();
    return getJson<Chat[]>(`/api/chats${suffix ? `?${suffix}` : ""}`);
  },
  create: (body: Partial<ChatIn>) => postJson<Chat>("/api/chats", body),
  get: (id: number) => getJson<Chat>(`/api/chats/${id}`),
  patch: (id: number, body: Partial<ChatIn>) => patchJson<Chat>(`/api/chats/${id}`, body),
  remove: (id: number) => del(`/api/chats/${id}`),
  messages: (id: number) => getJson<Message[]>(`/api/chats/${id}/messages`),
  deleteMessage: (chatId: number, messageId: number) =>
    del(`/api/chats/${chatId}/messages/${messageId}`),
  ask: streamAsk,
  search: (body: {
    query: string;
    book_id?: number | null;
    mode?: "companion" | "analysis";
    chapter_idx_max?: number | null;
    k?: number;
  }) => postJson<SearchResult>("/api/search", body),
  health: () => request<void>("/api/health"),
};
