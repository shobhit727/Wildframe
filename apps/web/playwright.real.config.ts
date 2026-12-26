import { defineConfig, devices } from '@playwright/test';

/**
 * Journeys against an already running web app and backend (no web server is
 * started and nothing is mocked). Not part of CI, which has no backend stack.
 *
 * E2E_WEB_URL   web app origin (default https://localhost:3000)
 * E2E_ANY_ORIGIN=1  only for a web port the gateway's CORS list does not allow
 */
export default defineConfig({
  testDir: './e2e-real',
  workers: 1,
  timeout: 180000,
  expect: { timeout: 60000 },
  reporter: 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: process.env.E2E_WEB_URL || 'https://localhost:3000',
    ignoreHTTPSErrors: true,
    launchOptions: { args: process.env.E2E_ANY_ORIGIN ? ['--disable-web-security'] : [] },
  },
});
