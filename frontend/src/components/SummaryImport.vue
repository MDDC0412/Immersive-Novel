<script setup lang="ts">
import { computed, ref } from "vue";
import { ElMessage } from "element-plus";
import { UploadFilled } from "@element-plus/icons-vue";

import { booksApi, type SummaryImportOut } from "@/api/books";

/**
 * 导入章节梗概：把外部（免费）大模型生成好的摘要贴进来。
 *
 * 不调用平台模型、不计费；只补「摘要层」。要能引用原文，还得把对应章节入库（分块 + 向量）。
 * 章号是目录里的 1 基编号；不带章号时按空行分段，从「起始章」顺序对应。
 */
const props = defineProps<{ bookId: number; chapterCount: number }>();
const emit = defineEmits<{ imported: [] }>();

const text = ref("");
const scope = ref<"single" | "range" | "all">("range");
const from = ref(1);
const to = ref(10);
const overwrite = ref(false);
const refreshBookSummary = ref(false);
const busy = ref(false);
const result = ref<SummaryImportOut | null>(null);
const fileInput = ref<HTMLInputElement | null>(null);

const range = computed(() => {
  const last = Math.max(1, props.chapterCount);
  const clamp = (value: number) => Math.min(last, Math.max(1, Math.round(value)));
  if (scope.value === "all") return { from: 0, to: null as number | null };
  if (scope.value === "single") {
    const index = clamp(from.value) - 1;
    return { from: index, to: index };
  }
  const low = clamp(Math.min(from.value, to.value)) - 1;
  const high = clamp(Math.max(from.value, to.value)) - 1;
  return { from: low, to: high };
});

const canSubmit = computed(() => text.value.trim().length > 0 && !busy.value);

async function pickFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  if (file.size > 500 * 1024) {
    ElMessage.warning("文件超过 500 KB，请分批导入");
    return;
  }
  try {
    text.value = await file.text();
    ElMessage.success(`已读入 ${file.name}`);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取文件失败");
  }
}

async function submit() {
  if (!text.value.trim()) return;
  busy.value = true;
  result.value = null;
  try {
    const response = await booksApi.importSummaries(props.bookId, {
      text: text.value,
      chapter_from: range.value.from,
      chapter_to: range.value.to,
      overwrite: overwrite.value,
      refresh_book_summary: refreshBookSummary.value,
    });
    result.value = response;
    const parts = [`已导入 ${response.imported} 章`];
    if (response.skipped_existing) parts.push(`已有摘要跳过 ${response.skipped_existing} 章`);
    if (response.out_of_range) parts.push(`范围外/不存在 ${response.out_of_range} 条`);
    if (response.unmatched) parts.push(`空或未匹配 ${response.unmatched} 条`);
    ElMessage.success(parts.join("；"));
    if (response.book_summary_job_id) {
      ElMessage.info("全书梗概已排入任务，完成后全局问答会更新");
    }
    emit("imported");
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "导入失败");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="si">
    <h4>导入章节梗概</h4>
    <p class="si-hint">
      在外面用免费模型生成好每章梗概，贴进来即可；<b>不调用平台模型、不计费</b>。
      导入只补摘要层，要让问答引用原文，还得把对应章节入库（分块 + 向量）。
    </p>

    <input
      ref="fileInput"
      type="file"
      accept=".txt,.md,.csv,.json,text/plain"
      hidden
      @change="pickFile"
    />
    <div class="si-tools">
      <button class="ghost tiny" @click="fileInput?.click()">
        <el-icon><UploadFilled /></el-icon>
        从文件读入（.txt/.md）
      </button>
      <span class="si-count">{{ text.length.toLocaleString() }} 字</span>
    </div>
    <textarea
      v-model="text"
      class="si-text"
      rows="6"
      placeholder="每段以「第12章」开头最稳，例如：&#10;第1章：少年在雨夜上山……&#10;第2章：……&#10;&#10;也可以按空行分段、从下面的「起始章」顺序对应。"
    />

    <div class="si-range">
      <label><input v-model="scope" type="radio" value="single" /> 单章</label>
      <input
        v-if="scope === 'single'"
        v-model.number="from"
        type="number"
        min="1"
        :max="chapterCount"
      />
      <label><input v-model="scope" type="radio" value="range" /> 区间</label>
      <span v-if="scope === 'range'" class="si-pair">
        <input v-model.number="from" type="number" min="1" :max="chapterCount" />
        –
        <input v-model.number="to" type="number" min="1" :max="chapterCount" />
      </span>
      <label><input v-model="scope" type="radio" value="all" /> 全文</label>
    </div>

    <label class="si-check">
      <input v-model="overwrite" type="checkbox" />
      覆盖已有摘要（默认只补缺失；覆盖只换梗概，角色与场景保留）
    </label>
    <label class="si-check">
      <input v-model="refreshBookSummary" type="checkbox" />
      导入后重算全书梗概（一次 LLM 调用，约几分钱）
    </label>

    <p class="si-hint">
      带章号时按目录编号落位（1 基）；不带章号时按空行分段、从起始章顺序对应。
      范围外的条目会被跳过，不会误写到别的章。
    </p>

    <div class="si-actions">
      <button class="primary" :disabled="!canSubmit" @click="submit">
        {{ busy ? "导入中…" : "导入梗概" }}
      </button>
      <span v-if="result" class="si-result">
        解析 {{ result.parsed }} 条 · 写入 {{ result.imported }} · 跳过已有
        {{ result.skipped_existing }}
      </span>
    </div>
  </section>
</template>

<style scoped>
.si {
  margin-top: var(--sp-3);
}
.si h4 {
  margin: 0 0 var(--sp-1);
  font-size: 0.95rem;
  letter-spacing: 0.04em;
}
.si-hint {
  margin: 0 0 var(--sp-2);
  color: var(--fg-3);
  font-size: 11px;
  line-height: 1.7;
}
.si-tools {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}
.si-count {
  margin-left: auto;
  color: var(--fg-3);
  font-size: 11px;
}
.si-text {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: color-mix(in srgb, var(--bg-2) 60%, transparent);
  color: var(--fg);
  font-family: var(--font-ui);
  font-size: 12px;
  line-height: 1.7;
  resize: vertical;
}
.si-text:focus {
  outline: none;
  border-color: var(--accent);
}
.si-range {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin: var(--sp-2) 0;
  font-size: 12px;
  color: var(--fg-2);
}
.si-range label {
  display: flex;
  align-items: center;
  gap: 4px;
}
.si-range input[type="number"] {
  width: 64px;
  padding: 4px 6px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: var(--fg);
}
.si-pair {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.si-check {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 4px 0;
  color: var(--fg-2);
  font-size: 12px;
}
.si-check input {
  accent-color: var(--accent);
}
.si-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin-top: var(--sp-2);
}
.si-result {
  color: var(--fg-3);
  font-size: 11px;
}
</style>
