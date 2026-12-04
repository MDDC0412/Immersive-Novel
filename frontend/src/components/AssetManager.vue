<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Search } from "@element-plus/icons-vue";

import { assetsApi, type AssetsOverview, type OrphanScan } from "@/api/assets";
import { booksApi, type Book } from "@/api/books";
import AudioAssets from "@/components/AudioAssets.vue";
import ImageAssets from "@/components/ImageAssets.vue";
import { formatBytes } from "@/utils/format";

/**
 * 产出物：图片 / 音频 / 孤儿文件。
 * 图片与音频各自成块（按书/章分组、可筛选分页），删除都会同时删数据库记录与磁盘文件。
 */
const overview = ref<AssetsOverview | null>(null);
const books = ref<Book[]>([]);
const orphans = ref<OrphanScan | null>(null);
const scanning = ref(false);

const imageBytes = computed(() => overview.value?.images?.bytes ?? 0);
const audioBytes = computed(() => overview.value?.audio?.bytes ?? 0);
const freeBytes = computed(() => overview.value?.disk?.free ?? 0);

async function loadOverview() {
  try {
    overview.value = await assetsApi.overview();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "读取产出物失败");
  }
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
  ElMessage.success(`清理 ${result.deleted} 个，释放 ${formatBytes(result.freed_bytes ?? 0)}`);
  await scan();
  await loadOverview();
}

onMounted(async () => {
  try {
    books.value = await booksApi.list();
  } catch {
    // 书架拿不到时只是筛选少一项，不影响产出物列表
  }
  await loadOverview();
});
</script>

<template>
  <section class="am">
    <header class="am-head">
      <div>
        <h2>产出物</h2>
        <p class="am-sub">图片、音频与磁盘占用；删除会同时清理数据库记录与文件。</p>
      </div>
    </header>

    <div class="am-stats">
      <div>
        <span>图片</span>
        <b>{{ overview?.images?.files ?? 0 }}</b>
        <small>{{ formatBytes(imageBytes) }}</small>
      </div>
      <div>
        <span>音频</span>
        <b>{{ overview?.audio?.files ?? 0 }}</b>
        <small>{{ formatBytes(audioBytes) }}</small>
      </div>
      <div>
        <span>磁盘剩余</span>
        <b>{{ formatBytes(freeBytes) }}</b>
        <small>data/ 所在盘</small>
      </div>
    </div>

    <section class="am-block">
      <AudioAssets :books="books" @changed="loadOverview" />
    </section>

    <section class="am-block">
      <ImageAssets :books="books" @changed="loadOverview" />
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
            <span>{{ formatBytes(item.bytes ?? 0) }}</span>
          </li>
          <li v-for="item in orphans.missing ?? []" :key="`m-${item.path}`" class="bad">
            <span class="am-tag">坏引用</span>
            <code>{{ item.path }}</code>
            <span>{{ item.reason }}</span>
          </li>
        </ul>
        <p
          v-if="!(orphans.orphans?.length ?? 0) && !(orphans.missing?.length ?? 0)"
          class="am-empty"
        >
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
  align-items: center;
  gap: var(--sp-2);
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

/* 手机：三个统计块改成一行一个，标题与操作按钮允许换行
   （断点与 app.css 保持一致） */
@media (max-width: 720px) {
  .am-stats {
    grid-template-columns: 1fr;
    gap: var(--sp-2);
  }
  .am-block-head {
    flex-wrap: wrap;
  }
  .am-actions {
    flex-wrap: wrap;
  }
}
</style>
