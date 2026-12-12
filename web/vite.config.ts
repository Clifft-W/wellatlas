import { defineConfig } from "vite";

// In development, /data is served from web/public/data (sample) or the ETL
// output if you symlink it: ln -s ../../data/out web/public/data
export default defineConfig({
  build: { target: "es2022", chunkSizeWarningLimit: 1500 },
  server: { proxy: process.env.API_PROXY ? { "/api": process.env.API_PROXY } : undefined },
});
