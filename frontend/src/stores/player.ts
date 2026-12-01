import { defineStore } from "pinia";

import { booksApi, type ChapterSpeech, type Segment, type Utterance } from "@/api/books";

// 音频元素放在模块作用域：它不是响应式状态，也不该进 devtools
let audioEl: HTMLAudioElement | null = null;

/**
 * 播放器：全站唯一的状态源（AGENTS.md §5）。
 *
 * 进度以 `idx`（句索引）为准；音频时钟只驱动播放，不参与持久化。
 * mode=edge    服务端已合成音频；
 * mode=browser 服务端没有 TTS，用浏览器 speechSynthesis 逐句读。
 */
export const usePlayerStore = defineStore("player", {
  state: () => ({
    bookId: 0,
    chapterIdx: 0,
    speech: null as ChapterSpeech | null,
    idx: 0,
    playing: false,
    loading: false,
    error: "",
    rate: 1,
    /** 每播完一章 +1。界面据此决定要不要「无感」进下一章（开关由用户决定）。 */
    finishedSeq: 0,
  }),

  getters: {
    utterances: (state): Utterance[] => state.speech?.utterances ?? [],
    mode: (state): string => state.speech?.mode ?? "browser",
    current: (state): Utterance | null => state.speech?.utterances[state.idx] ?? null,
    total: (state): number => state.speech?.utterances.length ?? 0,
    /** 段落序号 → 该段的句子列表，渲染时按区间切 span */
    bySegment: (state): Map<number, Utterance[]> => {
      const map = new Map<number, Utterance[]>();
      for (const item of state.speech?.utterances ?? []) {
        const list = map.get(item.seg_idx) ?? [];
        list.push(item);
        map.set(item.seg_idx, list);
      }
      return map;
    },
  },

  actions: {
    /** 载入某章的句子表；失败时退化为「按段落朗读」。 */
    async load(
      bookId: number,
      chapterIdx: number,
      segments: Segment[],
      options: { reset?: boolean } = {},
    ) {
      this.stop();
      this.bookId = bookId;
      this.chapterIdx = chapterIdx;
      this.error = "";
      this.loading = true;
      try {
        this.speech = await booksApi.prepareSpeech(bookId, chapterIdx);
      } catch (err) {
        this.error = err instanceof Error ? err.message : "朗读加载失败";
        this.speech = {
          chapter_id: 0,
          mode: "browser",
          voice: "browser",
          utterances: segments.map((seg) => ({
            id: 0,
            idx: seg.idx,
            seg_idx: seg.idx,
            text: seg.text,
            kind: "narration",
            char_start: 0,
            char_end: seg.text.length,
            duration_ms: null,
            ready: false,
            audio_url: null,
          })),
        };
      } finally {
        this.loading = false;
      }

      // 自动连播进下一章时从第一句开始，别接着上一回的进度，否则会很莫名其妙
      if (options.reset) {
        this.idx = 0;
        return;
      }
      const key = `novel:utt:${bookId}:${chapterIdx}`;
      const saved = Number(localStorage.getItem(key) ?? "0");
      this.idx = Number.isFinite(saved) && saved < this.total ? saved : 0;
    },

    play() {
      if (!this.current) return;
      this.playing = true;
      if (this.mode === "edge" && this.current.audio_url) {
        void this.playAudio();
      } else {
        this.speakBrowser();
      }
    },

    pause() {
      this.playing = false;
      if (audioEl) audioEl.pause();
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    },

    stop() {
      this.playing = false;
      if (audioEl) {
        audioEl.pause();
        audioEl.src = "";
      }
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    },

    toggle() {
      if (this.playing) this.pause();
      else this.play();
    },

    seek(i: number) {
      if (i < 0 || i >= this.total) return;
      const wasPlaying = this.playing;
      this.stop();
      this.idx = i;
      this.persist();
      if (wasPlaying) this.play();
    },

    next() {
      if (this.idx + 1 < this.total) this.seek(this.idx + 1);
      else this.finishChapter();
    },

    /** 一章播完。界面监听 finishedSeq 决定要不要自动进下一章。 */
    finishChapter() {
      this.pause();
      this.finishedSeq += 1;
    },

    prev() {
      this.seek(this.idx - 1);
    },

    setRate(rate: number) {
      // 3x 是听书可用的上限：再快就只剩噪音了
      this.rate = Math.min(3, Math.max(0.5, rate));
      if (audioEl) audioEl.playbackRate = this.rate;
    },

    persist() {
      localStorage.setItem(`novel:utt:${this.bookId}:${this.chapterIdx}`, String(this.idx));
    },

    async playAudio() {
      const item = this.current;
      if (!item?.audio_url) {
        this.speakBrowser();
        return;
      }
      audioEl ??= new Audio();
      audioEl.src = item.audio_url;
      audioEl.playbackRate = this.rate;
      // 变速不变调：不开这个，3 倍速会变成花栗鼠
      audioEl.preservesPitch = true;
      (audioEl as HTMLAudioElement & { webkitPreservesPitch?: boolean }).webkitPreservesPitch = true;
      audioEl.onended = () => this.next();
      audioEl.onerror = () => this.speakBrowser();
      try {
        await audioEl.play();
      } catch {
        this.speakBrowser();
      }
    },

    /** 服务端没有 TTS 时的兜底：浏览器逐句朗读。 */
    speakBrowser() {
      const item = this.current;
      if (!item || !("speechSynthesis" in window)) {
        this.error = "当前浏览器不支持朗读，且服务端未配置 TTS";
        this.playing = false;
        return;
      }
      const utter = new SpeechSynthesisUtterance(item.text);
      utter.lang = "zh-CN";
      // 浏览器朗读的 rate 上限各家不同，统一钳到 3，超了只是更难听
      utter.rate = Math.min(3, this.rate);
      utter.onend = () => {
        if (this.playing) this.next();
      };
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(utter);
    },
  },
});
