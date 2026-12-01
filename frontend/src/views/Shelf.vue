<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { ChatDotRound, MoreFilled, Setting, UploadFilled } from "@element-plus/icons-vue";

import { booksApi, type Book } from "@/api/books";
import ChatPanel from "@/components/ChatPanel.vue";
import IndexPanel from "@/components/IndexPanel.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";
import { useCapabilityStore } from "@/stores/capability";

const router = useRouter();
const capability = useCapabilityStore();

const books = ref<Book[]>([]);
const loading = ref(false);
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

/** 右键 / 「⋯」呼出的操作菜单。坐标是视口坐标，菜单用 position: fixed。 */
const menu = ref<{ book: Book; x: number; y: number } | null>(null);
const menuStyle = computed(() =>
  menu.value ? { left: `${menu.value.x}px`, top: `${menu.value.y}px` } : {},
);

/** 索引面板：打开时把这本书带进去。 */
const indexBook = ref<Book | null>(null);
const indexOpen = ref(false);

function openIndex(book: Book) {
  closeMenu();
  indexBook.value = book;
  indexOpen.value = true;
}

/** 书架上的对话是「全局模式」：跨书问答，不绑某本书。 */
const chatOpen = ref(false);

function onCite(citation: { book_id: number; chapter_idx: number; seg_start: number }) {
  chatOpen.value = false;
  // 跨页跳转带不了 props，先把「要看哪一段」存一下，阅读器加载完再取
  localStorage.setItem(
    "novel:pending-cite",
    JSON.stringify({ chapter_idx: citation.chapter_idx, seg_start: citation.seg_start }),
  );
  void router.push({ name: "reader", params: { bookId: citation.book_id } });
}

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

/**
 * 打开操作菜单。
 * 「⋯」按钮按按钮左下角定位；右键按鼠标位置定位，并夹在视口内避免被裁掉。
 */
function openMenu(book: Book, event: MouseEvent | KeyboardEvent) {
  // 键盘触发时没有鼠标坐标，一律按「⋯」按钮的位置对齐
  const rect = (event.currentTarget as HTMLElement | null)?.getBoundingClientRect();
  const rawX = rect ? rect.left : (event as MouseEvent).clientX;
  const rawY = rect ? rect.bottom + 6 : (event as MouseEvent).clientY;
  menu.value = {
    book,
    x: Math.max(8, Math.min(rawX, window.innerWidth - 168)),
    y: Math.max(8, Math.min(rawY, window.innerHeight - 120)),
  };
}

function closeMenu() {
  menu.value = null;
}

function openBook(book: Book) {
  closeMenu();
  void router.push({ name: "reader", params: { bookId: book.id } });
}

async function remove(book: Book) {
  closeMenu();
  try {
    await ElMessageBox.confirm(
      `删除《${book.title}》？\n正文、章节、朗读音频与索引会一起删除，无法恢复。`,
      "确认删除",
      {
        confirmButtonText: "删除这本书",
        cancelButtonText: "取消",
        confirmButtonClass: "el-button--danger",
        type: "warning",
        distinguishCancelAndClose: true,
        // 不预聚焦确认按钮：确认框弹出时连按回车不会把书删掉
        autofocus: false,
      },
    );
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

function onEsc(event: KeyboardEvent) {
  if (event.key === "Escape") closeMenu();
}

onMounted(() => {
  void refresh();
  void capability.load();
  window.addEventListener("click", closeMenu);
  window.addEventListener("scroll", closeMenu, true);
  window.addEventListener("keydown", onEsc);
});

onBeforeUnmount(() => {
  window.removeEventListener("click", closeMenu);
  window.removeEventListener("scroll", closeMenu, true);
  window.removeEventListener("keydown", onEsc);
});
</script>

<template>
  <div class="shelf">
    <header class="shelf-head">
      <div class="brand">
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>书架</h1>
        <p class="sub">支持 {{ formatsLabel }}；上传后自动切章，可随时修正。</p>
      </div>

      <div class="shelf-head-right">
        <ThemeToggle />
        <button class="ghost icon-btn" @click="chatOpen = true">
          <el-icon><ChatDotRound /></el-icon>
          书灵
        </button>
        <button
          class="ghost icon-btn"
          title="模型供应商：已配置 / 未配置一览"
          @click="router.push({ name: 'providers' })"
        >
          <el-icon><Setting /></el-icon>
          模型配置
        </button>
      </div>
    </header>

    <section class="uploader" :class="{ busy: uploading }">
      <input ref="fileInput" type="file" hidden accept=".txt,.md,.docx,.epub" @change="onPick" />
      <button class="drop" :disabled="uploading" @click="fileInput?.click()">
        <el-icon class="plus"><UploadFilled /></el-icon>
        <span class="t">{{ uploading ? "正在解析并切章…" : "上传一本小说" }}</span>
        <span class="s">{{ formatsLabel }}　上限 50 MB</span>
      </button>
      <p v-if="!capability.docReady && capability.snapshot" class="hint">
        {{ capability.snapshot.parsing.doc_hint }}
      </p>
    </section>

    <section v-loading="loading" class="grid">
      <article
        v-for="book in books"
        :key="book.id"
        class="card"
        tabindex="0"
        :aria-label="book.title"
        @click="openBook(book)"
        @keydown.enter="openBook(book)"
        @contextmenu.prevent="openMenu(book, $event)"
      >
        <div class="card-top">
          <span class="fmt">{{ book.source_format }}</span>
          <!-- 平时不显示，悬停或键盘聚焦时才出现；误删风险降到最低 -->
          <button
            class="more"
            type="button"
            title="更多操作（也可以直接右键）"
            aria-label="更多操作"
            @click.stop="openMenu(book, $event)"
            @keydown.enter.stop.prevent="openMenu(book, $event)"
          >
            <el-icon><MoreFilled /></el-icon>
          </button>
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

    <Teleport to="body">
      <div
        v-if="menu"
        class="ctx"
        :style="menuStyle"
        @click.stop
        @contextmenu.prevent
        @keydown.esc="closeMenu"
      >
        <button type="button" @click="openBook(menu!.book)">打开</button>
        <button type="button" @click="openIndex(menu!.book)">索引 / 入库…</button>
        <button type="button" class="danger" @click="remove(menu!.book)">删除…</button>
      </div>
    </Teleport>

    <IndexPanel
      v-if="indexBook"
      :book="indexBook"
      :open="indexOpen"
      @close="indexOpen = false"
    />

    <ChatPanel :book-id="null" :open="chatOpen" @close="chatOpen = false" @cite="onCite" />
  </div>
</template>
