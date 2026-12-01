<script setup lang="ts">
import { computed, ref, watch } from "vue";

import type { SceneOut } from "@/api/images";
import { useActiveScene } from "@/composables/useActiveScene";

/**
 * 插图背景层（设计 §8.2）。
 *
 * 规则（2026-12-01 按用户口径调整）：
 * - 「钩子」= 当前可视段落落在某个场景的 [seg_start, seg_end] 区间里；
 *   钩子出现时图片直接当背景，钩子结束后回到正常背景。
 * - 「仅图片背景」打开后，图片一直留着（用最近一个已触发的场景），
 *   直到下一个钩子换了新图；新图没就绪时保持上一张，不闪黑。
 * - 图片不跟白天/黑夜主题联动：主题只决定蒙版颜色，正文照旧用当前主题。
 * - 不做任何放大/推拉动画（用户明确不要）。
 */
const props = defineProps<{
  scenes: SceneOut[];
  enabled: boolean;
  imageOnly: boolean;
}>();

const emit = defineEmits<{ active: [visible: boolean] }>();

const { activeSeg } = useActiveScene();

const layers = ref<[string, string]>(["", ""]);
const top = ref(0);
const currentId = ref<number | null>(null);
const hasImage = computed(() => layers.value[0] !== "" || layers.value[1] !== "");

/** 已经开始的最近一幕；还没进入第一幕时为 null。 */
const started = computed<SceneOut | null>(() => {
  if (!props.enabled || !props.scenes.length) return null;
  let hit: SceneOut | null = null;
  for (const scene of props.scenes) {
    if (scene.seg_start <= activeSeg.value) hit = scene;
    else break;
  }
  return hit;
});

/** 当前段落是否还在这一幕的区间里（离开 = 钩子结束）。 */
const inHook = computed(() => {
  const scene = started.value;
  if (scene === null) return false;
  return activeSeg.value <= scene.seg_end;
});

/** 该不该显示图：正常模式只在钩子内；仅图片背景模式一直保留。 */
const shown = computed(() => {
  if (!props.enabled) return false;
  return props.imageOnly ? started.value !== null : inHook.value;
});

/** 钩子/保留模式下要展示的那一幕。 */
const target = computed<SceneOut | null>(() => (shown.value ? started.value : null));

function preload(url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve();
    img.onerror = () => reject(new Error("image failed"));
    img.src = url;
  });
}

async function swap(scene: SceneOut | null) {
  const url = scene?.image_url;
  if (!url || scene === null || scene.id === currentId.value) return;
  try {
    await preload(url);
  } catch {
    return; // 图坏了就留着上一张，不打扰阅读
  }
  const next = top.value === 0 ? 1 : 0;
  layers.value[next] = url;
  requestAnimationFrame(() => {
    top.value = next;
    currentId.value = scene.id;
  });
}

watch(
  () => [target.value?.id, target.value?.image_url, props.enabled, props.imageOnly] as const,
  () => void swap(target.value),
  { immediate: true },
);

// 交给阅读器决定「淡化 UI」的时机
watch(shown, (value) => emit("active", value), { immediate: true });
</script>

<template>
  <div
    class="scene-layer"
    :class="{ on: shown, empty: !hasImage, only: imageOnly }"
    aria-hidden="true"
  >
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
    <div class="scrim"></div>
  </div>
</template>

<style scoped>
/* 背景层不吃事件：正文照样能选、能滚、能点引用角标 */
.scene-layer {
  position: fixed;
  inset: 0;
  z-index: var(--z-scene);
  overflow: hidden;
  pointer-events: none;
  background: var(--bg);
  mix-blend-mode: var(--scene-blend);
  opacity: 0;
  transition: opacity var(--dur-slow) var(--ease-out);
}
.scene-layer.on {
  opacity: 1;
}
.scene-layer.empty {
  background: transparent;
}
:global([data-skin="play"]) .scene-layer.empty {
  background:
    radial-gradient(70% 50% at 70% 12%, rgba(214, 176, 114, 0.18), transparent 60%),
    linear-gradient(180deg, #0a1420 0%, #122234 45%, #070a0d 100%);
}

.shot {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  opacity: 0;
  transition: opacity var(--dur-slow) var(--ease-out);
  filter: saturate(0.94) contrast(1.02);
  user-select: none;
  /* 不要任何放大/推拉：图片静止铺满即可 */
}
.shot.show {
  opacity: var(--scene-opacity);
}

.scrim {
  position: absolute;
  inset: 0;
  background: var(--scene-scrim);
  pointer-events: none;
}
</style>
