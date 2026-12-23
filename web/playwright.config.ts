import { defineConfig } from '@playwright/test'

// Ubuntu blocks the sandbox of Chromium here. The browser opens only our own pages.
export default defineConfig({
  testDir: 'e2e',
  outputDir: 'test-results',
  forbidOnly: true,
  workers: 1,
  reporter: 'list',
  use: {
    trace: 'retain-on-failure',
    launchOptions: { executablePath: process.env.LG_CHROMIUM, chromiumSandbox: false },
  },
})
