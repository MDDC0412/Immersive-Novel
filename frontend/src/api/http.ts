const BASE = import.meta.env.VITE_API_BASE ?? "";

export class ApiError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly detail?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

interface ErrorEnvelope {
  error?: { code?: string; message?: string; detail?: unknown };
}

/** 统一出口：后端错误码原样上抛，UI 按 code 分支，不解析提示文本。 */
export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, init);
  if (resp.status === 204) {
    return undefined as T;
  }
  const text = await resp.text();
  const data: unknown = text ? JSON.parse(text) : null;
  if (!resp.ok) {
    const envelope = (data ?? {}) as ErrorEnvelope;
    const err = envelope.error ?? {};
    throw new ApiError(err.code ?? `http_${resp.status}`, err.message ?? "请求失败", err.detail);
  }
  return data as T;
}

export function getJson<T>(path: string): Promise<T> {
  return request<T>(path);
}

export function postForm<T>(path: string, form: FormData): Promise<T> {
  return request<T>(path, { method: "POST", body: form });
}

export function del(path: string): Promise<void> {
  return request<void>(path, { method: "DELETE" });
}
