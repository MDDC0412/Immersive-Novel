<script setup lang="ts">
import { onMounted } from "vue";

import BudgetBanner from "@/components/BudgetBanner.vue";
import { useCapabilityStore } from "@/stores/capability";

const capability = useCapabilityStore();
onMounted(() => void capability.load());
</script>

<template>
  <div class="app-shell">
    <BudgetBanner />
    <router-view />
  </div>
</template>
