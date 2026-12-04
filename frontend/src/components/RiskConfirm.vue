<script setup lang="ts">
import { ref, watch } from "vue";
import { Close } from "@element-plus/icons-vue";

/**
 * 普通风险提示（例如「自定义音色超过 3 个」）。
 * 与 StrongConfirm 的区别：可以点遮罩/ESC/× 关闭，且支持「不再提醒」。
 */
const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    message: string;
    details?: string[];
    allowSilence?: boolean;
    confirmText?: string;
  }>(),
  { details: () => [], allowSilence: true, confirmText: "我了解，继续" },
);

const emit = defineEmits<{
  (event: "update:open", value: boolean): void;
  (event: "confirm", dontRemind: boolean): void;
  (event: "cancel"): void;
}>();

const dontRemind = ref(false);
watch(
  () => props.open,
  (open) => {
    if (open) dontRemind.value = false;
  },
);

function cancel() {
  emit("cancel");
  emit("update:open", false);
}

function confirm() {
  emit("confirm", dontRemind.value);
  emit("update:open", false);
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="rc-mask" role="dialog" aria-modal="true" @click.self="cancel">
      <section class="rc-box">
        <header class="rc-head">
          <h2>{{ title }}</h2>
          <button class="rc-close" type="button" aria-label="关闭" @click="cancel">
            <el-icon><Close /></el-icon>
          </button>
        </header>
        <p class="rc-message">{{ message }}</p>
        <ul v-if="details.length" class="rc-details">
          <li v-for="(line, index) in details" :key="index">{{ line }}</li>
        </ul>
        <label v-if="allowSilence" class="rc-check">
          <input v-model="dontRemind" type="checkbox" />
          我已了解风险，以后不再提醒
        </label>
        <footer class="rc-actions">
          <button class="ghost" type="button" @click="cancel">取消</button>
          <button class="rc-confirm" type="button" @click="confirm">{{ confirmText }}</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.rc-mask {
  position: fixed;
  inset: 0;
  /* 高于 Element Plus 弹窗，避免被 el-dialog 的遮罩压住 */
  z-index: 3000;
  display: grid;
  place-items: center;
  padding: var(--sp-5);
  background: rgba(8, 7, 6, 0.7);
}

.rc-box {
  width: min(520px, 100%);
  padding: var(--sp-5) var(--sp-6);
  border: 1px solid var(--hair);
  border-radius: var(--radius-lg);
  background: var(--bg);
  color: var(--fg);
  box-shadow: 0 30px 80px -40px rgba(0, 0, 0, 0.6);
}

.rc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.rc-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.2rem;
  letter-spacing: 0.04em;
}

.rc-close {
  border: 0;
  background: none;
  color: var(--fg-3);
  cursor: pointer;
  padding: var(--sp-1);
}

.rc-message {
  margin: var(--sp-3) 0 0;
  color: var(--fg-2);
  line-height: 1.75;
}

.rc-details {
  margin: var(--sp-3) 0 0;
  padding-left: var(--sp-5);
  color: var(--fg-3);
  line-height: 1.9;
  font-size: 0.9rem;
}

.rc-check {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-4);
  color: var(--fg-3);
  font-size: 0.88rem;
  cursor: pointer;
}

.rc-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
  margin-top: var(--sp-5);
}

.rc-confirm {
  padding: 9px 18px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--accent);
  background: var(--accent);
  color: var(--bg);
  cursor: pointer;
}

/* 手机：内边距收一档；内容比屏幕高时要能滚（grid 居中会裁掉顶部） */
@media (max-width: 720px) {
  .rc-mask {
    padding: var(--sp-3);
    overflow-y: auto;
  }
  .rc-box {
    margin: auto;
    padding: var(--sp-4);
  }
  .rc-actions {
    margin-top: var(--sp-4);
  }
  .rc-actions > button {
    flex: 1;
    min-height: 44px;
  }
}
</style>
