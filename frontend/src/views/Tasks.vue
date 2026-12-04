<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { ArrowLeft, RefreshRight, VideoPause, VideoPlay } from "@element-plus/icons-vue";

import { booksApi, type Job, type JobList } from "@/api/books";
import GithubLink from "@/components/GithubLink.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";

/**
 * 任务中心：后台在干什么、干到哪、为什么失败。
 * 任务进度由后端处理器上报（0-100），这里只负责展示和取消/重试。
 */
const router = useRouter();
const data = ref<JobList | null>(null);
const loading = ref(false);
const filter = ref<"active" | "failed" | "all">("active");
/** 按任务类型筛选：任务一多，先按「朗读合成 / 生成插图」这类分组看。 */
const kindFilter = ref<string>("");
const busyId = ref<number | null>(null);
let timer: number | undefined;

const KIND_LABEL: Record<string, string> = {
  chunk: "分块",
  embed: "向量化",
  summary: "章节摘要",
  book_summary: "全书梗概",
  bm25: "关键词索引",
  image: "生成插图",
  tts: "朗读合成",
  book_delete: "删除图书",
  vacuum: "压缩数据库",
  cleanup: "清理音频",
};
const STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  done: "已完成",
  failed: "失败",
  canceled: "已取消",
};
const kindOptions = Object.entries(KIND_LABEL).map(([value, label]) => ({ value, label }));

const items = computed(() => {
  let list = data.value?.items ?? [];
  if (kindFilter.value) {
    list = list.filter((job) => job.kind === kindFilter.value);
  }
  if (filter.value === "all") return list;
  if (filter.value === "failed") {
    return list.filter((job) => job.status === "failed" || job.status === "canceled");
  }
  return list.filter(
    (job) => job.status === "running" || job.status === "queued" || job.paused,
  );
});

const counts = computed(
  () => data.value?.progress ?? { queued: 0, running: 0, done: 0, failed: 0, canceled: 0 },
);
const paused = computed(() => data.value?.paused ?? 0);

const TERMINAL = new Set(["done", "failed", "canceled"]);
const selected = ref<number[]>([]);
const terminalJobs = computed(() => items.value.filter((job) => TERMINAL.has(job.status)));
const allSelected = computed(
  () => terminalJobs.value.length > 0 && selected.value.length === terminalJobs.value.length,
);

function isSelected(job: Job): boolean {
  return selected.value.includes(job.id);
}
function toggleSelect(job: Job) {
  selected.value = isSelected(job)
    ? selected.value.filter((id) => id !== job.id)
    : [...selected.value, job.id];
}
function toggleAll() {
  selected.value = allSelected.value ? [] : terminalJobs.value.map((job) => job.id);
}

function kindLabel(job: Job) {
  return KIND_LABEL[job.kind] ?? job.kind;
}
function statusLabel(job: Job) {
  return job.paused ? "因预算暂停" : (STATUS_LABEL[job.status] ?? job.status);
}
function titleOf(job: Job) {
  if (job.ref_label) return job.ref_label;
  if (job.book_title) return job.book_title;
  const payloadTitle = job.payload?.title;
  return typeof payloadTitle === "string" && payloadTitle ? payloadTitle : kindLabel(job);
}
function progressOf(job: Job) {
  if (job.status === "done") return 100;
  return Math.max(0, Math.min(100, job.progress ?? 0));
}

function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

async function load() {
  loading.value = true;
  try {
    data.value = await booksApi.jobs({ limit: 200 });
    const visible = new Set(
      (data.value.items ?? []).filter((job) => TERMINAL.has(job.status)).map((job) => job.id),
    );
    selected.value = selected.value.filter((id) => visible.has(id));
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取任务失败");
  } finally {
    loading.value = false;
  }
}

async function cancel(job: Job) {
  try {
    await ElMessageBox.confirm(`取消「${titleOf(job)}」这个任务？`, "取消任务", {
      confirmButtonText: "取消任务",
      cancelButtonText: "再等等",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  busyId.value = job.id;
  try {
    await booksApi.cancelJob(job.id);
    ElMessage.success("已取消");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "取消失败");
  } finally {
    busyId.value = null;
  }
}

async function retry(job: Job) {
  busyId.value = job.id;
  try {
    await booksApi.retryJob(job.id);
    ElMessage.success("已重新排队");
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "重试失败");
  } finally {
    busyId.value = null;
  }
}

async function removeSelected() {
  if (!selected.value.length) return;
  try {
    await ElMessageBox.confirm(
      `删除选中的 ${selected.value.length} 条任务记录？只删记录，不影响已经完成的结果。`,
      "批量删除任务",
      {
        confirmButtonText: "删除记录",
        cancelButtonText: "取消",
        type: "warning",
        autofocus: false,
      },
    );
  } catch {
    return;
  }
  try {
    const result = await booksApi.cleanupJobs({ ids: selected.value });
    selected.value = [];
    ElMessage.success(`已删除 ${result.deleted} 条记录`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "删除失败");
  }
}

async function cleanupStatuses(statuses: string[], label: string) {
  try {
    await ElMessageBox.confirm(`清理全部「${label}」的任务记录？只删历史，不影响正在跑的任务。`, "清理任务", {
      confirmButtonText: "清理",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  try {
    const result = await booksApi.cleanupJobs({ statuses });
    ElMessage.success(`已清理 ${result.deleted} 条记录`);
    await load();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "清理失败");
  }
}

onMounted(() => {
  void load();
  timer = window.setInterval(() => void load(), 2500);
});
onBeforeUnmount(() => window.clearInterval(timer));
</script>

<template>
  <div class="tasks-view">
    <header class="page-head">
      <div>
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>任务中心</h1>
        <p class="sub">后台在做什么、做到哪一步、为什么失败，都在这里。</p>
      </div>
      <div class="tools">
        <button class="ghost" @click="load">
          <el-icon><RefreshRight /></el-icon>
          刷新
        </button>
        <GithubLink />
        <ThemeToggle />
        <button class="ghost" @click="router.push({ name: 'shelf' })">
          <el-icon><ArrowLeft /></el-icon>
          书架
        </button>
      </div>
    </header>

    <div class="tk-stats">
      <span>排队 <b>{{ counts.queued ?? 0 }}</b></span>
      <span>进行中 <b>{{ counts.running ?? 0 }}</b></span>
      <span>完成 <b>{{ counts.done ?? 0 }}</b></span>
      <span :class="{ warn: (counts.failed ?? 0) > 0 }">失败 <b>{{ counts.failed ?? 0 }}</b></span>
      <span v-if="paused" class="warn">因预算暂停 <b>{{ paused }}</b></span>
    </div>

    <div class="tk-filter">
      <button class="ghost" :class="{ on: filter === 'active' }" @click="filter = 'active'">
        进行中
      </button>
      <button class="ghost" :class="{ on: filter === 'failed' }" @click="filter = 'failed'">
        失败 / 取消
      </button>
      <button class="ghost" :class="{ on: filter === 'all' }" @click="filter = 'all'">
        全部
      </button>
      <el-select
        v-model="kindFilter"
        clearable
        placeholder="全部类型"
        size="small"
        class="tk-kind-filter"
      >
        <el-option
          v-for="item in kindOptions"
          :key="item.value"
          :label="item.label"
          :value="item.value"
        />
      </el-select>
    </div>

    <div class="tk-bulk">
      <button class="ghost" @click="cleanupStatuses(['done'], '已完成')">
        清理已完成（{{ counts.done ?? 0 }}）
      </button>
      <button class="ghost" @click="cleanupStatuses(['failed', 'canceled'], '失败 / 取消')">
        清理失败 / 取消（{{ (counts.failed ?? 0) + (counts.canceled ?? 0) }}）
      </button>
      <template v-if="terminalJobs.length">
        <label class="tk-check">
          <input type="checkbox" :checked="allSelected" @change="toggleAll" />
          全选本页可清理的 {{ terminalJobs.length }} 条
        </label>
        <button class="ghost" :disabled="!selected.length" @click="removeSelected">
          删除选中（{{ selected.length }}）
        </button>
      </template>
    </div>

    <div v-loading="loading" class="tk-list">
      <article
        v-for="job in items"
        :key="job.id"
        class="tk-card"
        :class="[job.status, { paused: job.paused, selected: isSelected(job) }]"
      >
        <div class="tk-card-head">
          <label v-if="TERMINAL.has(job.status)" class="tk-select" @click.stop>
            <input
              type="checkbox"
              :checked="isSelected(job)"
              :aria-label="`选择任务 #${job.id}`"
              @change="toggleSelect(job)"
            />
          </label>
          <div class="tk-title">
            <span class="tk-kind">{{ kindLabel(job) }}</span>
            <b>{{ titleOf(job) }}</b>
            <span class="tk-id">#{{ job.id }}</span>
          </div>
          <span class="tk-status">{{ statusLabel(job) }}</span>
        </div>

        <div v-if="job.status === 'running' || job.status === 'queued'" class="tk-progress">
          <div class="tk-bar">
            <i :style="{ width: `${progressOf(job)}%` }" />
          </div>
          <div class="tk-meta">
            <span>{{ progressOf(job) }}%</span>
            <span v-if="job.stage">阶段：{{ job.stage }}</span>
            <span v-if="job.detail">{{ job.detail }}</span>
            <span v-if="job.attempts > 0">第 {{ job.attempts }} 次尝试</span>
          </div>
        </div>

        <p v-if="job.error" class="tk-error">{{ job.error }}</p>

        <div class="tk-actions">
          <button
            v-if="job.status === 'running' || job.status === 'queued'"
            class="ghost"
            :disabled="busyId === job.id"
            @click="cancel(job)"
          >
            <el-icon><VideoPause /></el-icon>
            取消
          </button>
          <button
            v-if="job.status === 'failed' || job.status === 'canceled'"
            class="ghost"
            :disabled="busyId === job.id"
            @click="retry(job)"
          >
            <el-icon><VideoPlay /></el-icon>
            重试
          </button>
          <span class="tk-time">{{ when(job.finished_at ?? job.started_at ?? job.created_at) }}</span>
        </div>
      </article>

      <p v-if="!items.length" class="tk-empty">
        {{ filter === "active" ? "现在没有排队或运行中的任务。" : "没有符合条件的任务。" }}
      </p>
    </div>
  </div>
</template>

<style scoped>
.tasks-view {
  max-width: 1080px;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-8);
}

.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
}

.kicker {
  color: var(--fg-3);
  font-size: var(--fs-micro);
  letter-spacing: 0.2em;
}

h1 {
  margin: var(--sp-1) 0 0;
  font-family: var(--font-kai);
  font-size: var(--fs-h1);
  letter-spacing: 0.06em;
}

.sub {
  margin: var(--sp-2) 0 0;
  color: var(--fg-3);
  font-size: 0.9rem;
}

.tools {
  display: flex;
  gap: var(--sp-2);
}

.tk-stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-4);
  margin: var(--sp-4) 0 var(--sp-3);
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  background: var(--bg-2);
  font-size: 0.9rem;
}

.tk-stats b {
  font-size: 1.05rem;
}

.tk-stats .warn {
  color: var(--accent);
}

.tk-filter {
  display: flex;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}
.tk-bulk {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px dashed var(--hair);
  border-radius: var(--radius-md);
  color: var(--fg-3);
  font-size: 12px;
}
.tk-check {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
  cursor: pointer;
}
.tk-check input,
.tk-select input {
  accent-color: var(--accent);
}
.tk-select {
  display: flex;
  align-items: center;
  margin-right: var(--sp-1);
  cursor: pointer;
}
.tk-card.selected {
  border-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 6%, var(--bg));
}

.tk-filter .on {
  border-color: var(--accent);
  color: var(--accent);
}
.tk-kind-filter {
  width: 148px;
  margin-left: auto;
}

.tk-list {
  display: grid;
  gap: var(--sp-3);
  min-height: 120px;
}

.tk-card {
  padding: var(--sp-3) var(--sp-4);
  border: 1px solid var(--hair);
  border-left: 3px solid var(--hair);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.tk-card.running {
  border-left-color: var(--accent);
}

.tk-card.failed {
  border-left-color: var(--accent);
  background: color-mix(in srgb, var(--accent) 7%, var(--bg));
}

.tk-card.done {
  border-left-color: var(--accent-2);
}

.tk-card.paused {
  opacity: 0.8;
}

.tk-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.tk-title {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  min-width: 0;
}

.tk-kind {
  flex: none;
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--hair);
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.tk-title b {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tk-id {
  flex: none;
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.tk-status {
  flex: none;
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.tk-card.running .tk-status,
.tk-card.failed .tk-status {
  color: var(--accent);
}

.tk-progress {
  margin-top: var(--sp-2);
}

.tk-bar {
  height: 6px;
  border-radius: var(--radius-pill);
  background: var(--bg-2);
  overflow: hidden;
}

.tk-bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
  transition: width var(--dur-mid) var(--ease-out);
}

.tk-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-3);
  margin-top: var(--sp-1);
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.tk-error {
  margin: var(--sp-2) 0 0;
  color: var(--accent);
  font-size: 0.84rem;
  line-height: 1.6;
}

.tk-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}

.tk-time {
  margin-left: auto;
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.tk-empty {
  padding: var(--sp-5);
  color: var(--fg-3);
  text-align: center;
}

/* 手机：留白收一档；筛选条三个按钮 + 类型下拉在一行放不下，改成两行
   （与 app.css 的断点保持一致） */
@media (max-width: 720px) {
  .tasks-view {
    padding: var(--sp-4) var(--sp-4) var(--sp-6);
  }
  .tasks-view .page-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }
  /* 工具条单独占一行、左对齐——不能继承上面对齐方式去挤到右边 */
  .tasks-view .page-head .tools {
    flex-wrap: wrap;
    width: 100%;
    margin: 0;
  }
  h1 {
    font-size: 2rem;
  }
  .tk-filter {
    flex-wrap: wrap;
  }
  .tk-kind-filter {
    width: 100%;
    margin-left: 0;
  }
  .tk-card {
    padding: var(--sp-3);
  }
}
</style>
