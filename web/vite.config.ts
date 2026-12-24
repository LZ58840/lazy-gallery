import { svelte } from '@sveltejs/vite-plugin-svelte'
import { defineConfig } from 'vitest/config'

// envDir and postcss are set so that Vite does not search parent folders for .env and PostCSS files.
export default defineConfig({
  root: import.meta.dirname,
  cacheDir: '../.local/vite',
  envDir: false,
  css: { postcss: { plugins: [] } },
  plugins: [svelte()],
  // The server compares Host with Origin, so the proxy must not change Host.
  server: { proxy: { '/api': { target: `http://127.0.0.1:${process.env.LG_API_PORT}`, changeOrigin: false } } },
  test: { include: ['src/**/*.test.ts'] },
})
