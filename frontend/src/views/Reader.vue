<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  ArrowLeft,
  ChatDotRound,
  Collection,
  Microphone,
  Moon,
  Picture,
  Sunny,
  View,
} from "@element-plus/icons-vue";

import {
  booksApi,
  type Book,
  type ChapterDetail,
  type ChapterSummary,
  type SpeechEngine,
  type TtsPolicy,
} from "@/api/books";
import type { Citation } from "@/api/chat";
import { settingsApi } from "@/api/settings";
import { imagesApi, type ImageProvider, type ImageStatus, type SceneOut } from "@/api/images";
import { voicesApi } from "@/api/voices";
import ChapterNav from "@/components/ChapterNav.vue";
import ChapterToc from "@/components/ChapterToc.vue";
import ChatPanel from "@/components/ChatPanel.vue";
import SceneBackground from "@/components/SceneBackground.vue";
import ScenePanel from "@/components/ScenePanel.vue";
import { useAutoCenter } from "@/composables/useAutoCenter";
import { useLatest } from "@/composables/useLatest";
import { useTheme } from "@/composables/useTheme";
import { usePlayerStore } from "@/stores/player";

const props = defineProps<{ bookId: number }>();
const router = useRouter();
const player = usePlayerStore();
// 播放时让当前句停在中间（自己扣掉顶栏与播放条，不用 scrollIntoView）
const { following, centerCurrent, toggle: toggleFollow } = useAutoCenter();

const AUTO_NEXT_KEY = "novel:autonext";
/** 一章播完自动进下一章。用户可随时关掉，选择记在本地。 */
const autoNext = ref(localStorage.getItem(AUTO_NEXT_KEY) !== "0");

const book = ref<Book | null>(null);
const chapters = ref<ChapterSummary[]>([]);
const current = ref<ChapterDetail | null>(null);
const tocOpen = ref(false);
/** 章节 id → 朗读就绪情况；打开目录时现取，用来把已预生成的章加粗。 */
const audioStats = ref<Record<number, { ready: number; total: number }>>({});

async function loadAudioStats() {
  try {
    const rows = await booksApi.speechStats(props.bookId);
    audioStats.value = Object.fromEntries(
      rows.map((row) => [row.chapter_id, { ready: row.ready, total: row.total }]),
    );
  } catch {
    // 目录加粗是锦上添花：拿不到就按普通章节显示，不打断阅读
  }
}

watch(tocOpen, (open) => {
  if (open) void loadAudioStats();
});
const chatOpen = ref(false);
const scenesOpen = ref(false);
const scenes = ref<SceneOut[]>([]);
const sceneProvider = ref<ImageProvider | null>(null);
/** 场景从哪来：摘要（llm）/ 没摘要时的规则切分（rule）/ 没有（none）。 */
const sceneMeta = ref<{
  hasSummary: boolean;
  source: "llm" | "rule" | "none";
  charCount: number;
}>({ hasSummary: false, source: "none", charCount: 0 });
const imageStatus = ref<ImageStatus | null>(null);
/** 「仅图片背景」：打开后图片一直留着，直到下一个钩子换图。 */
const imageOnly = ref(localStorage.getItem("novel:image-only") === "1");
/** 背景蒙版强度 0–100：越大图越淡、正文越清楚。 */
const sceneVeil = ref(Number(localStorage.getItem("novel:scene-veil") ?? "70"));
/** 真的有一张图当背景时才淡化悬浮 UI（没有图的章节保持原样）。 */
const sceneVisible = ref(false);
const { skin, toggle: toggleSkin } = useTheme();
const fontSize = ref(19);
const loading = ref(false);
/** 屏幕上方第一条可见段落的 idx；「读到这儿」用它，而不是播放器的句号。 */
const visibleSeg = ref(0);
/** 本章朗读预生成：点了之后后台合成，播放时不用再等。 */
const prefetching = ref(false);
const ttsProgress = ref(0);
let ttsTimer: number | undefined;

const chapterTitle = computed(() => current.value?.title ?? "");
const totalChapters = computed(() => chapters.value.length);
const canPrev = computed(() => (current.value?.idx ?? 0) > 0);
const canNext = computed(() => (current.value?.idx ?? 0) < totalChapters.value - 1);
/**
 * 播放条上显示「这句到底谁在发声」。
 *
 * 不能用 chapter 级 `player.mode`：它只代表「服务端能不能出声」（装了 edge-tts 就是
 * edge），之前直接拿它当引擎名，于是切到云端音色后角标还写着 Edge-TTS。
 */
const modeLabel = computed(() => {
  const item = player.current;
  if (!item) return player.mode === "edge" ? "服务端朗读" : "浏览器朗读";
  const name = item.voice_name ? ` · ${item.voice_name}` : "";
  if (item.engine === "browser") return `浏览器朗读${name}`;
  return `${item.engine === "provider" ? "云端 TTS" : "Edge-TTS"}${name}`;
});

/** 章节加载的竞态：连点目录 / 自动连播赶上手动跳转时，先发的请求可能后到。 */
const chapterLatest = useLatest();

/** 已离开阅读器：卸载后启动的章节请求直接放弃，别再驱动全局播放器。 */
let leaving = false;

/** 策略 → 请求用的引擎；ask/inherit 先按原样加载，播放前再由闸门询问。 */
function engineFromPolicy(): SpeechEngine {
  const policy = ttsPolicy.value;
  if (policy === "browser" || policy === "edge" || policy === "cloud") return policy;
  return "auto";
}

async function loadChapter(
  idx: number,
  options: { reset?: boolean; save?: boolean; engine?: SpeechEngine } = {},
): Promise<boolean> {
  if (leaving) return false;
  // 一次加载就用对引擎：先按 auto 拉一遍云端句子表、再重载成免费档，
  // 中间那个窗口正是「浏览器音起头、两句后转云端」的来源。
  const engine: SpeechEngine = options.engine ?? engineFromPolicy();
  const token = chapterLatest.begin();
  loading.value = true;
  window.clearTimeout(reportTimer);
  stopTtsPoll();
  prefetching.value = false;
  ttsProgress.value = 0;
  try {
    const detail = await booksApi.chapter(props.bookId, idx);
    if (!chapterLatest.isLatest(token)) return false;
    current.value = detail;
    visibleSeg.value = 0;
    localStorage.setItem(`novel:progress:${props.bookId}`, String(idx));
    window.scrollTo({ top: 0, behavior: "smooth" });
    // 句子表在建表后即可播放；音频按需合成
    await player.load(props.bookId, idx, detail.segments, { ...options, engine });
    if (!chapterLatest.isLatest(token)) return false;
    // 打开章节不一定等于「读到」：首次恢复进度、引用跳转都不写，
    // 只有用户明确翻章/目录跳转时才上报（save 默认 true）。
    if (options.save !== false) {
      void booksApi
        .saveProgress(props.bookId, {
          chapter_idx: idx,
          utterance_idx: 0,
          mode: "text",
          audio_ms: 0,
        })
        .catch(() => undefined);
    }
    // 场景卡与插图是「有更好、没有也能读」的东西：失败只清空，不打断阅读
    void loadScenes(idx);
    window.setTimeout(trackVisibleSeg, 350);
    return true;
  } catch (err) {
    if (!chapterLatest.isLatest(token)) return false;
    ElMessage.error(err instanceof Error ? err.message : "章节加载失败");
    return false;
  } finally {
    if (chapterLatest.isLatest(token)) loading.value = false;
  }
}

/**
 * 手动「读到这儿」。
 *
 * 为什么要这个按钮：阅读器**只要打开一章就会把进度写到这一章**（翻目录、点下一章、
 * 引用跳转都会），而服务端默认「只进不退」。于是「我只是翻到第 511 章看一眼」也会
 * 被记成读到 511。这个按钮允许用户显式把进度改回真实位置，同时记下当前段落。
 *
 * 段落取屏幕上方第一条可见段落；正在朗读时取当前句所在的段（那才是耳朵听到的位置）。
 */
let scrollFrame = 0;
function trackVisibleSeg() {
  if (scrollFrame) return;
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0;
    for (const node of document.querySelectorAll<HTMLElement>("p[data-seg]")) {
      if (node.getBoundingClientRect().bottom > 130) {
        visibleSeg.value = Number(node.dataset.seg ?? 0);
        return;
      }
    }
  });
}

function bookmarkPosition() {
  const chapter = current.value;
  if (!chapter) return null;
  const seg = player.playing ? (player.current?.seg_idx ?? visibleSeg.value) : visibleSeg.value;
  return { chapter, seg, where: `${chapter.title} · 第 ${seg + 1} 段` };
}

/** 真正写书签：服务端允许倒退，本地同步覆盖；先取消待触发的自动上报，避免刚改完又被写回旧章。 */
async function writeBookmark(): Promise<boolean> {
  const position = bookmarkPosition();
  if (!position) return false;
  window.clearTimeout(reportTimer);
  try {
    await booksApi.markProgress(props.bookId, {
      chapter_idx: position.chapter.idx,
      seg_id: position.seg,
      utterance_idx: player.playing ? player.idx : 0,
      mode: "manual",
      audio_ms: 0,
    });
    localStorage.setItem(`novel:progress:${props.bookId}`, String(position.chapter.idx));
    ElMessage.success(`已更新书签：${position.where}`);
    return true;
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "更新书签失败");
    return false;
  }
}

async function markReadHere() {
  const position = bookmarkPosition();
  if (!position) return;
  try {
    await ElMessageBox.confirm(
      `把阅读进度标记为「${position.where}」？\n\n这会覆盖服务端进度（允许往回改），陪读模式的防剧透范围也会跟着变。`,
      "更新书签",
      {
        confirmButtonText: "更新书签",
        cancelButtonText: "取消",
        type: "info",
        autofocus: false,
      },
    );
  } catch {
    return;
  }
  await writeBookmark();
}

/** 退出到书架前提醒一次：要不要把当前位置写成书签。 */
async function goShelf() {
  const position = bookmarkPosition();
  if (!position) {
    await router.push({ name: "shelf" });
    return;
  }
  try {
    await ElMessageBox.confirm(
      `退出前把阅读进度标记为「${position.where}」？\n\n这会覆盖服务端进度（允许往回改），陪读模式的防剧透范围也会跟着变。`,
      "更新书签",
      {
        confirmButtonText: "更新并返回",
        cancelButtonText: "直接返回",
        distinguishCancelAndClose: true,
        type: "info",
        autofocus: false,
      },
    );
  } catch (action) {
    // 点「直接返回」才离开；按 Esc / 关闭弹窗则留在阅读器
    if (action === "cancel") {
      window.clearTimeout(reportTimer);
      player.stop();
      stopTtsPoll();
      await router.push({ name: "shelf" });
    }
    return;
  }
  if (!(await writeBookmark())) return;
  window.clearTimeout(reportTimer);
  player.stop();
  stopTtsPoll();
  await router.push({ name: "shelf" });
}

function stopTtsPoll() {
  if (ttsTimer) window.clearInterval(ttsTimer);
  ttsTimer = undefined;
}

/** 轮询本章的 tts 任务，把进度显示在播放条按钮上。 */
function pollTts(chapterId: number) {
  stopTtsPoll();
  ttsTimer = window.setInterval(async () => {
    try {
      const jobs = await booksApi.jobs({ book_id: props.bookId, kind: "tts", limit: 20 });
      const job = (jobs.items ?? []).find(
        (item) =>
          item.ref_id === chapterId &&
          ["queued", "running", "done", "failed", "canceled"].includes(item.status),
      );
      if (!job) return;
      ttsProgress.value = job.progress ?? 0;
      if (job.status === "done") {
        stopTtsPoll();
        prefetching.value = false;
        ttsProgress.value = 100;
        // 预生成跑完了：刷新本章 ready 标记与目录统计，顶部「已预生成」立刻变满
        void player.refreshSpeech();
        void loadAudioStats();
        ElMessage.success("本章音频已全部缓存，现在播放不用再等");
      } else if (job.status === "failed" || job.status === "canceled") {
        stopTtsPoll();
        prefetching.value = false;
        ElMessage.error(`预生成未完成：${job.error || job.status}`);
      }
    } catch {
      // 单次轮询失败不致命
    }
  }, 2000);
}

/** 一键把本章所有句子合成好；适合准备连续听一整章。 */
async function pregenerateChapter() {
  const chapter = current.value;
  if (!chapter || prefetching.value) return;
  // 整章都是浏览器本机音色时排队没有意义（服务端会逐句跳过）
  if (!player.utterances.some((item) => item.engine !== "browser")) {
    ElMessage.info("当前整章都由浏览器朗读，不需要预生成。");
    return;
  }
  prefetching.value = true;
  ttsProgress.value = 0;
  try {
    const result = await voicesApi.prefetch(props.bookId, {
      scope: "range",
      next_n: 1,
      chapter_from: chapter.idx,
      chapter_to: chapter.idx,
      risk_ack: "",
      concurrency: 3,
    });
    if (!result.enqueued) {
      prefetching.value = false;
      ElMessage.info("本章当前音色已经合成好了，不需要再预生成。");
      return;
    }
    ElMessage.success(
      `已排入 ${result.enqueued} 章，后台合成中…可以先听，后面的句子会陆续就绪`,
    );
    pollTts(chapter.id);
  } catch (err) {
    prefetching.value = false;
    ElMessage.error(err instanceof Error ? err.message : "预生成失败");
  }
}

async function loadScenes(idx: number) {
  try {
    const data = await imagesApi.scenes(props.bookId, idx);
    scenes.value = data.scenes ?? [];
    sceneProvider.value = data.provider ?? null;
    sceneMeta.value = {
      hasSummary: data.has_summary ?? false,
      source: data.scene_source ?? "none",
      charCount: data.char_count ?? 0,
    };
    imageStatus.value = await imagesApi.status(props.bookId);
  } catch {
    scenes.value = [];
  }
}

/** 有图在排队/生成时轻量轮询：生成完自动换上新图，不用用户手动刷新。 */
let sceneTimer: number | undefined;
watch(
  () => (imageStatus.value?.queued ?? 0) + (imageStatus.value?.generating ?? 0),
  (pending) => {
    window.clearInterval(sceneTimer);
    if (pending <= 0) return;
    sceneTimer = window.setInterval(() => {
      const idx = current.value?.idx;
      if (idx !== undefined) void loadScenes(idx);
    }, 4000);
  },
);

function toggleImageOnly() {
  imageOnly.value = !imageOnly.value;
  localStorage.setItem("novel:image-only", imageOnly.value ? "1" : "0");
}

function setSceneVeil(value: number) {
  sceneVeil.value = Math.min(100, Math.max(0, Math.round(value)));
  localStorage.setItem("novel:scene-veil", String(sceneVeil.value));
}

/** 点引用角标：跳到那一段并闪一下，让「答案出自哪里」看得见。 */
async function onCite(citation: Citation) {
  chatOpen.value = false;
  await jumpToSegment(citation.chapter_idx, citation.seg_start);
}

/** 跳到某一章的第 segStart 段并闪一下。书架跳转过来也走这里。 */
async function jumpToSegment(chapterIdx: number, segStart: number) {
  if (current.value?.idx !== chapterIdx) {
    // 被别的跳转/自动连播顶掉时不要往下走：此时 DOM 还是旧章，会滚到错误的段落
    const landed = await loadChapter(chapterIdx);
    if (!landed) return;
  }
  await nextTick();
  const node = document.querySelector<HTMLElement>(`[data-seg="${segStart}"]`);
  if (!node) return;
  node.scrollIntoView({ behavior: "smooth", block: "center" });
  node.classList.add("flash");
  window.setTimeout(() => node.classList.remove("flash"), 1800);
}

/** 从书架点引用跳过来时，localStorage 里留了要看哪一段。 */
async function consumePendingCite() {
  const raw = localStorage.getItem("novel:pending-cite");
  if (!raw) return;
  localStorage.removeItem("novel:pending-cite");
  try {
    const pending = JSON.parse(raw) as { chapter_idx: number; seg_start: number };
    await jumpToSegment(pending.chapter_idx, pending.seg_start);
  } catch {
    // 存的东西坏了就当没有，不影响读书
  }
}

/** 句级进度上报（节流）：不节流的话每句一次请求，朗读时就成刷接口了。 */
let reportTimer: number | undefined;
function reportProgress() {
  window.clearTimeout(reportTimer);
  reportTimer = window.setTimeout(() => {
    const chapterIdx = current.value?.idx;
    if (chapterIdx === undefined) return;
    void booksApi
      .saveProgress(props.bookId, {
        chapter_idx: chapterIdx,
        utterance_idx: player.idx,
        mode: player.playing ? "audio" : "text",
        audio_ms: 0,
      })
      .catch(() => undefined);
  }, 2500);
}

function go(delta: number) {
  const next = (current.value?.idx ?? 0) + delta;
  if (next < 0 || next >= totalChapters.value) return;
  void loadChapter(next);
  tocOpen.value = false;
}

function bumpFont() {
  fontSize.value = fontSize.value >= 23 ? 17 : fontSize.value + 2;
  document.documentElement.style.setProperty("--fs-body-read", `${fontSize.value}px`);
}

function onKey(event: KeyboardEvent) {
  const tag = (event.target as HTMLElement | null)?.tagName ?? "";
  if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) return;

  if (event.code === "Space") {
    event.preventDefault();
    onPlayClick();
    return;
  }
  // 翻章快捷键：翻长书不必滑到底，也不必回到顶栏
  if (event.key === "[") {
    event.preventDefault();
    if (canPrev.value) go(-1);
  } else if (event.key === "]") {
    event.preventDefault();
    if (canNext.value) go(1);
  }
}

// 播放时当前句自动跟随到屏幕中间（歌词式），用户手动滚动时暂停跟随
watch(
  () => player.idx,
  () => {
    player.persist();
    reportProgress();
    // 跟随被用户关掉时绝不抢滚动，否则正在读的段落会被拽走
    if (!player.playing || !following.value) return;
    requestAnimationFrame(() => centerCurrent());
  },
);

// 开始播放时先归位一次，避免从半路开播却不在视野里
watch(
  () => player.playing,
  (playing) => {
    if (playing && following.value) requestAnimationFrame(() => centerCurrent());
  },
);

// 一章播完：开关打开且还有下一章，就无声地接上去
watch(
  () => player.finishedSeq,
  async () => {
    if (!autoNext.value || !canNext.value || !current.value) return;
    // 被手动跳转顶掉时不做后续播放，否则会把刚播完的旧章重新开起来
    const landed = await loadChapter(current.value.idx + 1, { reset: true });
    // 自动连播也要过一遍策略闸门，否则会绕过确认继续烧云端额度
    if (landed && (await ensurePlaybackAllowed())) player.play();
  },
);

function toggleAutoNext() {
  autoNext.value = !autoNext.value;
  localStorage.setItem(AUTO_NEXT_KEY, autoNext.value ? "1" : "0");
}

// --------------------------------------------------------------------------- //
// 朗读策略：本章还有句子没预生成时，先问一句再决定「降级」还是「继续云端」
// --------------------------------------------------------------------------- //
/** 本书的朗读策略：书级覆盖优先，否则跟随全局设置。 */
const ttsPolicy = ref<TtsPolicy>("ask");
const policyOpen = ref(false);
const policyChoice = ref<"browser" | "edge" | "cloud">("browser");
const policyPending = ref({ count: 0, chars: 0 });
const policyRemember = ref(true);
let resolvePolicy: ((value: "browser" | "edge" | "cloud" | null) => void) | null = null;

/** 策略归一化：读不到 / 认不出的一律当「每次询问」，绝不让未知值落到「云端照播」。 */
function normalizePolicy(value: unknown): TtsPolicy {
  return value === "browser" || value === "edge" || value === "cloud" || value === "ask"
    ? value
    : "ask";
}

async function loadTtsPolicy() {
  try {
    const settings = await settingsApi.get();
    const override = book.value?.tts_policy as TtsPolicy | null | undefined;
    // 书级覆盖优先；没有覆盖就用全局；全局也没有（旧后端 / 字段缺失）就 ask
    ttsPolicy.value = override ?? normalizePolicy(settings.tts_playback_policy);
  } catch {
    ttsPolicy.value = "ask";
  }
}

// 书加载完（含换书）再解析策略：书级覆盖优先于全局默认
watch(book, () => void loadTtsPolicy(), { immediate: true });

function askPlaybackPolicy(pending: { count: number; chars: number }) {
  policyPending.value = pending;
  // 默认落在唯一不花钱的选项上：回车/误点都不会造成消费
  policyChoice.value = "browser";
  policyRemember.value = true;
  policyOpen.value = true;
  return new Promise<"browser" | "edge" | "cloud" | null>((resolve) => {
    resolvePolicy = resolve;
  });
}

function settlePolicy(value: "browser" | "edge" | "cloud" | null) {
  policyOpen.value = false;
  const done = resolvePolicy;
  resolvePolicy = null;
  done?.(value);
}

async function confirmPolicy() {
  const choice = policyChoice.value;
  if (policyRemember.value) {
    try {
      await booksApi.setTtsPolicy(props.bookId, choice);
      ttsPolicy.value = choice;
    } catch {
      // 存不上就这次生效，不打断播放
    }
  }
  settlePolicy(choice);
}

/**
 * 播放前的闸门：本章有未预生成的句子时，按策略决定降级还是继续云端。
 * 返回 false 表示用户取消。
 *
 * 判定看**句子**而不是 `player.engine`：后者是「请求意图」，可能被并发请求改写，
 * 拿它做判据会出现「句子表还是云端、却被当成已降级」的漏洞。
 */
async function ensurePlaybackAllowed(): Promise<boolean> {
  const speech = player.speech;
  if (!speech) return true;
  // 整章就是浏览器档位：本来就不花服务端的钱
  if (player.speechEngine === "browser") return true;

  const pending = speech.utterances.filter((u) => u.engine !== "browser" && !u.ready);
  if (pending.length === 0) {
    // 整章都已合成过：放行。不会再产生新调用，那笔钱早就花过了。
    player.allowCloud();
    return true;
  }

  // 认不出的策略值一律当 ask：安全默认值只能往「不花钱」的方向偏
  let policy = normalizePolicy(ttsPolicy.value);
  if (policy === "ask" || policy === "inherit") {
    const choice = await askPlaybackPolicy({
      count: pending.length,
      chars: pending.reduce((sum, u) => sum + u.text.length, 0),
    });
    if (!choice) return false;
    policy = choice;
  }
  if (policy === "cloud") {
    player.allowCloud();
    return true;
  }
  if (player.speechEngine === policy) return true;
  // 降级：按所选引擎重新载入本章句子表（browser 走本机，edge 走免费服务端）
  return await loadChapter(player.chapterIdx, { save: false, engine: policy as SpeechEngine });
}

/** 句子表还没建好时按钮不该变成「禁止」光标；点了也给一句人话。 */
function onPlayClick() {
  if (player.total === 0) {
    ElMessage.info(player.loading ? "句子表正在准备，稍等一下" : "这一章还没有可朗读的句子");
    return;
  }
  if (player.playing) {
    player.pause();
    return;
  }
  void (async () => {
    if (await ensurePlaybackAllowed()) player.play();
  })();
}

onMounted(async () => {
  document.documentElement.style.setProperty("--fs-body-read", `${fontSize.value}px`);
  window.addEventListener("keydown", onKey);
  window.addEventListener("scroll", trackVisibleSeg, { passive: true });
  try {
    book.value = await booksApi.get(props.bookId);
    chapters.value = await booksApi.chapters(props.bookId);
    // 服务端进度是唯一权威：本地可能残留更早的章号（例如昨天已用「更新书签」改回第 1 章，
    // 但 localStorage 还停在 511）。只有服务端没有进度时才退回本地。
    const local = Number(localStorage.getItem(`novel:progress:${props.bookId}`) ?? "0");
    let start = Number.isFinite(local) && local >= 0 ? local : 0;
    try {
      const progress = await booksApi.progress(props.bookId);
      if (progress.exists) {
        start = progress.chapter_idx;
        localStorage.setItem(`novel:progress:${props.bookId}`, String(start));
      }
    } catch {
      // 拿不到服务端进度才用本地
    }
    if (start >= chapters.value.length) start = 0;
    // 恢复阅读位置不是「读到」，不在这里写进度；否则一打开就把旧章号重新锁回去
    await loadChapter(start, { save: false });
    await consumePendingCite();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "这本书打不开");
  }
});

onBeforeUnmount(() => {
  // 离开阅读器：本地在途请求作废，同时让 store 取消它的章节加载，
  // 否则已经发出的 player.load() 回来仍会改写全局播放器。
  leaving = true;
  chapterLatest.invalidate();
  player.cancelLoad();
  window.removeEventListener("keydown", onKey);
  window.removeEventListener("scroll", trackVisibleSeg);
  if (scrollFrame) cancelAnimationFrame(scrollFrame);
  window.clearTimeout(reportTimer);
  stopTtsPoll();
  window.clearInterval(sceneTimer);
  player.clearAudioCache();
  player.stop();
});
</script>

<template>
  <div class="reader" :class="{ 'scene-visible': sceneVisible }">
    <SceneBackground
      :scenes="scenes"
      :image-only="imageOnly"
      :veil="sceneVeil"
      @visible="sceneVisible = $event"
    />

    <header class="reader-head">
      <button class="ghost" @click="goShelf">
        <el-icon><ArrowLeft /></el-icon>
        书架
      </button>
      <div class="title">
        <b>{{ book?.title ?? "…" }}</b>
        <span v-if="chapterTitle && chapterTitle !== book?.title">· {{ chapterTitle }}</span>
      </div>
      <!-- 当前章用当前音色预生成了多少句：不用打开目录也能看见 -->
      <span
        v-if="player.readyCount"
        class="ready-chip"
        :class="{ full: player.readyCount >= player.total }"
        :title="`当前音色已合成 ${player.readyCount}/${player.total} 句`"
      >
        已预生成 {{ player.readyCount }}/{{ player.total }}
      </span>
      <div class="tools">
        <ChapterNav compact :can-prev="canPrev" :can-next="canNext" @prev="go(-1)" @next="go(1)" />
        <button class="ghost" @click="tocOpen = true">
          <el-icon><Collection /></el-icon>
          目录
        </button>
        <button class="ghost" @click="scenesOpen = true">
          <el-icon><Picture /></el-icon>
          场景
        </button>
        <button
          class="ghost"
          title="音色、试听、逐句纠正与预生成"
          @click="router.push({ name: 'voices', params: { bookId } })"
        >
          <el-icon><Microphone /></el-icon>
          音色
        </button>
        <button class="ghost" :class="{ on: imageOnly }" @click="toggleImageOnly">
          <el-icon><View /></el-icon>
          仅图片背景
        </button>
        <button class="ghost" @click="chatOpen = true">
          <el-icon><ChatDotRound /></el-icon>
          书灵
        </button>
        <button class="ghost" @click="bumpFont">
          A{{ fontSize > 19 ? "＋" : "" }}
        </button>
        <button class="ghost" :class="{ on: skin === 'play' }" @click="toggleSkin">
          <el-icon>
            <Sunny v-if="skin === 'play'" />
            <Moon v-else />
          </el-icon>
          {{ skin === "read" ? "黑夜" : "白天" }}
        </button>
      </div>
    </header>

    <main v-loading="loading" class="page">
      <div class="measure">
        <h1 class="chapter-title">{{ chapterTitle }}</h1>
        <p class="chapter-meta">
          第 {{ (current?.idx ?? 0) + 1 }} / {{ totalChapters }} 章 ·
          {{ (current?.char_count ?? 0).toLocaleString() }} 字
        </p>

        <article class="prose" spellcheck="false">
          <p v-for="seg in current?.segments ?? []" :key="seg.idx" :data-seg="seg.idx">
            <template v-if="(player.bySegment.get(seg.idx) ?? []).length">
              <span
                v-for="u in player.bySegment.get(seg.idx)"
                :key="u.idx"
                class="utt"
                :class="{ cur: u.idx === player.idx }"
                :data-utt="u.idx"
                @click="player.seek(u.idx)"
                >{{ u.text }}</span
              >
            </template>
            <template v-else>{{ seg.text }}</template>
          </p>
        </article>

        <ChapterNav class="pager" :can-prev="canPrev" :can-next="canNext" @prev="go(-1)" @next="go(1)" />
      </div>
    </main>

    <footer class="player">
      <button
        class="disc"
        :class="{ busy: player.loading || player.buffering }"
        :title="
          player.loading
            ? '句子表正在准备'
            : player.buffering
              ? '正在合成当前句（首次会慢几秒）'
              : player.playing
                ? '暂停（空格）'
                : '开始朗读（空格）'
        "
        @click="onPlayClick"
      >
        {{ player.buffering ? "…" : player.playing ? "❚❚" : "▶" }}
      </button>
      <div
        class="now"
        role="button"
        tabindex="0"
        :title="following ? '点击回到当前句' : '跟随已暂停，点一下恢复并回中'"
        @click="centerCurrent()"
        @keydown.enter="centerCurrent()"
      >
        <b>{{ chapterTitle }}</b>
        <span>
          {{ player.idx + 1 }} / {{ player.total || 0 }} 句 · {{ modeLabel }}
          <em v-if="player.buffering" class="follow-hint">合成中…</em>
          <em v-if="!following" class="follow-hint">跟随已暂停</em>
        </span>
      </div>
      <div class="ctrl">
        <button :disabled="player.idx <= 0" @click="player.prev()">上一句</button>
        <button :disabled="player.idx + 1 >= player.total" @click="player.next()">下一句</button>
        <select
          :value="player.rate"
          @change="player.setRate(Number(($event.target as HTMLSelectElement).value))"
        >
          <option :value="0.8">0.8×</option>
          <option :value="1">1.0×</option>
          <option :value="1.25">1.25×</option>
          <option :value="1.5">1.5×</option>
          <option :value="1.75">1.75×</option>
          <option :value="2">2.0×</option>
          <option :value="2.5">2.5×</option>
          <option :value="3">3.0×</option>
        </select>
        <button
          class="toggle"
          title="把当前章与当前段更新为书签；允许往回改（防剧透范围会跟着变）"
          @click="markReadHere"
        >
          更新书签
        </button>
        <button
          class="toggle"
          :class="{ on: prefetching }"
          :disabled="prefetching"
          title="把本章所有句子先合成好，之后播放不用再等；Edge 免费，云端音色会计费"
          @click="pregenerateChapter"
        >
          {{ prefetching ? (ttsProgress ? `预生成 ${ttsProgress}%` : "预生成中…") : "预生成本章" }}
        </button>
        <button
          class="toggle"
          :class="{ on: autoNext }"
          :title="autoNext ? '一章播完自动接下一章：已开' : '一章播完自动接下一章：已关'"
          @click="toggleAutoNext"
        >
          连播
        </button>
        <button
          class="toggle"
          :class="{ on: following }"
          :title="following ? '当前句自动居中：已开' : '当前句自动居中：已暂停'"
          @click="toggleFollow"
        >
          跟随
        </button>
      </div>
      <span class="chip" :class="{ warn: player.current?.engine === 'browser' }">{{ modeLabel }}</span>
    </footer>

    <el-drawer v-model="tocOpen" title="目录" size="320px" direction="ltr">
      <ChapterToc
        :chapters="chapters"
        :current-idx="current?.idx ?? 0"
        :open="tocOpen"
        :audio-stats="audioStats"
        @select="
          (idx) => {
            void loadChapter(idx);
            tocOpen = false;
          }
        "
      />
    </el-drawer>

    <ChatPanel :book-id="props.bookId" :open="chatOpen" @close="chatOpen = false" @cite="onCite" />

    <el-drawer v-model="scenesOpen" title="场景与插图" size="440px" direction="rtl">
      <ScenePanel
        :book-id="props.bookId"
        :chapter-idx="current?.idx ?? 0"
        :chapter-title="chapterTitle"
        :scenes="scenes"
        :status="imageStatus"
        :provider="sceneProvider"
        :scene-meta="sceneMeta"
        :loading="loading"
        :image-only="imageOnly"
        :veil="sceneVeil"
        @toggle-image-only="toggleImageOnly"
        @update:veil="setSceneVeil"
        @refresh="() => current && loadScenes(current.idx)"
      />
    </el-drawer>

    <!-- 本章还有句子没预生成：先问一句，别悄悄花掉云端额度 -->
    <el-dialog
      v-model="policyOpen"
      title="本章还没有预生成朗读音频"
      width="460px"
      class="policy-dialog"
      :close-on-click-modal="false"
      @closed="settlePolicy(null)"
    >
      <p class="policy-hint">
        本章还有 <b>{{ policyPending.count }}</b> 句（约 {{ policyPending.chars }} 字）没有合成音频。
        继续用云端 TTS 会按字符消耗额度；也可以切到免费方案，之后随时能在设置里改回来。
      </p>
      <el-radio-group v-model="policyChoice" class="policy-choices">
        <el-radio value="browser">浏览器朗读 · 本机合成，免费，音质一般</el-radio>
        <el-radio value="edge">Edge 朗读 · 服务端合成，免费</el-radio>
        <el-radio value="cloud">
          继续云端 TTS · 计费（本次约 {{ policyPending.chars }} 字符）
        </el-radio>
      </el-radio-group>
      <el-checkbox v-model="policyRemember" class="policy-remember">
        本书都按这个选择，不再询问（可在设置里恢复）
      </el-checkbox>
      <template #footer>
        <div class="policy-actions">
          <button class="ghost" @click="settlePolicy(null)">取消</button>
          <button class="ghost primary" @click="confirmPolicy">开始播放</button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>
