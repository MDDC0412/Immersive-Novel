<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";

import { booksApi, type Book, type ChapterDetail, type ChapterSummary } from "@/api/books";
import ChapterNav from "@/components/ChapterNav.vue";
import { useAutoCenter } from "@/composables/useAutoCenter";
import { usePlayerStore } from "@/stores/player";

const props = defineProps<{ bookId: number }>();
const router = useRouter();
const player = usePlayerStore();
// 播放时让当前句停在中间（自己扣掉顶栏与播放条，不用 scrollIntoView）
const { suspended: followSuspended, centerCurrent } = useAutoCenter();

const book = ref<Book | null>(null);
const chapters = ref<ChapterSummary[]>([]);
const current = ref<ChapterDetail | null>(null);
const tocOpen = ref(false);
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

async function loadChapter(idx: number) {
  loading.value = true;
  try {
    const detail = await booksApi.chapter(props.bookId, idx);
    current.value = detail;
    localStorage.setItem(`novel:progress:${props.bookId}`, String(idx));
    window.scrollTo({ top: 0, behavior: "smooth" });
    // 句子表在建表后即可播放；音频按需合成
    await player.load(props.bookId, idx, detail.segments);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "章节加载失败");
  } finally {
    loading.value = false;
  }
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
    if (!player.playing) return;
    requestAnimationFrame(() => centerCurrent());
  },
);

// 开始播放时先归位一次，避免从半路开播却不在视野里
watch(
  () => player.playing,
  (playing) => {
    if (playing) requestAnimationFrame(() => centerCurrent());
  },
);

watch(skin, applySkin);

onMounted(async () => {
  applySkin();
  document.documentElement.style.setProperty("--fs-body-read", `${fontSize.value}px`);
  window.addEventListener("keydown", onKey);
  try {
    book.value = await booksApi.get(props.bookId);
    chapters.value = await booksApi.chapters(props.bookId);
    const saved = Number(localStorage.getItem(`novel:progress:${props.bookId}`) ?? "0");
    const start = Number.isFinite(saved) && saved < chapters.value.length ? saved : 0;
    await loadChapter(start);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "这本书打不开");
  }
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey);
  player.stop();
  document.documentElement.dataset.skin = "read";
});
</script>

<template>
  <div class="reader">
    <div v-if="skin === 'play'" class="scene-bg" aria-hidden="true"></div>

    <header class="reader-head">
      <button class="ghost" @click="router.push({ name: 'shelf' })">← 书架</button>
      <div class="title">
        <b>{{ book?.title ?? "…" }}</b>
        <span v-if="chapterTitle && chapterTitle !== book?.title">· {{ chapterTitle }}</span>
      </div>
      <div class="tools">
        <ChapterNav compact :can-prev="canPrev" :can-next="canNext" @prev="go(-1)" @next="go(1)" />
        <button class="ghost" @click="tocOpen = true">目录</button>
        <button class="ghost" @click="bumpFont">
          A{{ fontSize > 19 ? "＋" : "" }}
        </button>
        <button class="ghost" :class="{ on: skin === 'play' }" @click="toggleSkin">
          {{ skin === "read" ? "播放皮肤" : "阅读皮肤" }}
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

        <article class="prose">
          <p v-for="seg in current?.segments ?? []" :key="seg.idx">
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
      <button class="disc" :disabled="!player.total" @click="player.toggle()">
        {{ player.playing ? "❚❚" : "▶" }}
      </button>
      <div
        class="now"
        role="button"
        tabindex="0"
        :title="followSuspended ? '跟随已暂停，点一下回到当前句' : '回到当前句'"
        @click="centerCurrent()"
        @keydown.enter="centerCurrent()"
      >
        <b>{{ chapterTitle }}</b>
        <span>
          {{ player.idx + 1 }} / {{ player.total || 0 }} 句 · {{ modeLabel }}
          <em v-if="followSuspended" class="follow-hint">跟随已暂停</em>
        </span>
      </div>
      <div class="ctrl">
        <button :disabled="player.idx <= 0" @click="player.prev()">上一句</button>
        <button :disabled="player.idx + 1 >= player.total" @click="player.next()">下一句</button>
        <select :value="player.rate" @change="player.setRate(Number(($event.target as HTMLSelectElement).value))">
          <option :value="0.8">0.8×</option>
          <option :value="1">1.0×</option>
          <option :value="1.25">1.25×</option>
          <option :value="1.5">1.5×</option>
          <option :value="1.75">1.75×</option>
          <option :value="2">2.0×</option>
          <option :value="2.5">2.5×</option>
          <option :value="3">3.0×</option>
        </select>
      </div>
      <span class="chip" :class="{ warn: player.mode !== 'edge' }">{{ modeLabel }}</span>
    </footer>

    <el-drawer v-model="tocOpen" title="目录" size="320px" direction="ltr">
      <ul class="toc">
        <li
          v-for="chapter in chapters"
          :key="chapter.id"
          :class="{ active: chapter.idx === current?.idx }"
          @click="loadChapter(chapter.idx), (tocOpen = false)"
        >
          <span class="idx">{{ chapter.idx + 1 }}</span>
          <span class="name">{{ chapter.title }}</span>
        </li>
      </ul>
    </el-drawer>
  </div>
</template>
