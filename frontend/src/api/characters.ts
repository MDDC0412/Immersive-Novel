/** 角色卡与每幕出场角色接口。类型来自 OpenAPI 生成物。 */

import type { components } from "./openapi";
import { del, getJson, patchJson, postForm, postJson } from "./http";

export type Character = components["schemas"]["CharacterOut"];
export type CharacterList = components["schemas"]["CharacterListOut"];
export type CharacterUpdate = components["schemas"]["CharacterUpdate"];
export type CastUpdate = components["schemas"]["CastUpdate"];
export type CastOut = components["schemas"]["CastOut"];

export const charactersApi = {
  /** 角色库（导入前为空）。 */
  list: (bookId: number) => getJson<CharacterList>(`/api/books/${bookId}/characters`),
  /** 可导入的候选：还没入库、看起来像人的实体。 */
  candidates: (bookId: number) =>
    getJson<CharacterList>(`/api/books/${bookId}/characters/candidates`),
  import: (bookId: number, entityIds: number[]) =>
    postJson<CharacterList>(`/api/books/${bookId}/characters/import`, {
      entity_ids: entityIds,
    }),
  update: (entityId: number, body: CharacterUpdate) =>
    patchJson<Character>(`/api/characters/${entityId}`, body),
  remove: (entityId: number) => del(`/api/characters/${entityId}`),
  uploadReference: (entityId: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return postForm<Character>(`/api/characters/${entityId}/reference`, form);
  },
  deleteReference: (entityId: number) =>
    del(`/api/characters/${entityId}/reference`),
  /** 手动指定某一幕的出场角色；locked=false 回到自动识别。 */
  setCast: (sceneId: number, body: CastUpdate) =>
    patchJson<CastOut>(`/api/scenes/${sceneId}/cast`, body),
};
