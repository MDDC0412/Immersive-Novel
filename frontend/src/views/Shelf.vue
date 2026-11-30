<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";

import { booksApi, type Book } from "@/api/books";
import { useCapabilityStore } from "@/stores/capability";

const router = useRouter();
const capability = useCapabilityStore();

const books = ref<Book[]>([]);
const loading = ref(false);
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

const formatsLabel = computed(() => capability.formats.join(" / ") || "txt / md / docx / epub");

async function refresh() {
  loading.value = true;
  try {
    books.value = await booksApi.list();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "加载书架失败");
  } finally {
    loading.value = false;
  }
}

async function onPick(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;

  uploading.value = true;
  try {
    const book = await booksApi.upload(file);
    ElMessage.success(`已入库：${book.title}（${book.chapter_count} 章）`);
    await refresh();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "上传失败");
  } finally {
    uploading.value = false;
  }
}

async function remove(book: Book) {
  try {
    await ElMessageBox.confirm(`删除《${book.title}》及其全部章节？`, "确认删除", {
      confirmButtonText: "删除",
      cancelButtonText: "取消",
      type: "warning",
    });
  } catch {
    return;
  }
  try {
    await booksApi.remove(book.id);
    ElMessage.success("已删除");
    await refresh();
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : "删除失败");
  }
}

function open(book: Book) {
  void router.push({ name: "reader", params: { bookId: book.id } });
}

onMounted(() => {
  void refresh();
  void capability.load();
});
</script>

<template>
  <div class="shelf">
    <header class="shelf-head">
      <div class="brand">
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>书架</h1>
        <p class="sub">
          支持 {{ formatsLabel }}；上传后自动切章，可随时修正。
        </p>
      </div>

      <div class="caps">
        <span
          v-for="(state, name) in capability.snapshot?.providers ?? {}"
          :key="name"
          class="cap"
          :class="state.state"
        >
          {{ name }}<b>{{ state.state === "ready" ? "已配置" : "未配置" }}</b>
        </span>
      </div>
    </header>

    <section class="uploader" :class="{ busy: uploading }">
      <input ref="fileInput" type="file" hidden accept=".txt,.md,.docx,.epub" @change="onPick" />
      <button class="drop" :disabled="uploading" @click="fileInput?.click()">
        <span class="plus">＋</span>
        <span class="t">{{ uploading ? "正在解析并切章…" : "上传一本小说" }}</span>
        <span class="s">{{ formatsLabel }}　上限 50 MB</span>
      </button>
      <p v-if="!capability.docReady && capability.snapshot" class="hint">
        {{ capability.snapshot.parsing.doc_hint }}
      </p>
    </section>

    <section v-loading="loading" class="grid">
      <article v-for="book in books" :key="book.id" class="card" @click="open(book)">
        <div class="card-top">
          <span class="fmt">{{ book.source_format }}</span>
          <button class="del" title="删除" @click.stop="remove(book)">×</button>
        </div>
        <h2>{{ book.title }}</h2>
        <div class="meta">
          <span>{{ book.chapter_count }} 章</span>
          <span>{{ book.total_chars.toLocaleString() }} 字</span>
        </div>
        <div v-if="book.warnings?.length" class="warn">{{ book.warnings[0] }}</div>
      </article>

      <p v-if="!loading && books.length === 0" class="empty">
        书架还是空的。上传一个 <code>.txt</code> 就能开始读。
      </p>
    </section>
  </div>
</template>
