<script setup lang="ts">
import { computed, ref, watch } from "vue";

import type { SceneOut } from "@/api/images";
import { useActiveScene } from "@/composables/useActiveScene";

/**
 * 插图背景层（设计 §8.2）：固定铺满、object-fit: cover、带蒙版，永不内联进正文。
 *
 * 两个 <img> 交替淡入：换场景时不出现空窗，也不会因为新图没加载完就闪黑。
 * 目标图没就绪时保持上一张——「宁可不换，也不黑屏」。
 */
const props = defineProps<{
  scenes: SceneOut[];
  enabled: boolean;
}>();

const { activeSeg } = useActiveScene();

const layers = ref<[string, string]>(["", ""]);
const top = ref(0);
const currentId = ref<number | null>(null);
const hasImage = computed(() => layers.value[0] !== "" || layers.value[1] !== "");

/** 当前段落落在哪个场景里；段落号小于第一个场景时算第一幕。 */
const activeScene = computed<SceneOut | null>(() => {
  const list = props.scenes;
  if (!list.length) return null;
  let hit: SceneOut | null = null;
  for (const scene of list) {
    if (scene.seg_start <= activeSeg.value) hit = scene;
    else break;
  }
  return hit ?? list[0];
});

function preload(url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve();
    img.onerror = () => reject(new Error("image failed"));
    img.src = url;
  });
}

async function show(scene: SceneOut | null) {
  const url = scene?.image_url;
  if (!props.enabled || !url || scene === null || scene.id === currentId.value) return;
  try {
    await preload(url);
  } catch {
    return; // 图坏了就留着上一张，不打扰阅读
  }
  const next = top.value === 0 ? 1 : 0;
  layers.value[next] = url;
  // 等一帧：新层得先挂到 DOM 上，opacity 过渡才看得见
  requestAnimationFrame(() => {
    top.value = next;
    currentId.value = scene.id;
  });
}

watch(
  () => [activeScene.value?.id, activeScene.value?.image_url, props.enabled] as const,
  () => {
    if (!props.enabled) return;
    void show(activeScene.value);
  },
  { immediate: true },
);
</script>

<template>
  <div class="scene-layer" :class="{ empty: !hasImage }" aria-hidden="true">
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
  transition: opacity var(--dur-slow) var(--ease-out);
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
  filter: saturate(0.92) contrast(1.02);
  user-select: none;
}
.shot.show {
  opacity: var(--scene-opacity);
}
:global([data-skin="play"]) .shot.show {
  animation: kenburns 26s var(--ease-out) both;
}

.scrim {
  position: absolute;
  inset: 0;
  background: var(--scene-scrim);
  pointer-events: none;
}

@keyframes kenburns {
  from {
    transform: scale(1.02) translate3d(0, 0, 0);
  }
  to {
    transform: scale(1.08) translate3d(0, -1.2%, 0);
  }
}
</style>
