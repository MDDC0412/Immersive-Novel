import { defineStore } from "pinia";

import { booksApi, type ChapterSpeech, type Segment, type SpeechEngine, type Utterance } from "@/api/books";
import { useLatest } from "@/composables/useLatest";

// 音频元素放在模块作用域：它不是响应式状态，也不该进 devtools
let audioEl: HTMLAudioElement | null = null;

// 句子音频预取：播当前句时并行把后面 4 句合成好，避免每句都等 1–2 秒。
// 用 blob URL 而不是只靠 HTTP 缓存，切句时可以直接换 src，不用再请求。
const audioCache = new Map<number, string>();
const audioFetching = new Set<number>();
const LOOKAHEAD = 4;
let cacheEpoch = 0;

// 章节加载的竞态：连点两章 / 自动连播赶上手动跳转时，先发的请求可能后到。
// 只让最后一次的结果落地，否则正文与句子表会停在旧章。
// 两个入口各管一摊：`load`（换章）会作废在途的 `refreshSpeech`（同章刷新），反过来不成立。
const loadLatest = useLatest();
const refreshLatest = useLatest();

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
    /** 正在等服务端合成当前句（首次播放/换音色后会有几秒） */
    buffering: false,
    error: "",
    rate: 1,
    /** 每播完一章 +1。界面据此决定要不要「无感」进下一章（开关由用户决定）。 */
    finishedSeq: 0,
    /** 本章用的朗读引擎：auto/cloud 走配置音色（计费），edge/browser 是免费降级。 */
    engine: "auto" as SpeechEngine,
    /**
     * **当前这批句子表实际是用哪个引擎加载的**。
     * 与 `engine` 分开：`engine` 是本次请求的意图，可能被并发请求改写；
     * 刷新句子表必须沿用「这批数据是怎么来的」，否则会把免费档位刷回云端。
     */
    speechEngine: "auto" as SpeechEngine,
    /**
     * 本章是否已获得「云端按需合成」的许可。
     * 只有播放前的确认闸门放行后才会置为 true；换章自动复位。
     * 这是一道**硬闸**：任何路径想直接拿云端音频，先过它。
     */
    cloudAllowed: false,
    /**
     * 播放档位：voice = 用句子表里的音频；browser = 本机朗读。
     * 浏览器 ↔ 音色之间切换**只改这个标记**，不重载句子表——
     * 重载请求一旦被并发顶掉，就会出现「切了不生效、刷新才好」。
     */
    playbackMode: "voice" as "voice" | "browser",
  }),

  getters: {
    utterances: (state): Utterance[] => state.speech?.utterances ?? [],
    mode: (state): string => state.speech?.mode ?? "browser",
    current: (state): Utterance | null => state.speech?.utterances[state.idx] ?? null,
    total: (state): number => state.speech?.utterances.length ?? 0,
    /** 当前章有多少句已经用当前音色合成好（预生成完成度，界面直接显示）。 */
    readyCount: (state): number =>
      (state.speech?.utterances ?? []).filter((item) => item.ready).length,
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
      options: { reset?: boolean; engine?: SpeechEngine } = {},
    ) {
      this.stop();
      this.bookId = bookId;
      this.chapterIdx = chapterIdx;
      this.error = "";
      this.buffering = false;
      this.clearAudioCache();
      this.loading = true;
      // 新的一章重新要许可：没确认过就不许云端合成
      this.cloudAllowed = false;
      // 换章了：同章刷新的在途结果已经没意义，先作废掉
      refreshLatest.invalidate();
      this.engine = options.engine ?? "auto";
      const token = loadLatest.begin();
      const engine: SpeechEngine = options.engine ?? "auto";
      this.engine = engine;
      try {
        const speech = await booksApi.prepareSpeech(bookId, chapterIdx, engine);
        // 双保险：序号最新，且落地时这一章仍是本次请求的那一章
        if (
          !loadLatest.isLatest(token) ||
          this.bookId !== bookId ||
          this.chapterIdx !== chapterIdx
        ) {
          return;
        }
        this.speech = speech;
        this.speechEngine = engine;
        // 一句都没合成又没授权时，实际就是浏览器在发声——档位也要如实显示成浏览器，
        // 否则下拉停在「音色名」上，用户再点它不会触发 change，看起来就是「切了没反应」。
        const anyReady = speech.utterances.some((u) => u.ready);
        this.playbackMode = engine === "browser" || (engine === "auto" && !anyReady)
          ? "browser"
          : "voice";
      } catch (err) {
        if (!loadLatest.isLatest(token)) return;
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
            speaker_id: null,
            speaker_name: "",
            voice_profile_id: null,
            voice_name: "",
            engine: "browser",
            browser_voice: "",
          })),
          pending_count: 0,
          pending_chars: 0,
        };
        this.speechEngine = "browser";
        this.playbackMode = "browser";
      } finally {
        // 只有仍是最新的那次请求才允许动 loading：
        // 被顶掉的一方复位会把最新请求的加载态提前抹掉。
        if (loadLatest.isLatest(token)) this.loading = false;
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

    /** 清掉预取缓存（换章 / 离开阅读器）。 */
    clearAudioCache() {
      cacheEpoch += 1;
      for (const url of audioCache.values()) URL.revokeObjectURL(url);
      audioCache.clear();
      audioFetching.clear();
    },

    /** 只换句子表，不动进度与播放：预生成完成后刷新 ready/audio_url，界面马上更新。 */
    async refreshSpeech() {
      const bookId = this.bookId;
      const chapterIdx = this.chapterIdx;
      if (!bookId) return;
      const token = refreshLatest.begin();
      try {
        const speech = await booksApi.prepareSpeech(bookId, chapterIdx, this.speechEngine);
        // 刷新期间可能已经换书 / 换章，旧章节的句子表不能盖上来。
        // 注意：`load()` 与这里是两个并发入口，`load` 开始时会作废刷新，
        // 反向不成立——刷新永远不该顶掉一次换章。
        if (
          !refreshLatest.isLatest(token) ||
          this.bookId !== bookId ||
          this.chapterIdx !== chapterIdx
        ) {
          return;
        }
        this.speech = speech;
      } catch {
        // 刷不到就算了，正在播的音频不受影响
      }
    },

    /** 离开阅读器：在途的章节请求整体作废，别让它回头改全局播放器状态。 */
    cancelLoad() {
      loadLatest.invalidate();
      refreshLatest.invalidate();
      this.loading = false;
    },

    /** 把后面几帧的音频先合成好；失败就算了，真正播到时还会按需请求。 */
    prefetchAhead() {
      if (this.mode !== "edge") return;
      const epoch = cacheEpoch;
      for (let offset = 1; offset <= LOOKAHEAD; offset += 1) {
        const item = this.utterances[this.idx + offset];
        if (!item || item.id <= 0 || item.engine === "browser") continue;
        if (audioCache.has(item.id) || audioFetching.has(item.id)) continue;
        const url = item.audio_url ?? `/api/utterances/${item.id}/audio`;
        audioFetching.add(item.id);
        fetch(url)
          .then((response) => (response.ok ? response.blob() : null))
          .then((blob) => {
            if (!blob || epoch !== cacheEpoch) return;
            const old = audioCache.get(item.id);
            if (old) URL.revokeObjectURL(old);
            audioCache.set(item.id, URL.createObjectURL(blob));
            // 最多留 12 条 blob，别让长章节吃内存；优先丢离当前句最远的
            if (audioCache.size > 12) {
              const first = audioCache.keys().next().value;
              if (first !== undefined && first !== item.id) {
                const stale = audioCache.get(first);
                if (stale) URL.revokeObjectURL(stale);
                audioCache.delete(first);
              }
            }
          })
          .catch(() => undefined)
          .finally(() => audioFetching.delete(item.id));
      }
    },

    /** 服务端有声时不要等 `audio_url` 非空才走 Edge：`audio_url` 是「按需合成」
     * 地址，点播放时由 /api/utterances/{id}/audio 现场合成。旧逻辑在 audio_url
     * 为 null 时退回浏览器朗读，结果 Edge 男声变成系统默认女声。
     */
    play() {
      if (!this.current) return;
      this.playing = true;
      // 浏览器本机音色的句子走 speechSynthesis；服务端音色走按需合成地址。
      // 旧逻辑只看 chapter 级 mode，会把「浏览器音色」也送去 /audio（必然 400）。
      // 章节整体就是浏览器档位时一刀切，避免个别句子带着旧的 provider 标记混进来。
      if (
        this.playbackMode === "browser" ||
        this.speechEngine === "browser" ||
        this.current.engine === "browser"
      ) {
        this.speakBrowser();
      } else if (this.mode === "edge" && this.current.id > 0) {
        void this.playAudio();
      } else {
        this.speakBrowser();
      }
    },

    pause() {
      this.playing = false;
      this.buffering = false;
      if (audioEl) audioEl.pause();
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    },

    stop() {
      this.playing = false;
      this.buffering = false;
      if (audioEl) {
        // 不清 src：清空会触发 error 事件，可能让下一句误降级到浏览器朗读
        audioEl.pause();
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

    /** 播放前的确认闸门放行后调用；换章会自动复位。 */
    allowCloud() {
      this.cloudAllowed = true;
    },

    /** 切播放档位（浏览器 ↔ 音色）：不改句子表，立刻生效。 */
    setPlaybackMode(mode: "voice" | "browser") {
      this.playbackMode = mode;
    },

    async playAudio() {
      const item = this.current;
      if (!item) return;
      const cached = audioCache.get(item.id) ?? null;
      // 硬闸：这句还没合成、档位又是会计费的云端时，必须已经拿到授权。
      // 已就绪（`ready`）的句子只是取缓存文件，不会再产生调用，放行。
      if (!cached && !item.ready && this.speechEngine !== "edge" && !this.cloudAllowed) {
        this.speakBrowser();
        return;
      }
      const url =
        cached ?? item.audio_url ?? (item.id > 0 ? `/api/utterances/${item.id}/audio` : null);
      if (!url) {
        this.speakBrowser();
        return;
      }
      // 先给后面几帧“烧水”，当前句播完时下一句通常已经好了
      this.prefetchAhead();
      this.buffering = true;
      audioEl ??= new Audio();
      audioEl.src = url;
      audioEl.playbackRate = this.rate;
      // 变速不变调：不开这个，3 倍速会变成花栗鼠
      audioEl.preservesPitch = true;
      (audioEl as HTMLAudioElement & { webkitPreservesPitch?: boolean }).webkitPreservesPitch = true;
      audioEl.onplaying = () => {
        this.buffering = false;
      };
      audioEl.onended = () => {
        this.buffering = false;
        if (cached) {
          URL.revokeObjectURL(cached);
          audioCache.delete(item.id);
        }
        this.next();
      };
      audioEl.onerror = () => {
        this.buffering = false;
        if (!this.playing) return; // 暂停 / 切句导致的 src 清空，不是失败
        this.speakBrowser();
      };
      try {
        await audioEl.play();
      } catch {
        this.buffering = false;
        if (!this.playing) return;
        this.speakBrowser();
      }
    },

    /** 服务端没有 TTS 时的兜底：浏览器逐句朗读。 */
    speakBrowser() {
      const item = this.current;
      this.buffering = false;
      if (!item || !("speechSynthesis" in window)) {
        this.error = "当前浏览器不支持朗读，且服务端未配置 TTS";
        this.playing = false;
        return;
      }
      const utter = new SpeechSynthesisUtterance(item.text);
      const voices = window.speechSynthesis.getVoices();
      const explicit = item.browser_voice || "";
      const saved = localStorage.getItem("novel:browser-voice");
      const selected =
        (explicit ? voices.find((voice) => voice.voiceURI === explicit) : undefined) ??
        voices.find((voice) => voice.voiceURI === saved) ??
        voices.find((voice) => /Kangkang|Yunxi|Yunjian|Yunyang|Male|男/i.test(voice.name)) ??
        voices.find((voice) => voice.lang.toLowerCase().startsWith("zh"));
      if (selected) {
        utter.voice = selected;
        utter.lang = selected.lang || "zh-CN";
      } else {
        utter.lang = "zh-CN";
      }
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
