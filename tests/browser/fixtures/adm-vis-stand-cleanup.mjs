import { test as base } from '@playwright/test';

export const test = base.extend({
  deferStandCleanup: async ({}, use) => {
    let cleanup;
    try {
      await use(callback => { cleanup = callback; });
    } finally {
      if (cleanup) await cleanup();
    }
  },
});
