import { defineConfig } from "vite";

const proxy = {
  "/api": { target: "http://127.0.0.1:3000", rewrite: path => path.slice(4) }
};

export default defineConfig({
  server: { proxy },
  preview: { proxy },
  esbuild: { jsx: "automatic" },
});
