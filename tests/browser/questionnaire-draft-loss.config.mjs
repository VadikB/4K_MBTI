import { browserOutput } from './fixtures/run-evidence.mjs';
import { defineConfig } from '@playwright/test';

// Explicit diagnostic command only. Never a green product/AC18 acceptance gate.
export default defineConfig({
  testDir: '.', testMatch: 'questionnaire-draft-loss.diagnostic.mjs',
  timeout: 150000, workers: 1, retries: 0,
  ...browserOutput(),
  use: { browserName: 'chromium', viewport: { width: 1440, height: 1000 },
    locale: 'ru-RU', trace: 'off', screenshot: 'off' },
});
