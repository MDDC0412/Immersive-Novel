/** 角色卡与每幕出场角色接口。类型来自 OpenAPI 生成物。 */

import type { components } from "./openapi";
import { getJson, patchJson } from "./http";

export type Character = components["schemas"]["CharacterOut"];
export type CharacterList = components["schemas"]["CharacterListOut"];
export type CharacterUpdate = components["schemas"]["CharacterUpdate"];
export type CastUpdate = components["schemas"]["CastUpdate"];
export type CastOut = components["schemas"]["CastOut"];

export const charactersApi = {
  list: (bookId: number) => getJson<CharacterList>(`/api/books/${bookId}/characters`),
  update: (entityId: number, body: CharacterUpdate) =>
    patchJson<Character>(`/api/characters/${entityId}`, body),
  /** 手动指定某一幕的出场角色；locked=false 回到自动识别。 */
  setCast: (sceneId: number, body: CastUpdate) =>
    patchJson<CastOut>(`/api/scenes/${sceneId}/cast`, body),
};
