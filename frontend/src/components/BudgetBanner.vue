<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { WarningFilled } from "@element-plus/icons-vue";

import { usageApi, type BudgetStatus } from "@/api/usage";

/**
 * 预算横幅：超限必须**看得见**，不允许静默停摆。
 * 挂在 App 里，任何页面都能看到；60 秒轮询一次，恢复后自动消失。
 */
const router = useRouter();
const status = ref<BudgetStatus | null>(null);
const resuming = ref(false);
let timer: number | undefined;

const visible = computed(() => {
  const value = status.value;
  if (!value) return false;
  return Boolean(value.guard?.blocked) || (value.paused_total ?? 0) > 0;
});

const reasons = computed(() => status.value?.guard?.reasons ?? []);
const pausedKinds = computed(() =>
  Object.entries(status.value?.paused_jobs ?? {})
    .map(([kind, count]) => `${kind} × ${count}`)
    .join("、"),
);

async function load() {
  try {
    status.value = await usageApi.status();
  } catch {
    // 预算接口失败不该挡住阅读：静默即可，下一轮再试
  }
}

async function resume() {
  resuming.value = true;
  try {
    const result = await usageApi.resume();
    ElMessage.success(
      result.resumed
        ? `已恢复 ${result.resumed} 个任务`
        : "当前没有可恢复的任务；可能是预算仍超限，或还没到新周期",
    );
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "恢复失败");
  } finally {
    resuming.value = false;
  }
}

onMounted(() => {
  void load();
  timer = window.setInterval(() => void load(), 60_000);
});
onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer);
});
</script>

<template>
  <div v-if="visible" class="budget-banner" role="status">
    <el-icon class="bb-icon"><WarningFilled /></el-icon>
    <div class="bb-text">
      <b>预算已超限</b>
      <span v-if="reasons.length">：{{ reasons.join("；") }}</span>
      <span v-if="pausedKinds">。已暂停：{{ pausedKinds }}</span>
    </div>
    <div class="bb-actions">
      <button class="ghost" @click="router.push({ name: 'usage' })">查看 / 调整预算</button>
      <button class="ghost" :disabled="resuming" @click="resume">
        {{ resuming ? "恢复中…" : "一键恢复" }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.budget-banner {
  position: sticky;
  top: 0;
  z-index: calc(var(--z-chrome) + 1);
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-4);
  background: color-mix(in srgb, var(--accent) 14%, var(--bg));
  border-bottom: 1px solid var(--accent);
  color: var(--fg);
  font-size: 0.9rem;
}

.bb-icon {
  color: var(--accent);
  flex: none;
}

.bb-text {
  flex: 1;
  line-height: 1.5;
}

.bb-actions {
  display: flex;
  gap: var(--sp-2);
  flex: none;
}
</style>
