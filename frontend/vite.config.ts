import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { msw } from "msw/vite";
import { defineConfig } from "vite";

// The paths FastAPI serves; a feature adds its own path here.
// Objects, because Vite replaces the browser's Host, which FastAPI uses for redirects and URLs, when the target is a plain string.
export function backendProxy(target: string) {
  return {
    "/api/": { target },
    "/healthz": { target },
    "/runtime-config.js": { target },
  };
}

const PORT = process.env.UVICORN_PORT || "8000";

export default defineConfig({
  plugins: [
    tanstackRouter({ target: "react", autoCodeSplitting: true }),
    react(),
    tailwindcss(),
    msw(),
  ],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  build: { license: true },
  server: {
    port: Number(process.env.FRONTEND_PORT || 5173),
    proxy: backendProxy(`http://127.0.0.1:${PORT}`),
  },
});
