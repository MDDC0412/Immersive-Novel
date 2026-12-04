<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";

import { usageApi, type UsageOut } from "@/api/usage";
import { useLatest } from "@/composables/useLatest";

/**
 * 用量面板：预估之外的真实账单。
 * 「未配置单价」的调用在账单里是 0 元，这里不假装它免费——note 里已经写明，
 * 面板只负责把总量与分项摆出来。
 */
const RANGES = [
  { value: "today", label: "今天" },
  { value: "week", label: "近 7 天" },
  { value: "month", label: "近 30 天" },
  { value: "all", label: "全部" },
];

const range = ref("month");
const groupBy = ref<"action" | "kind" | "model">("action");
const data = ref<UsageOut | null>(null);
const loading = ref(false);

const rangeLabel = computed(
  () => RANGES.find((item) => item.value === range.value)?.label ?? "近 30 天",
);

function fromIso(): string | undefined {
  if (range.value === "all") return undefined;
  const now = new Date();
  if (range.value === "today") {
    return new Date(now.getFullYear(), now.getMonth(), now.getDate()).toISOString();
  }
  const days = range.value === "week" ? 7 : 30;
  return new Date(now.getTime() - days * 24 * 3600 * 1000).toISOString();
}

function money(value: number) {
  return `¥${value.toFixed(4)}`;
}

function qtyText(key: string, qty: number) {
  if (key === "llm" || key === "embed") return `${Math.round(qty).toLocaleString()} tokens`;
  if (key === "tts") return `${Math.round(qty).toLocaleString()} 字符`;
  if (key === "image" || key === "upscale") return `${Math.round(qty)} 张`;
  return `${Math.round(qty)} 次`;
}

const latest = useLatest();

async function load() {
  const token = latest.begin();
  const group = groupBy.value;
  loading.value = true;
  try {
    const result = await usageApi.summary({ from: fromIso(), group_by: group });
    // 连续切筛选时，先发的那次可能后到，不能让它盖住新分组
    if (!latest.isLatest(token)) return;
    data.value = result;
  } catch (err) {
    if (!latest.isLatest(token)) return;
    ElMessage.error(err instanceof Error ? err.message : "读取用量失败");
  } finally {
    // 只有最新一次请求负责收尾：旧请求提前落地时不能清掉仍在进行的新请求的加载态
    if (latest.isLatest(token)) loading.value = false;
  }
}

onMounted(() => void load());
</script>

<template>
  <section v-loading="loading" class="up">
    <header class="up-head">
      <div class="up-intro">
        <h2>用量</h2>
        <p class="up-sub">每次真实调用都会记账；单价是调用当时的快照，之后改价不影响历史。</p>
      </div>
      <div class="up-controls">
        <el-radio-group v-model="range" size="small" @change="load">
          <el-radio-button v-for="item in RANGES" :key="item.value" :value="item.value">
            {{ item.label }}
          </el-radio-button>
        </el-radio-group>
        <el-select v-model="groupBy" size="small" class="up-group" @change="load">
          <el-option label="按动作" value="action" />
          <el-option label="按能力" value="kind" />
          <el-option label="按模型" value="model" />
        </el-select>
      </div>
    </header>

    <div class="up-total">
      <span class="up-total-label">{{ rangeLabel }}合计</span>
      <b>{{ money(data?.total ?? 0) }}</b>
      <span class="up-total-note">不含未填单价的调用（它们在明细里按 0 元记）</span>
    </div>

    <div class="up-kinds">
      <article v-for="item in data?.by_kind ?? []" :key="item.key" class="up-kind">
        <span>{{ item.key }}</span>
        <b>{{ money(item.cost) }}</b>
        <small>{{ qtyText(item.key, item.qty) }} · {{ item.calls }} 次调用</small>
      </article>
      <p v-if="!(data?.by_kind ?? []).length" class="up-empty">这个区间还没有调用记录。</p>
    </div>

    <table class="up-table">
      <thead>
        <tr>
          <th>{{ groupBy === "action" ? "动作" : groupBy === "kind" ? "能力" : "模型" }}</th>
          <th>调用次数</th>
          <th>用量</th>
          <th>金额</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in data?.items ?? []" :key="item.key">
          <td>{{ item.key }}</td>
          <td>{{ item.calls }}</td>
          <td>{{ qtyText(groupBy === "kind" ? item.key : "misc", item.qty) }}</td>
          <td>{{ money(item.cost) }}</td>
        </tr>
        <tr v-if="!(data?.items ?? []).length">
          <td colspan="4" class="up-empty">没有数据。</td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<style scoped>
.up-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
}

/* 标题块允许被压窄，别把右侧统计控件挤成竖排 */
.up-intro {
  min-width: 0;
  flex: 1 1 auto;
}

.up-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.3rem;
  letter-spacing: 0.05em;
}

.up-sub {
  margin: var(--sp-1) 0 0;
  color: var(--fg-3);
  font-size: 0.86rem;
}

.up-controls {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

/* 桌面固定 110px 够用；手机上允许被压窄，免得撑出滚动宽度 */
.up-group {
  width: 110px;
  flex: 0 1 110px;
  min-width: 0;
}

.up-total {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  margin: var(--sp-4) 0;
  padding: var(--sp-3) var(--sp-4);
  border-radius: var(--radius-md);
  background: var(--bg-2);
}

.up-total-label {
  color: var(--fg-3);
  font-size: 0.86rem;
}

.up-total b {
  font-size: 1.5rem;
  color: var(--accent);
}

.up-total-note {
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.up-kinds {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: var(--sp-3);
  margin-bottom: var(--sp-4);
}

.up-kind {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-3);
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.up-kind span {
  color: var(--fg-3);
  font-size: var(--fs-micro);
  letter-spacing: 0.08em;
}

.up-kind b {
  font-size: 1.05rem;
}

.up-kind small {
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.up-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.9rem;
}

.up-table th,
.up-table td {
  padding: var(--sp-2) var(--sp-3);
  text-align: left;
  border-bottom: 1px solid var(--hair);
}

.up-table th {
  color: var(--fg-3);
  font-weight: normal;
  font-size: var(--fs-micro);
  letter-spacing: 0.1em;
}

.up-empty {
  padding: var(--sp-4);
  color: var(--fg-3);
  text-align: center;
}

/* 窄屏：标题块与统计控件各占一行。
   断点用 900 而不是 720，理由同 BudgetPanel（内容溢出会撑大 innerWidth）。
   明细表的横滑与 nowrap 由 app.css 的「宽表」一节统一提供。 */
@media (max-width: 900px) {
  .up-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }
  .up-controls {
    flex-wrap: wrap;
    width: 100%;
  }
  .up-total {
    flex-wrap: wrap;
    gap: var(--sp-2);
  }
}
</style>
