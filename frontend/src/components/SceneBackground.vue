<script setup lang="ts">
import { computed, ref, watch } from "vue";

import type { SceneOut } from "@/api/images";
import { useActiveScene } from "@/composables/useActiveScene";
import { useLatest } from "@/composables/useLatest";

/**
 * 插图背景层（设计 §8.2，2026-12-01 晚按用户口径再改）。
 *
 * 规则：
 * - **默认不出图**：普通阅读/播放就是原来的背景。
 * - 只有打开「仅图片背景」才显示图，并把悬浮 UI 淡化。
 * - 显示的是「最近一个已触发的钩子（场景）」的图；下一个钩子到了就换图，
 *   新图还没就绪时保持上一张，不闪黑。
 * - 图片静止铺满，不做任何放大/推拉；蒙版强度由用户调（veil 0–100）。
 * - 正文始终用当前白天/黑夜主题，图片不改变文字配色。
 */
const props = defineProps<{
  scenes: SceneOut[];
  imageOnly: boolean;
  /** 蒙版强度 0–100：越大图越淡、正文越清楚。 */
  veil: number;
}>();

const emit = defineEmits<{ visible: [value: boolean] }>();

const { activeSeg } = useActiveScene();

const layers = ref<[string, string]>(["", ""]);
const top = ref(0);
const currentId = ref<number | null>(null);

/** 已经开始的最近一幕（「仅图片背景」用它，所以图片会一直留着）。 */
const started = computed<SceneOut | null>(() => {
  if (!props.scenes.length) return null;
  let hit: SceneOut | null = null;
  for (const scene of props.scenes) {
    if (scene.seg_start <= activeSeg.value) hit = scene;
    else break;
  }
  return hit;
});

const shown = computed(() => props.imageOnly && started.value !== null);

function preload(url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve();
    img.onerror = () => reject(new Error("image failed"));
    img.src = url;
  });
}

const latest = useLatest();

async function swap(scene: SceneOut | null) {
  const url = scene?.image_url;
  if (!url || scene === null || scene.id === currentId.value) return;
  const token = latest.begin();
  try {
    await preload(url);
  } catch {
    return; // 图坏了就留着上一张
  }
  // 预加载期间可能已经换到别的场景，旧图不能盖上来。
  // 光比序号不够：回滚滚动会让「更早的场景」成为最新一次调用，所以再核对一次当前目标。
  if (!latest.isLatest(token)) return;
  if (started.value?.id !== scene.id || started.value?.image_url !== url) return;
  const next = top.value === 0 ? 1 : 0;
  layers.value[next] = url;
  requestAnimationFrame(() => {
    top.value = next;
    currentId.value = scene.id;
  });
}

watch(
  () => [started.value?.id, started.value?.image_url, props.imageOnly] as const,
  () => void swap(started.value),
  { immediate: true },
);

// 真的有一张图铺上去了才通知阅读器淡化 UI
watch(
  () => shown.value && currentId.value !== null,
  (value) => emit("visible", value),
  { immediate: true },
);
</script>

<template>
  <div class="scene-layer" :class="{ on: shown }" aria-hidden="true">
    <img
      v-for="(src, index) in layers"
      :key="index"
      class="shot"
      :class="{ show: index === top && src }"
      :src="src || undefined"
      alt=""
      decoding="async"
      draggable="false"
    />
    <div class="scrim" :style="{ opacity: Math.min(100, Math.max(0, veil)) / 100 }"></div>
  </div>
</template>

<style scoped>
.scene-layer {
  position: fixed;
  inset: 0;
  z-index: var(--z-scene);
  overflow: hidden;
  pointer-events: none;
  background: var(--bg);
  opacity: 0;
  transition: opacity var(--dur-slow) var(--ease-out);
}
.scene-layer.on {
  opacity: 1;
}

.shot {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  opacity: 0;
  transition: opacity var(--dur-slow) var(--ease-out);
  filter: saturate(0.96) contrast(1.02);
  user-select: none;
}
.shot.show {
  opacity: 1;
}

/* 蒙版颜色随白天/黑夜主题走；强度由用户用 veil 调 */
.scrim {
  position: absolute;
  inset: 0;
  background: var(--scene-scrim);
  pointer-events: none;
}
</style>
