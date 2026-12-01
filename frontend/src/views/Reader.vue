<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import {
  ArrowLeft,
  ChatDotRound,
  Collection,
  Moon,
  Picture,
  Sunny,
  View,
} from "@element-plus/icons-vue";

import { booksApi, type Book, type ChapterDetail, type ChapterSummary } from "@/api/books";
import type { Citation } from "@/api/chat";
import { imagesApi, type ImageProvider, type ImageStatus, type SceneOut } from "@/api/images";
import ChapterNav from "@/components/ChapterNav.vue";
import ChapterToc from "@/components/ChapterToc.vue";
import ChatPanel from "@/components/ChatPanel.vue";
import SceneBackground from "@/components/SceneBackground.vue";
import ScenePanel from "@/components/ScenePanel.vue";
import { useAutoCenter } from "@/composables/useAutoCenter";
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
const chatOpen = ref(false);
const scenesOpen = ref(false);
const scenes = ref<SceneOut[]>([]);
const sceneProvider = ref<ImageProvider | null>(null);
const imageStatus = ref<ImageStatus | null>(null);
/** 「仅图片背景」：打开后图片一直留着，直到下一个钩子换图。 */
const imageOnly = ref(localStorage.getItem("novel:image-only") === "1");
/** 背景蒙版强度 0–100：越大图越淡、正文越清楚。 */
const sceneVeil = ref(Number(localStorage.getItem("novel:scene-veil") ?? "70"));
/** 真的有一张图当背景时才淡化悬浮 UI（没有图的章节保持原样）。 */
const sceneVisible = ref(false);
const skin = ref<"read" | "play">("read");
const fontSize = ref(19);
const loading = ref(false);

const chapterTitle = computed(() => current.value?.title ?? "");
const totalChapters = computed(() => chapters.value.length);
const canPrev = computed(() => (current.value?.idx ?? 0) > 0);
const canNext = computed(() => (current.value?.idx ?? 0) < totalChapters.value - 1);
const modeLabel = computed(() =>
  player.mode === "edge" ? "Edge-TTS" : "浏览器朗读",
);

function applySkin() {
  document.documentElement.dataset.skin = skin.value;
}

async function loadChapter(idx: number, options: { reset?: boolean } = {}) {
  loading.value = true;
  try {
    const detail = await booksApi.chapter(props.bookId, idx);
    current.value = detail;
    localStorage.setItem(`novel:progress:${props.bookId}`, String(idx));
    window.scrollTo({ top: 0, behavior: "smooth" });
    // 句子表在建表后即可播放；音频按需合成
    await player.load(props.bookId, idx, detail.segments, options);
    // 后端也要知道进度：陪读模式的剧透边界靠它（服务端「只进不退」，回看不会倒退）
    void booksApi
      .saveProgress(props.bookId, { chapter_idx: idx, utterance_idx: 0, mode: "text", audio_ms: 0 })
      .catch(() => undefined);
    // 场景卡与插图是「有更好、没有也能读」的东西：失败只清空，不打断阅读
    void loadScenes(idx);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "章节加载失败");
  } finally {
    loading.value = false;
  }
}

async function loadScenes(idx: number) {
  try {
    const data = await imagesApi.scenes(props.bookId, idx);
    scenes.value = data.scenes ?? [];
    sceneProvider.value = data.provider ?? null;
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
    await loadChapter(chapterIdx);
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

function toggleSkin() {
  skin.value = skin.value === "read" ? "play" : "read";
  applySkin();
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
    player.toggle();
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
    await loadChapter(current.value.idx + 1, { reset: true });
    player.play();
  },
);

function toggleAutoNext() {
  autoNext.value = !autoNext.value;
  localStorage.setItem(AUTO_NEXT_KEY, autoNext.value ? "1" : "0");
}

/** 句子表还没建好时按钮不该变成「禁止」光标；点了也给一句人话。 */
function onPlayClick() {
  if (player.total === 0) {
    ElMessage.info(player.loading ? "句子表正在准备，稍等一下" : "这一章还没有可朗读的句子");
    return;
  }
  player.toggle();
}

watch(skin, applySkin);

onMounted(async () => {
  applySkin();
  document.documentElement.style.setProperty("--fs-body-read", `${fontSize.value}px`);
  window.addEventListener("keydown", onKey);
  try {
    book.value = await booksApi.get(props.bookId);
    chapters.value = await booksApi.chapters(props.bookId);
    // 进度以「本地与服务端取较大值」为准：服务端只进不退，本地可能是上次没上报的更新
    const local = Number(localStorage.getItem(`novel:progress:${props.bookId}`) ?? "0");
    let fromServer = 0;
    try {
      const progress = await booksApi.progress(props.bookId);
      if (progress.exists) fromServer = progress.chapter_idx;
    } catch {
      // 拿不到进度不影响读书，按本地来
    }
    const saved = Math.max(Number.isFinite(local) ? local : 0, fromServer);
    const start = saved < chapters.value.length ? saved : 0;
    await loadChapter(start);
    await consumePendingCite();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "这本书打不开");
  }
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey);
  window.clearInterval(sceneTimer);
  player.stop();
  document.documentElement.dataset.skin = "read";
});
</script>

<template>
  <div class="reader" :class="{ 'scene-visible': sceneVisible }">
    <!-- 黑夜模式的底纹（原「播放模式」那层渐变），与插图背景互不干扰 -->
    <div v-if="skin === 'play'" class="scene-bg" aria-hidden="true"></div>
    <SceneBackground
      :scenes="scenes"
      :image-only="imageOnly"
      :veil="sceneVeil"
      @visible="sceneVisible = $event"
    />

    <header class="reader-head">
      <button class="ghost" @click="router.push({ name: 'shelf' })">
        <el-icon><ArrowLeft /></el-icon>
        书架
      </button>
      <div class="title">
        <b>{{ book?.title ?? "…" }}</b>
        <span v-if="chapterTitle && chapterTitle !== book?.title">· {{ chapterTitle }}</span>
      </div>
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
        :class="{ busy: player.loading }"
        :title="player.loading ? '句子表正在准备' : player.playing ? '暂停（空格）' : '开始朗读（空格）'"
        @click="onPlayClick"
      >
        {{ player.playing ? "❚❚" : "▶" }}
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
      <span class="chip" :class="{ warn: player.mode !== 'edge' }">{{ modeLabel }}</span>
    </footer>

    <el-drawer v-model="tocOpen" title="目录" size="320px" direction="ltr">
      <ChapterToc
        :chapters="chapters"
        :current-idx="current?.idx ?? 0"
        :open="tocOpen"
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
        :loading="loading"
        :image-only="imageOnly"
        :veil="sceneVeil"
        @toggle-image-only="toggleImageOnly"
        @update:veil="setSceneVeil"
        @refresh="() => current && loadScenes(current.idx)"
      />
    </el-drawer>
  </div>
</template>
