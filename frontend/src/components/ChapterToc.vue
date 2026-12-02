<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import type { ChapterSummary } from "@/api/books";

/**
 * 章节目录：搜索 + 按章号跳转。
 *
 * 剑来 1221 章、三体 72 章——全量 DOM 一次渲染会卡，所以：
 * 1. 顶部一个输入框：既能按标题搜索，也能直接输入章号跳转（纯数字按章号处理）；
 * 2. 列表**分批懒加载**（滚到底再续 200 条），不截断、不提示「还有 N 条未列出」；
 * 3. 每次打开自动滚到当前章，不用自己找。
 */
const props = defineProps<{
  chapters: ChapterSummary[];
  currentIdx: number;
  open: boolean;
  /** 章节 id → 「当前音色已合成句数 / 总句数」，用于把预生成好的章加粗。 */
  audioStats?: Record<number, { ready: number; total: number }>;
}>();
const emit = defineEmits<{ select: [idx: number] }>();

function audioOf(chapter: ChapterSummary): { ready: number; total: number } {
  return props.audioStats?.[chapter.id] ?? { ready: 0, total: 0 };
}

/** 每批渲染条数：首屏够快，滚动起来也不会一直等。 */
const BATCH = 200;

const query = ref("");
const listEl = ref<HTMLElement | null>(null);
const visibleCount = ref(BATCH);

const keyword = computed(() => query.value.trim());
const asNumber = computed(() => (/^\d+$/.test(keyword.value) ? Number(keyword.value) : null));

const filtered = computed(() => {
  const chapters = props.chapters;
  if (!keyword.value) return chapters;

  // 纯数字优先当章号：用户想「跳到 512 章」时不该被标题里的数字干扰
  if (asNumber.value !== null) {
    const target = chapters.filter((chapter) => chapter.idx + 1 === asNumber.value);
    const rest = chapters.filter(
      (chapter) => chapter.idx + 1 !== asNumber.value && chapter.title.includes(keyword.value),
    );
    if (target.length) return [...target, ...rest];
  }
  return chapters.filter((chapter) => chapter.title.includes(keyword.value));
});

const shown = computed(() => filtered.value.slice(0, visibleCount.value));

function pick(chapter: ChapterSummary) {
  emit("select", chapter.idx);
}

/** 回车：能对上章号就直接跳，否则跳第一条匹配。 */
function onEnter() {
  if (!keyword.value) return;
  const hit = filtered.value[0];
  if (hit) pick(hit);
}

/** 滚到底部附近就再放一批出来（懒加载，不截断列表）。 */
function onScroll() {
  const el = listEl.value;
  if (!el) return;
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
    if (visibleCount.value < filtered.value.length) {
      visibleCount.value = Math.min(filtered.value.length, visibleCount.value + BATCH);
    }
  }
}

watch(keyword, () => {
  visibleCount.value = BATCH;
  listEl.value?.scrollTo({ top: 0 });
});

watch(
  () => props.open,
  async (open) => {
    if (!open) return;
    query.value = "";
    visibleCount.value = BATCH;
    await nextTick();
    // 当前章可能在第一批之外：先把它放出来，再滚过去
    const activeIndex = filtered.value.findIndex((chapter) => chapter.idx === props.currentIdx);
    if (activeIndex >= visibleCount.value) {
      visibleCount.value = Math.min(filtered.value.length, activeIndex + 50);
      await nextTick();
    }
    listEl.value
      ?.querySelector<HTMLElement>(".active")
      ?.scrollIntoView({ block: "center", behavior: "auto" });
  },
);
</script>

<template>
  <div class="toc-panel">
    <div class="toc-search">
      <input
        v-model="query"
        type="search"
        placeholder="搜索标题，或输入章号后回车跳转"
        aria-label="搜索章节"
        @keydown.enter.prevent="onEnter"
      />
      <span class="toc-meta">
        共 {{ chapters.length }} 章<template v-if="keyword"> · 匹配 {{ filtered.length }}</template>
      </span>
    </div>

    <ul ref="listEl" class="toc" @scroll.passive="onScroll">
      <li
        v-for="chapter in shown"
        :key="chapter.id"
        :class="{ active: chapter.idx === currentIdx }"
        @click="pick(chapter)"
      >
        <span class="idx">{{ chapter.idx + 1 }}</span>
        <span class="name" :class="{ prefetched: audioOf(chapter).ready > 0 }">
          {{ chapter.title }}
        </span>
        <span
          v-if="audioOf(chapter).ready > 0"
          class="toc-audio"
          :title="`当前音色已合成 ${audioOf(chapter).ready}/${audioOf(chapter).total} 句`"
        >
          {{
            audioOf(chapter).ready >= audioOf(chapter).total &&
            audioOf(chapter).total > 0
              ? "已预生成"
              : `${audioOf(chapter).ready}/${audioOf(chapter).total}`
          }}
        </span>
      </li>
    </ul>

    <p v-if="!filtered.length" class="toc-empty">没有匹配的章节。换个关键词，或直接输入章号。</p>
  </div>
</template>
