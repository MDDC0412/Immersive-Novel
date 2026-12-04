<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Delete, Refresh } from "@element-plus/icons-vue";

import { assetsApi, type AudioAsset, type AudioChapterGroup } from "@/api/assets";
import type { Book } from "@/api/books";
import { formatBytes } from "@/utils/format";

/**
 * 音频产出物：先按「书 → 章」分组，再展开到句子。
 *
 * 以前是几千条平铺成一张表，章节混在一起；现在默认只看章级汇总，
 * 想看哪章再展开，并且支持句子搜索、只看待重合成、分页与整章清理。
 */
const props = defineProps<{ books: Book[] }>();
const emit = defineEmits<{ changed: [] }>();

const groups = ref<AudioChapterGroup[]>([]);
const bookFilter = ref<number | undefined>(undefined);
const keyword = ref("");
const loading = ref(false);

const expanded = ref<number | null>(null);
const rows = ref<AudioAsset[]>([]);
const rowsTotal = ref(0);
const page = ref(0);
const pageSize = 60;
const rowsLoading = ref(false);
const selected = ref<number[]>([]);
const onlyStale = ref(false);
const rowKeyword = ref("");

const bookGroups = computed(() => {
  const map = new Map<number, { title: string; chapters: AudioChapterGroup[] }>();
  for (const item of groups.value) {
    const bucket = map.get(item.book_id) ?? { title: item.book_title, chapters: [] };
    bucket.chapters.push(item);
    map.set(item.book_id, bucket);
  }
  return [...map.entries()].map(([id, value]) => ({ id, ...value }));
});

const visibleGroups = computed(() => {
  const query = keyword.value.trim();
  if (!query) return bookGroups.value;
  return bookGroups.value
    .map((book) => ({
      ...book,
      chapters: book.chapters.filter(
        (item) => item.chapter_title.includes(query) || String(item.chapter_idx + 1) === query,
      ),
    }))
    .filter((book) => book.chapters.length);
});

const totalFiles = computed(() => groups.value.reduce((sum, item) => sum + item.audio, 0));
const totalBytes = computed(() => groups.value.reduce((sum, item) => sum + item.bytes, 0));
const pageCount = computed(() => Math.max(1, Math.ceil(rowsTotal.value / pageSize)));
const allSelected = computed(
  () => rows.value.length > 0 && selected.value.length === rows.value.length,
);

async function load() {
  loading.value = true;
  try {
    groups.value = await assetsApi.audioSummary(bookFilter.value);
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取音频失败");
  } finally {
    loading.value = false;
  }
}

function onBookChange() {
  expanded.value = null;
  void load();
}

async function loadRows() {
  if (expanded.value === null) return;
  rowsLoading.value = true;
  try {
    const result = await assetsApi.audio(expanded.value, {
      keyword: rowKeyword.value.trim(),
      onlyStale: onlyStale.value,
      offset: page.value * pageSize,
      limit: pageSize,
    });
    rows.value = result.items ?? [];
    rowsTotal.value = result.total ?? 0;
    selected.value = [];
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取句子音频失败");
  } finally {
    rowsLoading.value = false;
  }
}

function toggle(group: AudioChapterGroup) {  if (expanded.value === group.chapter_id) {
    expanded.value = null;
    return;
  }
  expanded.value = group.chapter_id;
  page.value = 0;
  rowKeyword.value = "";
  onlyStale.value = false;
  void loadRows();
}

function isSelected(id: number): boolean {
  return selected.value.includes(id);
}

function toggleSelect(id: number) {
  selected.value = isSelected(id)
    ? selected.value.filter((item) => item !== id)
    : [...selected.value, id];
}

function toggleAll() {
  selected.value = allSelected.value ? [] : rows.value.map((item) => item.id);
}

async function removeRows(ids: number[], label: string) {
  if (!ids.length) return;
  try {
    await ElMessageBox.confirm(
      `删除${label}？文件会一起删掉，对应句子回到「待合成」，下次播放重新生成。`,
      "确认删除",
      { confirmButtonText: "删除", cancelButtonText: "取消", type: "warning", autofocus: false },
    );
  } catch {
    return;
  }
  const result = await assetsApi.deleteAudio({ ids });
  ElMessage.success(`已删除 ${result.deleted} 段，释放 ${formatBytes(result.freed_bytes ?? 0)}`);
  await loadRows();
  await load();
  emit("changed");
}

async function removeChapter(group: AudioChapterGroup) {
  try {
    await ElMessageBox.confirm(
      `删除「第 ${group.chapter_idx + 1} 章 ${group.chapter_title}」的全部 ${group.audio} 段音频？`,
      "整章清理",
      { confirmButtonText: "删除", cancelButtonText: "取消", type: "warning", autofocus: false },
    );
  } catch {
    return;
  }
  const result = await assetsApi.deleteAudio({ chapterId: group.chapter_id });
  ElMessage.success(`已删除 ${result.deleted} 段，释放 ${formatBytes(result.freed_bytes ?? 0)}`);
  if (expanded.value === group.chapter_id) expanded.value = null;
  await load();
  emit("changed");
}

function prevPage() {
  if (page.value <= 0) return;
  page.value -= 1;
  void loadRows();
}

function nextPage() {
  if (page.value + 1 >= pageCount.value) return;
  page.value += 1;
  void loadRows();
}

watch(onlyStale, () => {
  page.value = 0;
  void loadRows();
});

let keywordTimer: number | undefined;
watch(rowKeyword, () => {
  window.clearTimeout(keywordTimer);
  keywordTimer = window.setTimeout(() => {
    page.value = 0;
    void loadRows();
  }, 250);
});

onMounted(() => void load());
</script>

<template>
  <section v-loading="loading" class="aa">
    <header class="aa-head">
      <h3>
        音频
        <small>{{ totalFiles }} 句 · {{ formatBytes(totalBytes) }}</small>
      </h3>
      <div class="aa-actions">
        <input v-model="keyword" type="search" placeholder="搜章节标题 / 章号" class="aa-search" />
        <el-select
          v-model="bookFilter"
          clearable
          placeholder="全部书"
          size="small"
          style="width: 150px"
          @change="onBookChange"
        >
          <el-option
            v-for="book in props.books"
            :key="book.id"
            :label="book.title"
            :value="book.id"
          />
        </el-select>
        <button class="ghost" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </button>
      </div>
    </header>

    <p v-if="!visibleGroups.length" class="aa-empty">
      还没有预生成音频。到阅读器或「音色」页点「预生成本章」后，这里会按章分组显示。
    </p>

    <div v-for="book in visibleGroups" :key="book.id" class="aa-book">
      <p class="aa-book-title">{{ book.title || `书 #${book.id}` }}</p>

      <article v-for="group in book.chapters" :key="group.chapter_id" class="aa-chapter">
        <div class="aa-chapter-head" @click="toggle(group)">
          <span class="aa-idx">第 {{ group.chapter_idx + 1 }} 章</span>
          <b class="aa-title" :class="{ done: group.ready >= group.sentences }">
            {{ group.chapter_title }}
          </b>
          <span class="aa-meta">
            {{ group.audio }}/{{ group.sentences }} 句 · {{ formatBytes(group.bytes) }}
          </span>
          <span
            class="aa-ready"
            :class="{
              stale: group.ready < group.audio,
              partial: group.ready >= group.audio && group.audio < group.sentences,
            }"
          >
            <template v-if="group.ready < group.audio">
              待重合成 {{ group.audio - group.ready }}
            </template>
            <template v-else-if="group.audio < group.sentences">
              未合成 {{ group.sentences - group.audio }} 句
            </template>
            <template v-else>全部就绪</template>
          </span>
          <button class="ghost danger tiny" @click.stop="removeChapter(group)">删本章音频</button>
        </div>

        <div v-if="expanded === group.chapter_id" v-loading="rowsLoading" class="aa-rows">
          <div class="aa-row-tools">
            <label class="aa-check">
              <input type="checkbox" :checked="allSelected" @change="toggleAll" />
              全选本页
            </label>
            <label class="aa-check">
              <input v-model="onlyStale" type="checkbox" />
              只看待重合成
            </label>
            <button
              class="ghost danger tiny"
              :disabled="!selected.length"
              @click="removeRows(selected, `选中的 ${selected.length} 段音频`)"
            >
              <el-icon><Delete /></el-icon>
              删除选中（{{ selected.length }}）
            </button>
          </div>

          <table class="aa-table">
            <thead>
              <tr>
                <th></th>
                <th>句</th>
                <th>文本</th>
                <th>音色</th>
                <th>时长</th>
                <th>大小</th>
                <th>状态</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in rows" :key="item.id" :class="{ stale: !item.current_voice }">
                <td>
                  <input
                    type="checkbox"
                    :checked="isSelected(item.id)"
                    @change="toggleSelect(item.id)"
                  />
                </td>
                <td>{{ item.idx + 1 }}</td>
                <td class="aa-text" :title="item.text">{{ item.text }}</td>
                <td>{{ item.voice_name || "—" }}</td>
                <td>{{ (item.duration_ms / 1000).toFixed(1) }}s</td>
                <td>{{ formatBytes(item.bytes ?? 0) }}</td>
                <td>
                  <span v-if="item.current_voice" class="aa-ok">已就绪</span>
                  <span v-else class="aa-warn">待重合成</span>
                </td>
                <td>
                  <button class="ghost danger tiny" @click="removeRows([item.id], '这段音频')">
                    删除
                  </button>
                </td>
              </tr>
              <tr v-if="!rows.length">
                <td colspan="8" class="aa-empty">
                  {{ onlyStale ? "这章没有待重合成的句子。" : "这章没有匹配的句子音频。" }}
                </td>
              </tr>
            </tbody>
          </table>

          <div v-if="pageCount > 1" class="aa-pager">
            <button class="ghost tiny" :disabled="page <= 0" @click="prevPage">上一页</button>
            <span>{{ page + 1 }} / {{ pageCount }} · 共 {{ rowsTotal }} 句</span>
            <button class="ghost tiny" :disabled="page + 1 >= pageCount" @click="nextPage">
              下一页
            </button>
          </div>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.aa-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-3);
  margin-bottom: var(--sp-2);
}
.aa-head h3 {
  margin: 0;
  font-size: 1rem;
  letter-spacing: 0.04em;
}
.aa-head h3 small {
  margin-left: var(--sp-2);
  color: var(--fg-3);
  font-weight: normal;
  font-size: var(--fs-micro);
}
.aa-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.aa-search {
  width: 180px;
  padding: 5px 9px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-sm);
  background: color-mix(in srgb, var(--bg-2) 60%, transparent);
  color: var(--fg);
  font-family: var(--font-ui);
  font-size: 12px;
}
.aa-search:focus {
  outline: none;
  border-color: var(--accent);
}
.aa-book {
  margin-top: var(--sp-3);
}
.aa-book-title {
  margin: 0 0 var(--sp-2);
  color: var(--fg-2);
  font-family: var(--font-kai);
  font-size: 0.95rem;
  letter-spacing: 0.05em;
}
.aa-chapter {
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  margin-bottom: var(--sp-2);
  overflow: hidden;
}
.aa-chapter-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  cursor: pointer;
  font-size: 0.86rem;
  background: color-mix(in srgb, var(--bg-2) 40%, transparent);
}
.aa-chapter-head:hover {
  background: color-mix(in srgb, var(--accent) 6%, var(--bg));
}
.aa-idx {
  flex: none;
  color: var(--fg-3);
  font-variant-numeric: tabular-nums;
}
.aa-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}
/* 当前音色已经整章合成完：标题加粗，和目录里的「已预生成」一致 */
.aa-title.done {
  font-weight: 600;
}
.aa-meta {
  flex: none;
  color: var(--fg-3);
  font-size: var(--fs-micro);
}
.aa-ready {
  flex: none;
  padding: 1px 7px;
  border: 1px solid var(--accent-2);
  border-radius: var(--radius-pill);
  color: var(--accent-2);
  font-size: var(--fs-micro);
  white-space: nowrap;
}
.aa-ready.stale {
  border-color: var(--accent);
  color: var(--accent);
}
.aa-ready.partial {
  border-color: var(--hair);
  color: var(--fg-3);
}
.aa-rows {
  padding: var(--sp-2) var(--sp-3) var(--sp-3);
  border-top: 1px solid var(--hair);
}
.aa-row-tools {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  margin-bottom: var(--sp-2);
  color: var(--fg-3);
  font-size: 12px;
}
.aa-check {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}
.aa-check input {
  accent-color: var(--accent);
}
.aa-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.82rem;
}
.aa-table th,
.aa-table td {
  padding: 6px 8px;
  text-align: left;
  border-bottom: 1px solid var(--hair);
  vertical-align: middle;
}
.aa-table th {
  color: var(--fg-3);
  font-weight: normal;
  font-size: var(--fs-micro);
  letter-spacing: 0.08em;
}
.aa-table tr.stale td {
  color: color-mix(in srgb, var(--fg) 70%, transparent);
}
.aa-text {
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aa-ok {
  color: var(--accent-2);
}
.aa-warn {
  color: var(--accent);
}
.aa-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--sp-3);
  margin-top: var(--sp-2);
  color: var(--fg-3);
  font-size: 12px;
}
.aa-empty {
  padding: var(--sp-4);
  color: var(--fg-3);
  text-align: center;
  font-size: 13px;
}
.aa-table .aa-empty {
  padding: var(--sp-3);
}

/* 窄屏：搜索框与操作按钮各占一行，勾选条允许换行。
   断点用 900 而不是 720，理由同 BudgetPanel（内容溢出会撑大 innerWidth）；
   表格横滑与 nowrap 由 app.css 的「宽表」一节统一提供。 */
@media (max-width: 900px) {
  .aa-head {
    flex-wrap: wrap;
  }
  .aa-actions {
    flex-wrap: wrap;
    width: 100%;
  }
  .aa-search {
    flex: 1;
    width: auto;
    min-width: 0;
  }
  .aa-row-tools {
    flex-wrap: wrap;
    gap: var(--sp-2);
  }
  .aa-chapter-head {
    padding: var(--sp-2);
  }
  .aa-text {
    max-width: 220px;
  }
}
</style>
