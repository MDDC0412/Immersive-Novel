<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { ElInput } from "element-plus";

/**
 * 强确认（AGENTS/设计 §9.2）：
 * - 遮罩点击、ESC、右上角 × 都关不掉；只有「取消 / 确认继续」。
 * - 必须手打约定的短语（默认「我已知晓风险」），确认按钮才可用。
 * - 不提供「不再提醒」；每次触发都要重新输入。
 */
const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    message?: string;
    details?: string[];
    phrase?: string;
    confirmText?: string;
    danger?: boolean;
  }>(),
  {
    message: "",
    details: () => [],
    phrase: "我已知晓风险",
    confirmText: "确认继续",
    danger: true,
  },
);

const emit = defineEmits<{
  (event: "update:open", value: boolean): void;
  (event: "confirm"): void;
  (event: "cancel"): void;
}>();

const typed = ref("");
const inputRef = ref<InstanceType<typeof ElInput> | null>(null);
const matched = computed(() => typed.value.trim() === props.phrase);

watch(
  () => props.open,
  async (open) => {
    if (!open) return;
    typed.value = "";
    await nextTick();
    inputRef.value?.focus();
  },
);

function cancel() {
  emit("cancel");
  emit("update:open", false);
}

function confirm() {
  if (!matched.value) return;
  emit("confirm");
  emit("update:open", false);
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="sc-mask" role="dialog" aria-modal="true" :aria-label="title">
      <section class="sc-box">
        <header class="sc-head">
          <h2>{{ title }}</h2>
          <span class="sc-lock">需手动确认</span>
        </header>

        <p v-if="message" class="sc-message">{{ message }}</p>
        <ul v-if="details.length" class="sc-details">
          <li v-for="(line, index) in details" :key="index">{{ line }}</li>
        </ul>

        <p class="sc-hint">
          这是可能产生大额账单的操作。请在下方输入
          <b>{{ phrase }}</b>
          后才可继续。
        </p>
        <ElInput
          ref="inputRef"
          v-model="typed"
          :placeholder="phrase"
          size="large"
          autocomplete="off"
        />

        <footer class="sc-actions">
          <button class="ghost" type="button" @click="cancel">取消</button>
          <button
            class="sc-confirm"
            type="button"
            :class="{ danger, ready: matched }"
            :disabled="!matched"
            @click="confirm"
          >
            {{ confirmText }}
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.sc-mask {
  position: fixed;
  inset: 0;
  /* 必须高于 Element Plus 的弹窗/遮罩（2000 左右），否则会被父级 el-dialog 盖住 */
  z-index: 3000;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background: rgba(8, 7, 6, 0.72);
  backdrop-filter: blur(3px);
}

.sc-box {
  width: min(560px, 100%);
  padding: var(--sp-6);
  border: 1px solid var(--hair);
  border-radius: var(--radius-lg);
  background: var(--bg);
  color: var(--fg);
  box-shadow: 0 30px 80px -40px rgba(0, 0, 0, 0.65);
}

.sc-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--sp-3);
}

.sc-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.35rem;
  letter-spacing: 0.06em;
}

.sc-lock {
  font-size: var(--fs-micro);
  letter-spacing: var(--ls-ui);
  color: var(--accent);
  border: 1px solid var(--accent);
  border-radius: var(--radius-pill);
  padding: 2px 8px;
  white-space: nowrap;
}

.sc-message {
  margin: var(--sp-3) 0 0;
  color: var(--fg-2);
  line-height: 1.7;
}

.sc-details {
  margin: var(--sp-3) 0 0;
  padding: var(--sp-3) var(--sp-4) var(--sp-3) var(--sp-6);
  border-radius: var(--radius-md);
  background: var(--bg-2);
  color: var(--fg-2);
  line-height: 1.9;
  font-size: 0.92rem;
}

.sc-hint {
  margin: var(--sp-4) 0 var(--sp-2);
  color: var(--fg-3);
  font-size: 0.9rem;
  line-height: 1.7;
}

.sc-hint b {
  color: var(--accent);
  letter-spacing: 0.08em;
}

.sc-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
  margin-top: var(--sp-5);
}

.sc-confirm {
  min-width: 132px;
  padding: 10px 18px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--hair);
  background: var(--bg-2);
  color: var(--fg-3);
  cursor: not-allowed;
  transition: all var(--dur-fast) var(--ease-out);
}

.sc-confirm.danger.ready {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--bg);
  cursor: pointer;
}

/* 手机：内边距收一档；内容比屏幕高时要能滚（grid 居中会把顶部裁掉，
   用 margin:auto 居中才能滚到第一行） */
@media (max-width: 720px) {
  .sc-mask {
    padding: var(--sp-3);
    overflow-y: auto;
  }
  .sc-box {
    margin: auto;
    padding: var(--sp-4);
  }
  .sc-details {
    padding-left: var(--sp-4);
  }
  .sc-actions {
    margin-top: var(--sp-4);
  }
  .sc-actions > button {
    flex: 1;
    min-height: 44px;
  }
}
</style>
