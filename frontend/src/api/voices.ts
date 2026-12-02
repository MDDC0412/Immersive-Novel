/** 音色档案、克隆、试听、逐句纠正、朗读预生成。 */

import type { components } from "./openapi";
import { del, getJson, patchJson, postForm, postJson } from "./http";

export type Voice = components["schemas"]["VoiceOut"];
export type VoiceList = components["schemas"]["VoiceListOut"];
export type VoiceCreate = components["schemas"]["VoiceCreate"];
export type VoiceUpdate = components["schemas"]["VoiceUpdate"];
export type PreviewOut = components["schemas"]["PreviewOut"];
export type UtteranceOut = components["schemas"]["UtteranceOut"];
export type UtteranceUpdate = components["schemas"]["UtteranceUpdate"];
export type SpeechPrefetchIn = components["schemas"]["SpeechPrefetchIn"];
export type SpeechPrefetchOut = components["schemas"]["SpeechPrefetchOut"];
export type VoiceDesignIn = components["schemas"]["VoiceDesignIn"];

export const voicesApi = {
  list: (bookId: number) => getJson<VoiceList>(`/api/books/${bookId}/voices`),
  create: (bookId: number, body: VoiceCreate) =>
    postJson<Voice>(`/api/books/${bookId}/voices`, body),
  update: (voiceId: number, body: VoiceUpdate) =>
    patchJson<Voice>(`/api/voices/${voiceId}`, body),
  remove: (voiceId: number) => del(`/api/voices/${voiceId}`),

  /** 克隆：multipart（file + ref_text）。千问会返回 deploying，需要轮询 cloneStatus。 */
  clone: (voiceId: number, file: File, refText = "") => {
    const form = new FormData();
    form.append("file", file);
    form.append("ref_text", refText);
    return postForm<Voice>(`/api/voices/${voiceId}/clone`, form);
  },
  cloneStatus: (voiceId: number) => getJson<Voice>(`/api/voices/${voiceId}/clone`),

  /** 提示词设计音色（千问 / MiniMax）；返回带 preview_url 的档案。 */
  design: (voiceId: number, body: VoiceDesignIn) =>
    postJson<Voice>(`/api/voices/${voiceId}/design`, body),

  /** 试听会计费；返回值里带 cost，界面必须显示。 */
  preview: (voiceId: number, text = "") =>
    postJson<PreviewOut>(`/api/voices/${voiceId}/preview`, { text }),
  previewUrl: (voiceId: number) => `/api/voices/${voiceId}/preview/audio`,

  correctUtterance: (utteranceId: number, body: UtteranceUpdate) =>
    patchJson<UtteranceOut>(`/api/utterances/${utteranceId}`, body),

  /** 预生成朗读：超过 5 章必须带 riskAck。 */
  prefetch: (bookId: number, body: SpeechPrefetchIn) =>
    postJson<SpeechPrefetchOut>(`/api/books/${bookId}/speech/prefetch`, body),
};
