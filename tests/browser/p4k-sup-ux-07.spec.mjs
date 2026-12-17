import { test, expect } from '@playwright/test';
import { startAdminProgramPreview } from '../../scripts/adm-program-ui-preview.mjs';

test('Старая ссылка диагностики отчёта ведёт к проблемам Assessment без запуска Cycle', async ({ page }) => {
  const preview = await startAdminProgramPreview({ port: 18986 });
  try {
    const requests = [];
    await page.route(/\/users\/admin\/(?:support\/reports|assessment\/m8\/cycles)/, route => {
      requests.push(route.request().url());
      return route.abort();
    });
    await page.goto(preview.base + '/demo/superadmin/confirmed/');
    const reference = 'RPT-349922BA-831B-4B93-91FE-86F7160BBD4E';
    await page.goto(preview.base + '/?screen=admin-platform-problems&kind=report&issue=' + reference);
    await expect(page.getByRole('heading', { name: 'Диагностика Cycle закрыта' })).toBeVisible();
    await page.getByRole('link', { name: 'К проблемам Assessment' }).click();
    await expect(page.getByRole('heading', { name: 'Проблемы', exact: true })).toBeVisible();
    expect(requests).toEqual([]);
  } finally {
    await preview.close();
  }
});
