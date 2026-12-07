import { browserOutput } from '../browser/fixtures/run-evidence.mjs';
import { defineConfig } from '@playwright/test';
import path from 'node:path';
export default defineConfig({
  testDir: path.resolve('tests/frontend'), testMatch: 'exec03-*.spec.mjs',
  timeout: 90000, workers: 1, retries: 0,
  ...browserOutput(process.env.EXEC03_EVIDENCE),
  use: { browserName: 'chromium', viewport: { width: 390, height: 844 }, locale: 'ru-RU',
    trace: 'off', screenshot: 'only-on-failure' },
});
