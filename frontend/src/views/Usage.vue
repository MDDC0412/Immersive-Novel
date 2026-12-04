<script setup lang="ts">
import { useRouter } from "vue-router";
import { ArrowLeft } from "@element-plus/icons-vue";

import BudgetPanel from "@/components/BudgetPanel.vue";
import UsagePanel from "@/components/UsagePanel.vue";
import GithubLink from "@/components/GithubLink.vue";
import ThemeToggle from "@/components/ThemeToggle.vue";

const router = useRouter();
</script>

<template>
  <div class="usage-view">
    <header class="page-head">
      <div>
        <span class="kicker">IMMERSIVE NOVEL</span>
        <h1>用量与预算</h1>
        <p class="sub">账单是真相，预估值是参考。超限只暂停、不删除，随时可以恢复。</p>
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

    <BudgetPanel />
    <div class="divider" />
    <UsagePanel />
  </div>
</template>

<style scoped>
.usage-view {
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

.divider {
  height: 1px;
  margin: var(--sp-6) 0;
  background: var(--hair);
}

/* 手机：留白收一档，页眉与工具条各自换行（与 app.css 的断点保持一致） */
@media (max-width: 720px) {
  .usage-view {
    padding: var(--sp-4) var(--sp-4) var(--sp-6);
  }
  .usage-view .page-head {
    flex-wrap: wrap;
    gap: var(--sp-3);
    margin-bottom: var(--sp-4);
  }
  .usage-view .page-head .tools {
    flex-wrap: wrap;
    width: 100%;
    margin: 0;
  }
  h1 {
    font-size: 2rem;
  }
  .divider {
    margin: var(--sp-5) 0;
  }
}
</style>
