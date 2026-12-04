<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { ArrowLeft } from "@element-plus/icons-vue";

import AssetManager from "@/components/AssetManager.vue";
import PromptManager from "@/components/PromptManager.vue";
import StoragePanel from "@/components/StoragePanel.vue";
import GithubLink from "@/components/GithubLink.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";

/**
 * 管理页：提示词 / 产出物 / 存储清理。
 * 这三件事都不该塞进阅读器——它们是「维护」，不是「读」。
 */
const router = useRouter();
const tab = ref("prompts");
</script>

<template>
  <div class="manage-view">
    <header class="page-head">
      <div>
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>管理</h1>
        <p class="sub">提示词、图片、音频、清理。改坏了都能恢复或重生成。</p>
      </div>
      <div class="tools">
        <GithubLink />
        <ThemeToggle />
        <button class="ghost" @click="router.push({ name: 'shelf' })">
          <el-icon><ArrowLeft /></el-icon>
          书架
        </button>
      </div>
    </header>

    <el-tabs v-model="tab" class="manage-tabs">
      <el-tab-pane label="提示词" name="prompts">
        <PromptManager />
      </el-tab-pane>
      <el-tab-pane label="产出物" name="assets">
        <AssetManager />
      </el-tab-pane>
      <el-tab-pane label="存储与清理" name="storage">
        <StoragePanel />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.manage-view {
  max-width: 1080px;
  margin: 0 auto;
  padding: var(--sp-6) var(--sp-5) var(--sp-8);
}

.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--sp-4);
  margin-bottom: var(--sp-4);
}

.kicker {
  color: var(--fg-3);
  font-size: var(--fs-micro);
  letter-spacing: 0.2em;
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

.manage-tabs {
  margin-top: var(--sp-4);
}

/* 手机：留白收一档，页眉与工具条各自换行（与 app.css 的断点保持一致） */
@media (max-width: 720px) {
  .manage-view {
    padding: var(--sp-4) var(--sp-4) var(--sp-6);
  }
  .manage-view .page-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
  }
  .manage-view .page-head .tools {
    flex-wrap: wrap;
    width: 100%;
    margin: 0;
  }
  h1 {
    font-size: 2rem;
  }
  /* 三个页签在 360px 屏上放得下，别让它横滑 */
  .manage-tabs .el-tabs__header {
    margin-bottom: var(--sp-2);
  }
}
</style>
