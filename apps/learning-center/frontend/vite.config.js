import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

// 开发时把 /api 和 /media 转给后端（uvicorn lc.main:app --port 8001）
const backend = process.env.LC_API || "http://127.0.0.1:8001";

export default defineConfig({
  plugins: [vue()],
  server: { port: 5173, proxy: { "/api": backend, "/media": backend } },
  build: { target: "es2022" },
});
