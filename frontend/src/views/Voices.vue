<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ArrowLeft } from "@element-plus/icons-vue";

import { booksApi, type Book } from "@/api/books";
import GithubLink from "@/components/GithubLink.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";
import VoicePanel from "@/components/VoicePanel.vue";

const props = defineProps<{ bookId: number }>();
const router = useRouter();
const book = ref<Book | null>(null);

onMounted(async () => {
  try {
    book.value = await booksApi.get(props.bookId);
  } catch {
    book.value = null;
  }
});
</script>

<template>
  <div class="voices-view">
    <header class="page-head">
      <div>
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>音色与朗读</h1>
        <p class="sub">
          {{ book?.title ?? `书 #${bookId}` }} · 旁白与角色分开配音，可试听、可克隆、可逐句纠正。
        </p>
      </div>
      <div class="tools">
        <GithubLink />
        <ThemeToggle />
        <button class="ghost" @click="router.push({ name: 'reader', params: { bookId } })">
          <el-icon><ArrowLeft /></el-icon>
          回到阅读
        </button>
      </div>
    </header>

    <VoicePanel :book-id="bookId" />
  </div>
</template>

<style scoped>
.voices-view {
  max-width: 1080px;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-8);
}

.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
  margin-bottom: var(--sp-5);
}

.kicker {
  color: var(--fg-3);
  font-size: var(--fs-micro);
  letter-spacing: var(--ls-ui);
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

/* 手机：留白收一档，页眉与工具条各自换行（与 app.css 的断点保持一致） */
@media (max-width: 720px) {
  .voices-view {
    padding: var(--sp-4) var(--sp-4) var(--sp-6);
  }
  .voices-view .page-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
    margin-bottom: var(--sp-4);
  }
  .voices-view .page-head .tools {
    flex-wrap: wrap;
    width: 100%;
    margin: 0;
  }
  h1 {
    font-size: 2rem;
  }
}
</style>
