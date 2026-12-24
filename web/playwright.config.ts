import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: 'e2e',
  outputDir: 'test-results',
  timeout: 60_000,
  forbidOnly: true,
  workers: 1,
  reporter: 'list',
  use: {
    browserName: process.env.LG_BROWSER as 'chromium' | 'firefox' | 'webkit',
    trace: 'retain-on-failure',
    // Ubuntu blocks the sandbox of Chromium here. The browser opens only our own pages.
    launchOptions: { executablePath: process.env.LG_BROWSER_PATH, chromiumSandbox: false },
  },
})
