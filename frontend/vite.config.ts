import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

// 不引入 @types/node（为一个别名加依赖不值）：
// URL.pathname 在 Windows 下是 "/F:/x%20y" 形式，需要解码并去掉前导斜杠
const srcDir = decodeURIComponent(new URL("./src", import.meta.url).pathname).replace(
  /^\/([A-Za-z]:)/,
  "$1",
);

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { "@": srcDir },
  },
  server: {
    port: 5173,
    // 前端不硬编码后端地址（AGENTS.md §10），开发期走代理
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
});
