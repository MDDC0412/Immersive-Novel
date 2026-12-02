<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";

import { booksApi, type Book, type IndexStatus, type Job } from "@/api/books";
import { useCapabilityStore } from "@/stores/capability";
import SummaryImport from "@/components/SummaryImport.vue";

/**
 * 索引面板：入库进度 + 入队参数 + 失败重试。
 *
 * 设计上的两处取舍：
 * 1. **进度分四条线**（块 / 向量 / 摘要 / 人物），因为「块做完」不等于「能检索」——
 *    向量没补齐时语义检索其实是空的，必须让用户看见这个差别。
 * 2. **摘要默认只跑「前 N 章」**，不是整本：每章一次 LLM 调用，整本跑一本书可能上百次，
 *    用户要求「别猛造额度」。
 */
const props = defineProps<{ book: Book; open: boolean }>();
const emit = defineEmits<{ close: [] }>();

const capability = useCapabilityStore();
const router = useRouter();

const status = ref<IndexStatus | null>(null);
const failedJobs = ref<Job[]>([]);
const failedCount = ref(0);
const activeJobs = ref<Job[]>([]);
const loading = ref(false);
const starting = ref(false);

// 入队参数
const scope = ref<"all" | "head" | "range">("head");
const headChapters = ref(10);
const rangeFrom = ref(1);
const rangeTo = ref(10);
const withSummary = ref(true);
const reasoning = ref<"disabled" | "default" | "high">("disabled");
/** full = 梗概 + 人物 + 场景；lite = 只写梗概（输出费约省 80%） */
const summaryMode = ref<"full" | "lite">("full");
/** 默认只补缺失；勾上才会重做已完成的分块/向量/摘要（会再次计费）。 */
const redo = ref(false);

const llmModel = computed(() => capability.snapshot?.providers?.llm?.detail ?? "");
const llmReady = computed(() => capability.snapshot?.providers?.llm?.state === "ready");
const embedReady = computed(() => capability.snapshot?.providers?.embed?.state === "ready");

const busy = computed(() => {
  const jobs = status.value?.jobs;
  return Boolean(jobs && (jobs.queued > 0 || jobs.running > 0));
});

function pct(part: number, total: number): number {
  if (!total) return 0;
  return Math.min(100, Math.round((part / total) * 100));
}

async function refresh() {
  loading.value = true;
  try {
    status.value = await booksApi.indexStatus(props.book.id);

    // 失败列表只保留「还没有被后续成功任务覆盖」的：
    // 同一个 kind + ref 后来又跑成功了，那条历史失败就不该继续吓人。
    const all = await booksApi.jobs({ book_id: props.book.id, limit: 300 });
    const items = all.items ?? [];
    const latestDone = new Map<string, number>();
    for (const job of items) {
      if (job.status !== "done" || job.ref_id == null) continue;
      const key = `${job.kind}:${job.ref_id}`;
      latestDone.set(key, Math.max(latestDone.get(key) ?? 0, job.id));
    }
    const failed = items.filter(
      (job) =>
        job.status === "failed" &&
        job.ref_id != null &&
        (latestDone.get(`${job.kind}:${job.ref_id}`) ?? 0) < job.id,
    );
    failedJobs.value = failed.slice(0, 8);
    failedCount.value = failed.length;
    activeJobs.value = items
      .filter((job) => job.status === "running" || job.status === "queued")
      .slice(0, 8);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取索引状态失败");
  } finally {
    loading.value = false;
  }
}

async function start() {
  const range: { chapter_from: number; chapter_to: number | null } =
    scope.value === "all"
      ? { chapter_from: 0, chapter_to: null }
      : scope.value === "head"
        ? { chapter_from: 0, chapter_to: Math.max(0, headChapters.value - 1) }
        : { chapter_from: Math.max(0, rangeFrom.value - 1), chapter_to: Math.max(0, rangeTo.value - 1) };

  // 勾了「重做」而库里已经有过成果：把「会再花一遍钱」说清楚再动手
  if (redo.value && status.value) {
    const chunks = status.value.chunk_count;
    const summaries = status.value.summary_count;
    if (chunks || summaries || status.value.has_book_summary) {
      try {
        await ElMessageBox.confirm(
          `这本书已有 ${chunks} 个检索块、${summaries} 章摘要` +
            `${status.value.has_book_summary ? "、全书梗概" : ""}。` +
            "重做会重新分块 → 重新向量化 → 重新调用模型写摘要，费用会重新产生一次。",
          "重做已完成的部分",
          {
            confirmButtonText: "仍然重做",
            cancelButtonText: "取消",
            type: "warning",
            autofocus: false,
          },
        );
      } catch {
        return;
      }
    }
  }

  starting.value = true;
  try {
    const result = await booksApi.startIndex(props.book.id, {
      ...range,
      with_summary: withSummary.value && llmReady.value,
      reasoning: reasoning.value,
      force: redo.value,
      summary_mode: summaryMode.value,
    });
    const skipped = result.skipped ?? 0;
    const suffix = skipped ? `；${skipped} 章已完成，跳过` : "";
    ElMessage.success(
      result.enqueued
        ? `已排入 ${result.enqueued} 个任务${suffix}`
        : `没有需要补的任务：${skipped} 章都已完成`,
    );
    await refresh();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "入队失败");
  } finally {
    starting.value = false;
  }
}

async function retryAll() {
  for (const job of failedJobs.value) {
    await booksApi.retryJob(job.id);
  }
  ElMessage.success(`已重新排队 ${failedJobs.value.length} 个任务`);
  await refresh();
}

async function retryOne(job: Job) {
  try {
    await booksApi.retryJob(job.id);
    ElMessage.success("已重新排队");
    await refresh();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "重试失败");
  }
}

function jobLabel(job: Job): string {
  const names: Record<string, string> = {
    chunk: "分块",
    embed: "向量化",
    summary: "章节摘要",
    book_summary: "全书梗概",
    bm25: "关键词索引",
    tts: "朗读合成",
    image: "生成插图",
  };
  const name = names[job.kind] ?? job.kind;
  return job.ref_label ? `${name} · ${job.ref_label}` : name;
}

let timer: number | undefined;
watch(
  () => [props.open, busy.value] as const,
  ([open, isBusy]) => {
    window.clearInterval(timer);
    if (!open) return;
    void refresh();
    if (isBusy) {
      timer = window.setInterval(() => void refresh(), 2500);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => window.clearInterval(timer));
</script>

<template>
  <el-drawer
    :model-value="open"
    title="索引与入库"
    size="440px"
    @update:model-value="emit('close')"
  >
    <div v-if="status" class="index-panel">
      <h3 class="ip-title">{{ status.title }}</h3>

      <div class="ip-row">
        <span>章节</span><b>{{ status.chapter_count }}</b>
      </div>
      <div class="ip-row">
        <span>检索块</span><b>{{ status.chunk_count }}</b>
      </div>

      <div class="ip-metric">
        <div class="ip-label">
          <span>向量化</span>
          <em>{{ status.vector_count }} / {{ status.chunk_count }}</em>
        </div>
        <div class="ip-bar"><i :style="{ width: `${pct(status.vector_count, status.chunk_count)}%` }" /></div>
        <p v-if="status.chunk_count > status.vector_count" class="ip-note warn">
          还有 {{ status.chunk_count - status.vector_count }} 块没有向量：这段时间语义检索是空的，只能靠关键词。
        </p>
      </div>

      <div class="ip-metric">
        <div class="ip-label">
          <span>章节摘要</span>
          <em>{{ status.summary_count }} / {{ status.chapter_count }}</em>
        </div>
        <div class="ip-bar"><i :style="{ width: `${pct(status.summary_count, status.chapter_count)}%` }" /></div>
        <p class="ip-note">
          只有做过摘要的章才能回答「这本书讲什么」这类全局问题；没做的会退化为原文检索。
        </p>
      </div>

      <div class="ip-row">
        <span>人物</span><b>{{ status.entity_count }}</b>
      </div>
      <div class="ip-row">
        <span>全书梗概</span><b>{{ status.has_book_summary ? "已有" : "没有" }}</b>
      </div>

      <div class="ip-jobs">
        <span
          v-for="(count, name) in status.jobs"
          :key="name"
          :class="{ hot: name === 'failed' && failedCount > 0 }"
        >
          {{ name }} {{ name === "failed" ? failedCount : count }}
        </span>
        <button class="ghost tiny" @click="router.push({ name: 'tasks' })">任务中心</button>
      </div>

      <div v-if="activeJobs.length" class="ip-running">
        <p class="ip-note">正在跑：</p>
        <div v-for="job in activeJobs" :key="job.id" class="ip-job">
          <div class="ip-job-head">
            <span>{{ jobLabel(job) }}</span>
            <em>{{ job.progress ?? 0 }}%</em>
          </div>
          <div class="ip-bar"><i :style="{ width: `${job.progress ?? 0}%` }" /></div>
          <p class="ip-note">{{ job.detail || job.stage || "排队中…" }}</p>
        </div>
      </div>

      <div v-if="failedJobs.length" class="ip-failed">
        <p class="ip-note warn">失败任务（可单个重试）：</p>
        <ul class="ip-failed-list">
          <li v-for="job in failedJobs" :key="job.id">
            <span class="ip-failed-name">{{ jobLabel(job) }}</span>
            <em>{{ job.error || "原因未知" }}</em>
            <button class="ghost tiny" @click="retryOne(job)">重试</button>
          </li>
        </ul>
        <button class="ghost" @click="retryAll">全部重试（{{ failedJobs.length }}）</button>
      </div>

      <hr />

      <h4>继续入库</h4>
      <div class="ip-scope">
        <label><input v-model="scope" type="radio" value="head" /> 前几章</label>
        <input v-if="scope === 'head'" v-model.number="headChapters" type="number" min="1" :max="status.chapter_count" />
        <label><input v-model="scope" type="radio" value="range" /> 指定范围</label>
        <span v-if="scope === 'range'" class="ip-range">
          <input v-model.number="rangeFrom" type="number" min="1" :max="status.chapter_count" />
          –
          <input v-model.number="rangeTo" type="number" min="1" :max="status.chapter_count" />
        </span>
        <label><input v-model="scope" type="radio" value="all" /> 全书</label>
      </div>

      <label class="ip-check">
        <input v-model="withSummary" type="checkbox" :disabled="!llmReady" />
        同时生成章节摘要
        <em v-if="!llmReady">（未配置 LLM，只能做分块与向量）</em>
      </label>

      <label v-if="withSummary" class="ip-check">
        摘要版本
        <select v-model="summaryMode">
          <option value="full">完整：梗概 + 人物 + 场景</option>
          <option value="lite">轻量：只写梗概（输出费约省 80%）</option>
        </select>
      </label>
      <p v-if="withSummary" class="ip-note">
        完整版一次调用同时产出梗概、人物/别名和场景卡；轻量版只写梗概，
        这些章不会有新的角色卡与场景卡（已有的人物与场景不会丢）。
      </p>

      <label class="ip-check">
        <input v-model="redo" type="checkbox" />
        重做已完成的部分（会再次计费）
      </label>
      <p class="ip-note">
        默认<b>只补缺失</b>：已有分块 / 向量 / 摘要的章会直接跳过，重复点「开始」不会重复花钱。
        只有勾上这一项才会重新分块 → 重新向量化 → 重新摘要。
      </p>

      <label class="ip-check">
        思考强度
        <select v-model="reasoning">
          <option value="disabled">压低（默认，最快最省）</option>
          <option value="default">默认</option>
          <option value="high">高（更慢更贵）</option>
        </select>
      </label>
      <p class="ip-note">
        当前模型：<b>{{ llmModel || "未配置" }}</b>。
        <template v-if="llmModel">
          它是「混合思考」模型，<b>思考只能压低、压不到 0</b>；
          实测单章摘要 20–30 秒、约 8.7K tokens，换成非思考模型可降到 9 秒量级。
        </template>
      </p>

      <p v-if="!embedReady" class="ip-note warn">未配置 Embedding：只能建关键词索引，语义检索不可用。</p>

      <div class="ip-actions">
        <button class="primary" :disabled="starting || busy" @click="start">
          {{ busy ? "正在跑…" : starting ? "入队中…" : "开始 / 继续" }}
        </button>
        <span v-if="loading" class="ip-note">读取中…</span>
      </div>

      <hr />

      <SummaryImport
        :key="props.book.id"
        :book-id="props.book.id"
        :chapter-count="status.chapter_count"
        @imported="refresh"
      />
    </div>
    <p v-else class="ip-note">正在读取索引状态…</p>
  </el-drawer>
</template>
