<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Delete, Refresh } from "@element-plus/icons-vue";

import { assetsApi, type ImageAsset } from "@/api/assets";
import { useLatest } from "@/composables/useLatest";
import type { Book } from "@/api/books";
import { formatBytes } from "@/utils/format";

/** 图片产出物：按书筛选、只看当前生效、分页加载，避免一次铺几百张图。 */
const props = defineProps<{ books: Book[] }>();
const emit = defineEmits<{ changed: [] }>();

const PAGE = 24;
const items = ref<ImageAsset[]>([]);
const total = ref(0);
const bookFilter = ref<number | undefined>(undefined);
const onlyCurrent = ref(false);
const loading = ref(false);
const selected = ref<number[]>([]);

const allSelected = computed(
  () => items.value.length > 0 && selected.value.length === items.value.length,
);
const hasMore = computed(() => items.value.length < total.value);

const latest = useLatest();

async function load(reset = true) {
  // 有请求在飞时不要发 append，且这一步必须在 begin() 之前：
  // begin() 会把在途请求作废，它的结果反被丢弃、finally 也不会复位 loading，蒙层就永久卡住。
  if (!reset && loading.value) return;
  const token = latest.begin();
  const offset = reset ? 0 : items.value.length;
  loading.value = true;
  try {
    const result = await assetsApi.images({
      bookId: bookFilter.value,
      onlyCurrent: onlyCurrent.value,
      offset,
      limit: PAGE,
    });
    // 期间换了筛选条件：这批结果不是当前视图的，丢掉
    if (!latest.isLatest(token)) return;
    const rows = result.items ?? [];
    items.value = reset ? rows : [...items.value, ...rows];
    total.value = result.total ?? 0;
    // 成功换了一批才清选择：失败时留着上一批的选择，别让用户白选
    if (reset) selected.value = [];
  } catch (err) {
    if (!latest.isLatest(token)) return;
    ElMessage.error(err instanceof Error ? err.message : "读取图片失败");
  } finally {
    if (latest.isLatest(token)) loading.value = false;
  }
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
  selected.value = allSelected.value ? [] : items.value.map((item) => item.id);
}

/** 删除进行中：防连点重复提交同一批 id，也让按钮有可见的禁用态。 */
const deleting = ref(false);

async function remove(ids: number[], label: string) {
  if (!ids.length || deleting.value) return;
  // 从「点下去」就上锁：确认框还开着时连点会叠出多个对话框，各自提交同一批 id
  deleting.value = true;
  try {
    try {
      await ElMessageBox.confirm(`删除${label}？文件会一起删掉，不可恢复。`, "确认删除", {
        confirmButtonText: "删除",
        cancelButtonText: "取消",
        type: "warning",
        autofocus: false,
      });
    } catch {
      return;
    }
    const result = await assetsApi.deleteImages(ids);
    ElMessage.success(`已删除 ${result.deleted} 张，释放 ${formatBytes(result.freed_bytes ?? 0)}`);
    try {
      await load(true);
    } finally {
      // 删除已经生效：即使刷新列表失败，也要让父组件重新拉一次计数
      emit("changed");
    }
  } catch (err) {
    // 以前这里是裸 await：失败会变成未捕获的 rejection，用户什么提示都看不到
    ElMessage.error(err instanceof Error ? err.message : "删除图片失败");
  } finally {
    deleting.value = false;
  }
}

watch([bookFilter, onlyCurrent], () => {
  // 先清选中再请求：请求失败时也不会留着「看不见的勾选」被误删
  selected.value = [];
  void load(true);
});

onMounted(() => void load(true));
</script>

<template>
  <section v-loading="loading" class="ia">
    <header class="ia-head">
      <h3>
        图片
        <small>{{ total }} 张</small>
      </h3>
      <div class="ia-actions">
        <label class="ia-check">
          <input v-model="onlyCurrent" type="checkbox" />
          只看当前生效
        </label>
        <el-select
          v-model="bookFilter"
          clearable
          placeholder="全部书"
          size="small"
          style="width: 150px"
        >
          <el-option
            v-for="book in props.books"
            :key="book.id"
            :label="book.title"
            :value="book.id"
          />
        </el-select>
        <button class="ghost" @click="load(true)">
          <el-icon><Refresh /></el-icon>
          刷新
        </button>
      </div>
    </header>

    <div v-if="items.length" class="ia-tools">
      <label class="ia-check">
        <input type="checkbox" :checked="allSelected" @change="toggleAll" />
        全选已加载的 {{ items.length }} 张
      </label>
      <button
        class="ghost danger tiny"
        :disabled="!selected.length || deleting"
        @click="remove(selected, `选中的 ${selected.length} 张图`)"
      >
        <el-icon><Delete /></el-icon>
        删除选中（{{ selected.length }}）
      </button>
    </div>

    <div class="ia-grid">
      <article
        v-for="item in items"
        :key="item.id"
        class="ia-card"
        :class="{ on: isSelected(item.id) }"
      >
        <input
          type="checkbox"
          class="ia-pick"
          :checked="isSelected(item.id)"
          @change="toggleSelect(item.id)"
        />
        <img v-if="item.url" :src="item.url" :alt="item.path" loading="lazy" />
        <div class="ia-meta">
          <b>{{ item.book_title }}</b>
          <span>
            {{ item.width }}×{{ item.height }} · {{ formatBytes(item.bytes ?? 0) }}
          </span>
          <span>{{ item.model }}</span>
          <span v-if="item.is_current" class="ia-current">当前生效</span>
          <button class="ghost danger tiny" :disabled="deleting" @click="remove([item.id], '这张图')">
            删除
          </button>
        </div>
      </article>
    </div>

    <p v-if="!items.length && !loading" class="ia-empty">没有图片。生成插图后会出现在这里。</p>
    <div v-if="hasMore" class="ia-more">
      <button class="ghost" @click="load(false)">加载更多（已显示 {{ items.length }}/{{ total }}）</button>
    </div>
  </section>
</template>

<style scoped>
.ia-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-3);
  margin-bottom: var(--sp-2);
}
.ia-head h3 {
  margin: 0;
  font-size: 1rem;
  letter-spacing: 0.04em;
}
.ia-head h3 small {
  margin-left: var(--sp-2);
  color: var(--fg-3);
  font-weight: normal;
  font-size: var(--fs-micro);
}
.ia-actions {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}
.ia-check {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--fg-3);
  font-size: 12px;
  cursor: pointer;
}
.ia-check input {
  accent-color: var(--accent);
}
.ia-tools {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  margin-bottom: var(--sp-2);
}
.ia-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: var(--sp-3);
}
.ia-card {
  position: relative;
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--bg);
}
.ia-card.on {
  outline: 2px solid var(--accent);
}
.ia-pick {
  position: absolute;
  top: var(--sp-2);
  left: var(--sp-2);
  z-index: 1;
  accent-color: var(--accent);
}
.ia-card img {
  display: block;
  width: 100%;
  aspect-ratio: 3 / 2;
  object-fit: cover;
  background: var(--bg-2);
}
.ia-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-2);
  color: var(--fg-3);
  font-size: 0.78rem;
}
.ia-meta b {
  color: var(--fg);
}
.ia-current {
  color: var(--accent-2);
}
.ia-meta button {
  align-self: flex-start;
  margin-top: var(--sp-1);
}
.ia-more {
  display: flex;
  justify-content: center;
  margin-top: var(--sp-3);
}
.ia-empty {
  padding: var(--sp-5);
  color: var(--fg-3);
  text-align: center;
}
</style>
