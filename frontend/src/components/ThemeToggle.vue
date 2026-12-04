<script setup lang="ts">
import { Moon, Sunny } from "@element-plus/icons-vue";

import { useTheme } from "@/composables/useTheme";

/** 白天 / 黑夜切换按钮：书架、供应商页、角色卡页共用。 */
const { skin, toggle } = useTheme();
</script>

<template>
  <button
    class="ghost theme-toggle"
    :title="skin === 'read' ? '切到黑夜模式' : '切到白天模式'"
    @click="toggle"
  >
    <el-icon>
      <Sunny v-if="skin === 'play'" />
      <Moon v-else />
    </el-icon>
    <!-- .lbl：手机上隐藏文字只留图标（样式在 app.css 移动端一节） -->
    <span class="lbl">{{ skin === "read" ? "黑夜" : "白天" }}</span>
  </button>
</template>
