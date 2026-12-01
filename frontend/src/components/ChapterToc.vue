<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";

import type { ChapterSummary } from "@/api/books";

/**
 * 章节目录：搜索 + 按章号跳转。
 *
 * 剑来 1221 章、三体 72 章——全量列出来只能靠滚。所以：
 * 1. 顶部一个输入框：既能按标题搜索，也能直接输入章号跳转（纯数字按章号处理）；
 * 2. 列表最多渲染 `MAX_ROWS` 条，避免上千个 DOM 节点把抽屉拖卡；
 * 3. 每次打开自动滚到当前章，不用自己找。
 */
const props = defineProps<{ chapters: ChapterSummary[]; currentIdx: number; open: boolean }>();
const emit = defineEmits<{ select: [idx: number] }>();

const MAX_ROWS = 300;

const query = ref("");
const listEl = ref<HTMLElement | null>(null);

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

const shown = computed(() => filtered.value.slice(0, MAX_ROWS));
const overflow = computed(() => Math.max(0, filtered.value.length - MAX_ROWS));

function pick(chapter: ChapterSummary) {
  emit("select", chapter.idx);
}

/** 回车：能对上章号就直接跳，否则跳第一条匹配。 */
function onEnter() {
  if (!keyword.value) return;
  const hit = filtered.value[0];
  if (hit) pick(hit);
}

watch(
  () => props.open,
  async (open) => {
    if (!open) return;
    query.value = "";
    await nextTick();
    // 打开时滚到当前章，省得自己在上千条里找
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

    <ul ref="listEl" class="toc">
      <li
        v-for="chapter in shown"
        :key="chapter.id"
        :class="{ active: chapter.idx === currentIdx }"
        @click="pick(chapter)"
      >
        <span class="idx">{{ chapter.idx + 1 }}</span>
        <span class="name">{{ chapter.title }}</span>
      </li>
    </ul>

    <p v-if="!filtered.length" class="toc-empty">没有匹配的章节。换个关键词，或直接输入章号。</p>
    <p v-else-if="overflow" class="toc-empty">
      还有 {{ overflow }} 条未列出，输入更多字缩小范围。
    </p>
  </div>
</template>
