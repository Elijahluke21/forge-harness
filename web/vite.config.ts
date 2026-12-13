import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` proxies the API to a local `forge serve`; `npm run build`
// writes the app into the Python package so `forge serve` hosts it at /.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../harness/web", emptyOutDir: true },
  server: { proxy: { "/api": { target: "http://127.0.0.1:8787", changeOrigin: true } } },
});
