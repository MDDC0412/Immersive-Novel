<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { booksApi, type Book } from "@/api/books";
import CharacterPanel from "@/components/CharacterPanel.vue";
import GithubLink from "@/components/GithubLink.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";

/** 独立角色卡页：/books/:bookId/cast。场景抽屉里也有入口。 */
const props = defineProps<{ bookId: number }>();
const router = useRouter();
const book = ref<Book | null>(null);

onMounted(async () => {
  try {
    book.value = await booksApi.get(props.bookId);
  } catch {
    // 书名拿不到不影响编辑角色卡
  }
});
</script>

<template>
  <div class="cast-page">
    <header class="shelf-head">
      <div class="brand">
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>角色卡</h1>
        <p class="sub">
          {{ book?.title ?? "…" }} · 选「角色卡」档位生图时，会把出场角色的外貌拼进提示词。
        </p>
      </div>
      <div class="tools">
        <GithubLink />
        <ThemeToggle />
        <button class="ghost" @click="router.push(`/books/${props.bookId}`)">← 回到阅读</button>
        <button class="ghost" @click="router.push({ name: 'shelf' })">书架</button>
      </div>
    </header>

    <main class="body">
      <CharacterPanel :book-id="props.bookId" />
    </main>
  </div>
</template>

<style scoped>
.cast-page {
  min-height: 100dvh;
}
.cast-page .shelf-head {
  max-width: 1180px;
  margin: 0 auto;
  padding: var(--sp-5);
}
.body {
  max-width: 1180px;
  margin: 0 auto;
  padding: var(--sp-5);
}

/* 手机：留白收一档（与 app.css 的断点保持一致） */
@media (max-width: 720px) {
  .cast-page .shelf-head,
  .body {
    padding: var(--sp-4) var(--sp-4) var(--sp-6);
  }
  .cast-page .shelf-head {
    padding-bottom: var(--sp-3);
  }
  .cast-page .shelf-head .tools {
    flex-wrap: wrap;
    width: 100%;
    margin: 0;
  }
}
</style>
