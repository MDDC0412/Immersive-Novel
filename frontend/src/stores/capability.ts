import { defineStore } from "pinia";

import { booksApi, type Capability } from "@/api/books";

/**
 * 能力总览：全站唯一的「什么能用」来源。
 * 任何模块要显示降级状态，都读这里，不要各自判断。
 */
export const useCapabilityStore = defineStore("capability", {
  state: () => ({
    snapshot: null as Capability | null,
    loading: false,
    error: "" as string,
  }),
  getters: {
    formats: (state): string[] => state.snapshot?.parsing.formats ?? [],
    docReady: (state): boolean => state.snapshot?.parsing.doc_state === "ready",
    missingProviders: (state): string[] => {
      const providers = state.snapshot?.providers ?? {};
      return Object.entries(providers)
        .filter(([, value]) => value.state === "missing")
        .map(([key]) => key);
    },
  },
  actions: {
    async load() {
      this.loading = true;
      this.error = "";
      try {
        this.snapshot = await booksApi.capability();
      } catch (err) {
        this.error = err instanceof Error ? err.message : "能力检测失败";
      } finally {
        this.loading = false;
      }
    },
  },
});
