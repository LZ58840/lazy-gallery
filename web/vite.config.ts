import { svelte } from '@sveltejs/vite-plugin-svelte'
import { defineConfig } from 'vitest/config'

// envDir and postcss are set so that Vite does not search parent folders for .env and PostCSS files.
export default defineConfig({
  root: import.meta.dirname,
  cacheDir: '../.local/vite',
  envDir: false,
  css: { postcss: { plugins: [] } },
  plugins: [svelte()],
  test: { include: ['src/**/*.test.ts'] },
})
