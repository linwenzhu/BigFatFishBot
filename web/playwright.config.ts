import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:18734', viewport: { width: 1340, height: 880 },
    launchOptions: { executablePath: process.env.BFF_TEST_CHROMIUM },
  },
  webServer: {
    command: '../.venv/bin/python e2e/start_candidate.py',
    url: 'http://127.0.0.1:18734/health',
    reuseExistingServer: false,
    timeout: 15_000,
  },
})
