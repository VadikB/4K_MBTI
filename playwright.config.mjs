import { defineConfig } from '@playwright/test';
import { browserOutput } from './tests/browser/fixtures/run-evidence.mjs';

export default defineConfig({
  testDir: 'tests/browser', testMatch: '*.spec.mjs', timeout: 150000, workers: 1, retries: 0,
  ...browserOutput(),
  use: { browserName: 'chromium', viewport: { width: 1440, height: 1000 }, locale: 'ru-RU',
    trace: 'off', screenshot: 'only-on-failure', acceptDownloads: true },
});
