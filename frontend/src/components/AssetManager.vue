<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Delete, Refresh, Search } from "@element-plus/icons-vue";

import {
  assetsApi,
  type AssetsOverview,
  type AudioAsset,
  type ImageAsset,
  type OrphanScan,
} from "@/api/assets";
import { booksApi, type Book } from "@/api/books";

/**
 * 产出物：图片 / 音频 / 孤儿文件。
 * 删除会同时删数据库记录与磁盘文件；删之前必须二次确认。
 */
const overview = ref<AssetsOverview | null>(null);
const images = ref<ImageAsset[]>([]);
const audios = ref<AudioAsset[]>([]);
const orphans = ref<OrphanScan | null>(null);
const books = ref<Book[]>([]);
const bookFilter = ref<number | undefined>(undefined);
const loading = ref(false);
const scanning = ref(false);

const selectedImages = ref<number[]>([]);
const selectedAudios = ref<number[]>([]);

const imageBytes = computed(() => overview.value?.images?.bytes ?? 0);
const audioBytes = computed(() => overview.value?.audio?.bytes ?? 0);
const freeBytes = computed(() => overview.value?.disk?.free ?? 0);

function mb(bytes: number) {
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

async function load() {
  loading.value = true;
  try {
    const [summary, imageList, audioList, shelf] = await Promise.all([
      assetsApi.overview(),
      assetsApi.images(bookFilter.value),
      assetsApi.audio(bookFilter.value),
      books.value.length ? Promise.resolve(books.value) : booksApi.list(),
    ]);
    overview.value = summary;
    images.value = imageList;
    audios.value = audioList;
    books.value = shelf;
    selectedImages.value = [];
    selectedAudios.value = [];
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取产出物失败");
  } finally {
    loading.value = false;
  }
}

async function removeImages(ids: number[]) {
  if (!ids.length) return;
  try {
    await ElMessageBox.confirm(`删除 ${ids.length} 张图？文件会一起删掉，不可恢复。`, "确认删除", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
      autofocus: false,
    });
  } catch {
    return;
  }
  const result = await assetsApi.deleteImages(ids);
  ElMessage.success(`已删除 ${result.deleted} 张，释放 ${mb(result.freed_bytes)}`);
  await load();
}

async function removeAudios(ids: number[]) {
  if (!ids.length) return;
  try {
    await ElMessageBox.confirm(
      `删除 ${ids.length} 段音频？对应句子会回到「待合成」，下次播放重新生成。`,
      "确认删除",
      { confirmButtonText: "删除", cancelButtonText: "取消", type: "warning", autofocus: false },
    );
  } catch {
    return;
  }
  const result = await assetsApi.deleteAudio(ids);
  ElMessage.success(`已删除 ${result.deleted} 段，释放 ${mb(result.freed_bytes)}`);
  await load();
}

async function scan() {
  scanning.value = true;
  try {
    orphans.value = await assetsApi.orphans();
    ElMessage.success(
      `扫描完成：孤儿 ${orphans.value?.orphans?.length ?? 0} 个，坏引用 ${orphans.value?.missing?.length ?? 0} 个`,
    );
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "扫描失败");
  } finally {
    scanning.value = false;
  }
}

async function cleanOrphans() {
  const list = orphans.value?.orphans ?? [];
  if (!list.length) return;
  try {
    await ElMessageBox.confirm(
      `删除 ${list.length} 个没人引用的文件？删除前会再校验一次引用。`,
      "确认清理",
      { confirmButtonText: "清理", cancelButtonText: "取消", type: "warning", autofocus: false },
    );
  } catch {
    return;
  }
  const result = await assetsApi.deleteOrphans(list.map((item) => item.path));
  ElMessage.success(`清理 ${result.deleted} 个，释放 ${mb(result.freed_bytes)}`);
  await scan();
  await load();
}

onMounted(() => void load());
</script>

<template>
  <section v-loading="loading" class="am">
    <header class="am-head">
      <div>
        <h2>产出物</h2>
        <p class="am-sub">图片、音频与磁盘占用；删除会同时清理数据库记录与文件。</p>
      </div>
      <div class="am-actions">
        <el-select
          v-model="bookFilter"
          clearable
          placeholder="全部书"
          size="small"
          style="width: 160px"
          @change="load"
        >
          <el-option v-for="book in books" :key="book.id" :label="book.title" :value="book.id" />
        </el-select>
        <button class="ghost" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </button>
      </div>
    </header>

    <div class="am-stats">
      <div><span>图片</span><b>{{ overview?.images?.files ?? 0 }}</b><small>{{ mb(imageBytes) }}</small></div>
      <div><span>音频</span><b>{{ overview?.audio?.files ?? 0 }}</b><small>{{ mb(audioBytes) }}</small></div>
      <div><span>磁盘剩余</span><b>{{ mb(freeBytes) }}</b><small>data/ 所在盘</small></div>
    </div>

    <section class="am-block">
      <div class="am-block-head">
        <h3>图片 <small>{{ images.length }} 条</small></h3>
        <button class="ghost danger" :disabled="!selectedImages.length" @click="removeImages(selectedImages)">
          <el-icon><Delete /></el-icon>
          删除选中（{{ selectedImages.length }}）
        </button>
      </div>
      <div class="am-grid">
        <article v-for="item in images" :key="item.id" class="am-image" :class="{ on: selectedImages.includes(item.id) }">
          <el-checkbox
            :model-value="selectedImages.includes(item.id)"
            class="am-check"
            @change="
              selectedImages = selectedImages.includes(item.id)
                ? selectedImages.filter((id) => id !== item.id)
                : [...selectedImages, item.id]
            "
          />
          <img v-if="item.url" :src="item.url" :alt="item.path" loading="lazy" />
          <div class="am-image-meta">
            <b>{{ item.book_title }}</b>
            <span>{{ item.width }}×{{ item.height }} · {{ mb(item.bytes) }}</span>
            <span>{{ item.model }}</span>
            <button class="ghost danger" @click="removeImages([item.id])">删除</button>
          </div>
        </article>
        <p v-if="!images.length" class="am-empty">没有图片。</p>
      </div>
    </section>

    <section class="am-block">
      <div class="am-block-head">
        <h3>音频 <small>{{ audios.length }} 条</small></h3>
        <button class="ghost danger" :disabled="!selectedAudios.length" @click="removeAudios(selectedAudios)">
          <el-icon><Delete /></el-icon>
          删除选中（{{ selectedAudios.length }}）
        </button>
      </div>
      <table class="am-table">
        <thead>
          <tr>
            <th></th>
            <th>书 / 章</th>
            <th>句子</th>
            <th>时长</th>
            <th>大小</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in audios" :key="item.id">
            <td>
              <el-checkbox
                :model-value="selectedAudios.includes(item.id)"
                @change="
                  selectedAudios = selectedAudios.includes(item.id)
                    ? selectedAudios.filter((id) => id !== item.id)
                    : [...selectedAudios, item.id]
                "
              />
            </td>
            <td>{{ item.book_title }} · 第 {{ item.chapter_idx + 1 }} 章</td>
            <td class="am-text">{{ item.text }}</td>
            <td>{{ (item.duration_ms / 1000).toFixed(1) }}s</td>
            <td>{{ mb(item.bytes) }}</td>
            <td>
              <button class="ghost danger" @click="removeAudios([item.id])">删除</button>
            </td>
          </tr>
          <tr v-if="!audios.length">
            <td colspan="6" class="am-empty">没有音频。</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="am-block">
      <div class="am-block-head">
        <h3>孤儿文件</h3>
        <div class="am-actions">
          <button class="ghost" :disabled="scanning" @click="scan">
            <el-icon><Search /></el-icon>
            {{ scanning ? "扫描中…" : "扫描" }}
          </button>
          <button
            class="ghost danger"
            :disabled="!(orphans?.orphans?.length ?? 0)"
            @click="cleanOrphans"
          >
            清理孤儿
          </button>
        </div>
      </div>
      <template v-if="orphans">
        <p class="am-sub">
          孤儿 {{ orphans.orphans?.length ?? 0 }} 个 · 坏引用 {{ orphans.missing?.length ?? 0 }} 个
        </p>
        <ul class="am-orphans">
          <li v-for="item in orphans.orphans ?? []" :key="item.path">
            <span class="am-tag">{{ item.kind }}</span>
            <code>{{ item.path }}</code>
            <span>{{ mb(item.bytes) }}</span>
          </li>
          <li v-for="item in orphans.missing ?? []" :key="`m-${item.path}`" class="bad">
            <span class="am-tag">坏引用</span>
            <code>{{ item.path }}</code>
            <span>{{ item.reason }}</span>
          </li>
        </ul>
        <p v-if="!(orphans.orphans?.length ?? 0) && !(orphans.missing?.length ?? 0)" class="am-empty">
          干净：没有孤儿文件，也没有坏引用。
        </p>
      </template>
      <p v-else class="am-empty">点「扫描」检查磁盘上有没有没人引用的文件。</p>
    </section>
  </section>
</template>

<style scoped>
.am-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
}

.am-head h2 {
  margin: 0;
  font-family: var(--font-kai);
  font-size: 1.3rem;
  letter-spacing: 0.05em;
}

.am-sub {
  margin: var(--sp-1) 0 var(--sp-3);
  color: var(--fg-3);
  font-size: 0.86rem;
}

.am-actions {
  display: flex;
  gap: var(--sp-2);
  align-items: center;
}

.am-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--sp-3);
  margin: var(--sp-3) 0 var(--sp-5);
}

.am-stats > div {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-3);
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.am-stats span,
.am-stats small {
  color: var(--fg-3);
  font-size: var(--fs-micro);
}

.am-stats b {
  font-size: 1.2rem;
}

.am-block {
  margin-bottom: var(--sp-6);
}

.am-block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  margin-bottom: var(--sp-3);
}

.am-block-head h3 {
  margin: 0;
  font-size: 1rem;
  letter-spacing: 0.04em;
}

.am-block-head h3 small {
  color: var(--fg-3);
  font-weight: normal;
  margin-left: var(--sp-2);
}

.am-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  gap: var(--sp-3);
}

.am-image {
  position: relative;
  border: 1px solid var(--hair);
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--bg);
}

.am-image.on {
  outline: 2px solid var(--accent);
}

.am-image img {
  display: block;
  width: 100%;
  aspect-ratio: 3 / 2;
  object-fit: cover;
  background: var(--bg-2);
}

.am-check {
  position: absolute;
  top: var(--sp-2);
  left: var(--sp-2);
  padding: 2px 6px;
  border-radius: var(--radius-sm);
  background: var(--glass);
}

.am-image-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-2);
  font-size: 0.78rem;
  color: var(--fg-3);
}

.am-image-meta b {
  color: var(--fg);
}

.am-image-meta button {
  align-self: flex-start;
  margin-top: var(--sp-1);
}

.am-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.86rem;
}

.am-table th,
.am-table td {
  padding: var(--sp-2) var(--sp-3);
  text-align: left;
  border-bottom: 1px solid var(--hair);
  vertical-align: middle;
}

.am-table th {
  color: var(--fg-3);
  font-weight: normal;
  font-size: var(--fs-micro);
  letter-spacing: 0.1em;
}

.am-text {
  max-width: 360px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.am-orphans {
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 0.82rem;
}

.am-orphans li {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-1) 0;
  border-bottom: 1px dashed var(--hair);
}

.am-orphans li.bad {
  color: var(--accent);
}

.am-tag {
  flex: none;
  padding: 1px 6px;
  border: 1px solid var(--hair);
  border-radius: var(--radius-pill);
  font-size: var(--fs-micro);
  color: var(--fg-3);
}

.am-orphans code {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.am-empty {
  padding: var(--sp-4);
  color: var(--fg-3);
  text-align: center;
}
</style>
