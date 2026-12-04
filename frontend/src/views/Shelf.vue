<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  ChatDotRound,
  DataLine,
  Files,
  MoreFilled,
  Setting,
  Tickets,
  UploadFilled,
} from "@element-plus/icons-vue";

import { booksApi, type Book } from "@/api/books";
import ChatPanel from "@/components/ChatPanel.vue";
import CoverDialog from "@/components/CoverDialog.vue";
import IndexPanel from "@/components/IndexPanel.vue";
import GithubLink from "@/components/GithubLink.vue";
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

/** 封面弹窗：上传本地图片，或用图像模型生成。 */
const coverBook = ref<Book | null>(null);
const coverOpen = ref(false);

function openCover(book: Book) {
  closeMenu();
  coverBook.value = book;
  coverOpen.value = true;
}

function onCoverSaved(updated: Book) {
  books.value = books.value.map((item) => (item.id === updated.id ? updated : item));
  // 换/删封面期间用户可能已经切到另一本书：只更新那本书的数据，别把对话框拽回去
  if (coverBook.value?.id === updated.id) coverBook.value = updated;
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
    // 页面刷新时可能正有书在删：把任务找回来，进度条接着走
    for (const book of books.value) {
      if (book.status !== "deleting" || deleting.value[book.id] || deleteTimers.has(book.id)) {
        continue;
      }
      const jobs = await booksApi.jobs({ kind: "book_delete", ref_id: book.id, limit: 5 });
      const active = (jobs.items ?? []).find(
        (job) => job.status === "running" || job.status === "queued",
      );
      if (active) {
        deleting.value[book.id] = {
          jobId: active.id,
          progress: active.progress ?? 0,
          detail: active.detail || "删除中…",
          status: active.status,
        };
        void pollDelete(book, active.id);
      }
    }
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
  if (isDeleting(book)) return;
  void router.push({ name: "reader", params: { bookId: book.id } });
}

function isDeleting(book: Book): boolean {
  return Boolean(deleting.value[book.id]) || book.status === "deleting";
}

function deletePct(book: Book): number {
  return Math.max(0, Math.min(100, deleting.value[book.id]?.progress ?? 0));
}

/** 删书进度：book_id → 后台任务进度。书先留在书架上，删完再消失。 */
const deleting = ref<
  Record<number, { jobId: number; progress: number; detail: string; status: string }>
>({});
const deleteTimers = new Map<number, number>();

function stopDeletePoll(bookId: number) {
  const timer = deleteTimers.get(bookId);
  if (timer) window.clearInterval(timer);
  deleteTimers.delete(bookId);
}

async function pollDelete(book: Book, jobId: number) {
  stopDeletePoll(book.id);
  const tick = async () => {
    try {
      const job = await booksApi.job(jobId);
      const current = deleting.value[book.id];
      if (current) {
        current.progress = job.progress ?? 0;
        current.detail = job.detail || (job.status === "queued" ? "排队中…" : "");
        current.status = job.status;
      }
      if (job.status === "done") {
        stopDeletePoll(book.id);
        delete deleting.value[book.id];
        books.value = books.value.filter((item) => item.id !== book.id);
        ElMessage.success(`《${book.title}》已删除`);
        await refresh();
      } else if (job.status === "failed" || job.status === "canceled") {
        stopDeletePoll(book.id);
        delete deleting.value[book.id];
        ElMessage.error(`删除失败：${job.error || "原因未知"}`);
        await refresh();
      }
    } catch {
      // 单次轮询失败不致命，下一次接着来
    }
  };
  deleteTimers.set(book.id, window.setInterval(() => void tick(), 900));
  await tick();
}

async function remove(book: Book) {
  closeMenu();
  if (deleting.value[book.id]) return;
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
    const result = await booksApi.remove(book.id);
    deleting.value[book.id] = {
      jobId: result.job_id,
      progress: 0,
      detail: "已加入删除队列",
      status: "queued",
    };
    ElMessage.info("已加入删除队列，完成前这本仍会留在书架上");
    await pollDelete(book, result.job_id);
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
  for (const bookId of [...deleteTimers.keys()]) stopDeletePoll(bookId);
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
        <GithubLink />
        <ThemeToggle />
        <button class="ghost icon-btn" title="书灵：跨书问答" @click="chatOpen = true">
          <el-icon><ChatDotRound /></el-icon>
          <span class="lbl">书灵</span>
        </button>
        <button
          class="ghost icon-btn"
          title="模型供应商：已配置 / 未配置一览"
          @click="router.push({ name: 'providers' })"
        >
          <el-icon><Setting /></el-icon>
          <span class="lbl">模型配置</span>
        </button>
        <button class="ghost icon-btn" title="用量与预算" @click="router.push({ name: 'usage' })">
          <el-icon><DataLine /></el-icon>
          <span class="lbl">用量</span>
        </button>
        <button class="ghost icon-btn" title="后台任务与进度" @click="router.push({ name: 'tasks' })">
          <el-icon><Tickets /></el-icon>
          <span class="lbl">任务</span>
        </button>
        <button class="ghost icon-btn" title="提示词与产出物" @click="router.push({ name: 'manage' })">
          <el-icon><Files /></el-icon>
          <span class="lbl">管理</span>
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
        :class="{ deleting: isDeleting(book) }"
        tabindex="0"
        :aria-label="book.title"
        @click="openBook(book)"
        @keydown.enter="openBook(book)"
        @contextmenu.prevent="isDeleting(book) ? null : openMenu(book, $event)"
      >
        <div class="card-body">
          <div class="card-cover" :class="{ empty: !book.cover_url }">
            <img
              v-if="book.cover_url"
              :src="book.cover_url"
              :alt="`${book.title} 封面`"
              loading="lazy"
            />
            <span v-else>{{ book.title.slice(0, 1) }}</span>
          </div>
          <div class="card-info">
            <div class="card-top">
              <span class="fmt">{{ book.source_format }}</span>
              <!-- 平时不显示，悬停或键盘聚焦时才出现；误删风险降到最低 -->
              <button
                v-if="!isDeleting(book)"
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
            <div v-if="book.warnings?.length && !isDeleting(book)" class="warn">
              {{ book.warnings[0] }}
            </div>
          </div>
        </div>

        <div v-if="isDeleting(book)" class="del-box" @click.stop>
          <div class="del-bar"><i :style="{ width: `${deletePct(book)}%` }" /></div>
          <p class="del-text">
            正在删除 {{ deletePct(book) }}%
            <span v-if="deleting[book.id]?.detail">· {{ deleting[book.id].detail }}</span>
          </p>
        </div>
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
        <button type="button" @click="openCover(menu!.book)">封面…</button>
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

    <CoverDialog
      v-if="coverBook"
      :book="coverBook"
      :open="coverOpen"
      @close="coverOpen = false"
      @saved="onCoverSaved"
    />

    <ChatPanel :book-id="null" :open="chatOpen" @close="chatOpen = false" @cite="onCite" />
  </div>
</template>
