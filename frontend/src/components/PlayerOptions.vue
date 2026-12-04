<script setup lang="ts">
import { onBeforeUnmount, watch } from "vue";

/**
 * 播放选项面板（手机上才出现）。
 *
 * 为什么需要它：播放条在 320–430px 宽的手机上放不下 9 个控件，
 * 之前把「更新书签 / 预生成本章 / 连播 / 跟随」塞进横向滚动区——
 * 结果这些按钮在屏幕外，而文案还在说「跟随已暂停」，等于没法操作。
 *
 * 现在播放条只留最常用的：播放/暂停、上一句、下一句、朗读方式、语速；
 * 其余低频但重要的收进这个底部面板，一眼看得全，也不用猜有没有更多。
 */
const props = defineProps<{
  open: boolean;
  /** 书签名（章 · 第几段），让「更新书签」点下去之前就知道会记在哪。 */
  bookmarkWhere: string;
  autoNext: boolean;
  following: boolean;
  imageOnly: boolean;
  prefetching: boolean;
  ttsProgress: number;
}>();

const emit = defineEmits<{
  "update:open": [value: boolean];
  bookmark: [];
  prefetch: [];
  "toggle-auto-next": [];
  "toggle-follow": [];
  "toggle-image-only": [];
}>();

function close() {
  emit("update:open", false);
}

/** Esc 关闭：手机上有键盘时（平板外接键盘）符合习惯。 */
function onKey(event: KeyboardEvent) {
  if (event.key === "Escape") close();
}

watch(
  () => props.open,
  (open) => {
    // 打开时锁住背景滚动，关闭时解开（面板本身不需要滚）
    document.body.style.overflow = open ? "hidden" : "";
    if (open) window.addEventListener("keydown", onKey);
    else window.removeEventListener("keydown", onKey);
  },
);

onBeforeUnmount(() => {
  document.body.style.overflow = "";
  window.removeEventListener("keydown", onKey);
});
</script>

<template>
  <Teleport to="body">
    <Transition name="po">
      <div v-if="open" class="po-mask" @click.self="close">
        <section class="po-sheet" role="dialog" aria-modal="true" aria-label="播放选项">
          <div class="po-grip" />
          <h3 class="po-title">播放选项</h3>

          <button class="po-row" type="button" @click="emit('bookmark')">
            <span>
              更新书签
              <em>把「{{ bookmarkWhere }}」记为进度，可往回改</em>
            </span>
            <span class="po-arrow">›</span>
          </button>

          <button
            class="po-row"
            type="button"
            :disabled="prefetching"
            @click="emit('prefetch')"
          >
            <span>
              预生成本章
              <em>先把整章合成好，之后播放不用再等</em>
            </span>
            <span class="po-state">
              {{ prefetching ? (ttsProgress ? `${ttsProgress}%` : "进行中…") : "" }}
            </span>
          </button>

          <button
            class="po-row"
            type="button"
            :class="{ on: autoNext }"
            @click="emit('toggle-auto-next')"
          >
            <span>
              自动连播
              <em>一章播完自动接下一章</em>
            </span>
            <span class="po-state">{{ autoNext ? "已开" : "已关" }}</span>
          </button>

          <button
            class="po-row"
            type="button"
            :class="{ on: following }"
            @click="emit('toggle-follow')"
          >
            <span>
              朗读跟随
              <em>让正在读的那一句自动停在屏幕中间</em>
            </span>
            <span class="po-state">{{ following ? "已开" : "已暂停" }}</span>
          </button>

          <button
            class="po-row"
            type="button"
            :class="{ on: imageOnly }"
            @click="emit('toggle-image-only')"
          >
            <span>
              仅图片背景
              <em>用插图当背景，直到下一个场景换图</em>
            </span>
            <span class="po-state">{{ imageOnly ? "已开" : "已关" }}</span>
          </button>

          <button class="po-close" type="button" @click="close">关闭</button>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.po-mask {
  position: fixed;
  inset: 0;
  z-index: var(--z-overlay);
  display: flex;
  align-items: flex-end;
  background: rgba(8, 7, 6, 0.46);
}

.po-sheet {
  width: 100%;
  max-height: 82dvh;
  overflow-y: auto;
  padding: var(--sp-2) var(--sp-4) calc(var(--sp-4) + var(--safe-bottom));
  border-top: 1px solid var(--hair);
  border-radius: var(--radius-lg) var(--radius-lg) 0 0;
  background: var(--bg);
  color: var(--fg);
  box-shadow: var(--shadow);
}

/* 抓手：告诉用户「这是从底部拉起来的」，不必再画关闭图标 */
.po-grip {
  width: 38px;
  height: 4px;
  margin: var(--sp-1) auto var(--sp-3);
  border-radius: var(--radius-pill);
  background: var(--hair);
}

.po-title {
  margin: 0 0 var(--sp-2);
  font-family: var(--font-kai);
  font-weight: 400;
  font-size: 1.05rem;
  letter-spacing: 0.1em;
}

.po-row {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  min-height: 52px;
  padding: var(--sp-2) 0;
  border: 0;
  border-bottom: 1px solid var(--hair);
  background: none;
  color: var(--fg);
  font-family: var(--font-ui);
  font-size: 14px;
  text-align: left;
  cursor: pointer;
}

.po-row:last-of-type {
  border-bottom: 0;
}

.po-row:disabled {
  opacity: 0.55;
  cursor: progress;
}

.po-row em {
  display: block;
  margin-top: 3px;
  font-style: normal;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--fg-3);
}

.po-state {
  flex: none;
  font-size: 12px;
  color: var(--fg-3);
  font-variant-numeric: tabular-nums;
}

.po-row.on .po-state {
  color: var(--accent);
}

.po-arrow {
  flex: none;
  color: var(--fg-3);
  font-size: 18px;
}

.po-close {
  width: 100%;
  min-height: 46px;
  margin-top: var(--sp-3);
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: none;
  color: var(--fg-2);
  font-family: var(--font-ui);
  font-size: 13px;
  letter-spacing: 0.1em;
  cursor: pointer;
}

.po-close:hover {
  border-color: var(--accent);
  color: var(--accent);
}

/* 从底部推上来；减少动效偏好由 tokens.css 的全局规则压掉 */
.po-enter-active,
.po-leave-active {
  transition: opacity var(--dur-fast) var(--ease-out);
}
.po-enter-active .po-sheet,
.po-leave-active .po-sheet {
  transition: transform var(--dur-mid) var(--ease-out);
}
.po-enter-from,
.po-leave-to {
  opacity: 0;
}
.po-enter-from .po-sheet,
.po-leave-to .po-sheet {
  transform: translateY(100%);
}
</style>
