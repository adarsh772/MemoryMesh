import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Served by FastAPI at /admin/ in production, so every emitted asset URL must
// be rooted at /admin/. The dev server proxies API calls to the local backend
// so the default `window.location.origin` base URL works without CORS.
export default defineConfig({
  base: "/admin/",
  plugins: [react()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5173,
    proxy: {
      "/v1": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/healthz": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/readyz": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
