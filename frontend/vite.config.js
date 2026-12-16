import { defineConfig } from "vite";

export default defineConfig(({ command }) => ({
  base: command === "serve" ? "/" : "/static/",
  server: {
    host: "127.0.0.1",
    proxy: { "/api": "http://127.0.0.1:18428" },
  },
  build: { outDir: "../runflag/static", emptyOutDir: true },
}));
