import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// During development every backend path is proxied to a running LeanQA server.
// Override the target with LEANQA_API, e.g. LEANQA_API=http://127.0.0.1:7979 npm run dev
const api = process.env.LEANQA_API || "http://127.0.0.1:7878";

export default defineConfig({
  plugins: [react()],
  base: "/",
  build: {
    outDir: "../src/leanqa/web_dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 800,
  },
  server: {
    proxy: {
      "/api": { target: api, changeOrigin: true },
      "/ws": { target: api, ws: true, changeOrigin: true },
      "/artifacts": { target: api, changeOrigin: true },
      "/mcp": { target: api, changeOrigin: true },
      "/llms.txt": { target: api, changeOrigin: true },
    },
  },
});
