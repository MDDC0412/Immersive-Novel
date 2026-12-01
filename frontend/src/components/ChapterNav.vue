<script setup lang="ts">
/**
 * 章节翻页。两处都用它：
 * - 顶部工具条（compact）：随时能翻，不必滑到章末
 * - 正文末尾（默认）：读完一章顺手继续
 */
defineProps<{ canPrev: boolean; canNext: boolean; compact?: boolean }>();
const emit = defineEmits<{ prev: []; next: [] }>();
</script>

<template>
  <div class="chapter-nav" :class="{ compact }">
    <button :disabled="!canPrev" title="上一章（快捷键 [）" @click="emit('prev')">
      ‹<span class="label"> 上一章</span>
    </button>
    <button :disabled="!canNext" title="下一章（快捷键 ]）" @click="emit('next')">
      <span class="label">下一章 </span>›
    </button>
  </div>
</template>
