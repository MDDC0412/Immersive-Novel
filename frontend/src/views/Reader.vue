<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";

import { booksApi, type Book, type ChapterDetail, type ChapterSummary } from "@/api/books";

const props = defineProps<{ bookId: number }>();
const router = useRouter();

const book = ref<Book | null>(null);
const chapters = ref<ChapterSummary[]>([]);
const current = ref<ChapterDetail | null>(null);
const tocOpen = ref(false);
const skin = ref<"read" | "play">("read");
const fontSize = ref(19);
const loading = ref(false);

const progressKey = computed(() => `novel:progress:${props.bookId}`);
const chapterTitle = computed(() => current.value?.title ?? "");
const totalChapters = computed(() => chapters.value.length);
const canPrev = computed(() => (current.value?.idx ?? 0) > 0);
const canNext = computed(() => (current.value?.idx ?? 0) < totalChapters.value - 1);

function applySkin() {
  document.documentElement.dataset.skin = skin.value;
}

function applyFontSize() {
  document.documentElement.style.setProperty("--fs-body-read", `${fontSize.value}px`);
}

async function loadChapter(idx: number) {
  loading.value = true;
  try {
    current.value = await booksApi.chapter(props.bookId, idx);
    localStorage.setItem(progressKey.value, String(idx));
    window.scrollTo({ top: 0, behavior: "smooth" });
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

onMounted(async () => {
  applySkin();
  applyFontSize();
  try {
    book.value = await booksApi.get(props.bookId);
    chapters.value = await booksApi.chapters(props.bookId);
    const saved = Number(localStorage.getItem(progressKey.value) ?? "0");
    const start = Number.isFinite(saved) && saved < chapters.value.length ? saved : 0;
    await loadChapter(start);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "这本书打不开");
  }
});

onBeforeUnmount(() => {
  document.documentElement.dataset.skin = "read";
});

watch(skin, applySkin);
watch(fontSize, applyFontSize);
</script>

<template>
  <div class="reader" :class="`skin-${skin}`">
    <div v-if="skin === 'play'" class="scene-bg" aria-hidden="true"></div>

    <header class="reader-head">
      <button class="ghost" @click="router.push({ name: 'shelf' })">← 书架</button>
      <div class="title">
        <b>{{ book?.title ?? "…" }}</b>
        <span v-if="chapterTitle && chapterTitle !== book?.title">· {{ chapterTitle }}</span>
      </div>
      <div class="tools">
        <button class="ghost" @click="tocOpen = true">目录</button>
        <button class="ghost" title="字号" @click="fontSize = fontSize >= 23 ? 17 : fontSize + 2">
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
          <p v-for="seg in current?.segments ?? []" :key="seg.idx" :class="{ quote: seg.kind === 'quote' }">
            {{ seg.text }}
          </p>
        </article>

        <nav class="pager">
          <button :disabled="!canPrev" @click="go(-1)">上一章</button>
          <button :disabled="!canNext" @click="go(1)">下一章</button>
        </nav>
      </div>
    </main>

    <footer v-if="skin === 'play'" class="player">
      <button class="disc" disabled title="朗读将在 M2 开放">▶</button>
      <div class="now">
        <b>{{ chapterTitle }}</b>
        <span>朗读模块将在 M2 接入 TTS，这里先展示播放态</span>
      </div>
      <span class="chip warn">TTS 未配置</span>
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
