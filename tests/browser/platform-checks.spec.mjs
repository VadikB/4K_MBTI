import { test, expect } from '@playwright/test';
import { startAdminProgramPreview } from '../../scripts/adm-program-ui-preview.mjs';

const first = '1'.repeat(32);
const full = '2'.repeat(32);
const unknown = '3'.repeat(32);
const endpoint = '/users/admin/platform-checks';
const checksUrl = (fields = {}) => '/?' + new URLSearchParams({ screen: 'admin-platform-checks', ...fields });
const checksRequests = /\/users\/admin\/platform-checks(?:[/?]|$)/;
const version = { id: 2, code: 'specialist_pilot', version: '1.2', name: 'Пилот',
  compatibility: 'compatible', source_checksums: ['a'.repeat(64)] };
const firstRun = { run_id: first, profile: 'first', status: 'succeeded', mode: 'controlled',
  cleanup: 'verified', assessment_answers: 0, release: { ...version, source_sha256: 'a'.repeat(64) },
  source_verified: true, stages: [{ stage: 'first_case_started', cycle_id: 'first-cycle' }] };
const reportRun = { run_id: full, profile: 'assessment', status: 'succeeded', mode: 'controlled',
  cleanup: 'verified', stages: [{ stage: 'collection_closed', cycle_id: 'report-cycle' },
    { stage: 'results_ready', cycle_id: 'report-cycle', results_revision_id: 'results-revision' },
    { stage: 'report_opened', cycle_id: 'report-cycle', report_id: 'report-id', report_revision_no: 1 }] };
let preview;
test.beforeAll(async () => { preview = await startAdminProgramPreview({ port: 18965 }); });
test.afterAll(async () => { await preview?.close(); });

async function open(page, fields) {
  await page.goto(preview.base + '/demo/superadmin/confirmed/');
  await page.goto(preview.base + checksUrl(fields));
}

test('the catalogue is responsive and receipts return to the selected publication', async ({ page }) => {
  let unavailable = false;
  let items = [firstRun, reportRun];
  await page.route(checksRequests, async route => {
    const url = new URL(route.request().url());
    if (unavailable) return route.fulfill({ json: {}, status: 503 });
    if (url.pathname === endpoint + '/programs') return route.fulfill({ json: { items: [
      version, { ...version, id: 7, version: '2.0', compatibility: 'different_profile', source_checksums: [] },
    ] } });
    if (url.pathname === endpoint + '/runs/' + first) return route.fulfill({ json: firstRun });
    if (url.pathname === endpoint + '/runs/' + full) return route.fulfill({ json: reportRun });
    if (url.pathname === endpoint + '/runs/' + unknown) {
      return route.fulfill({ json: { run_id: unknown, profile: 'first', status: 'incomplete',
        reason: 'RECEIPT_INCOMPLETE', stages: [], assessment_answers: null } });
    }
    return route.fulfill({ json: { items: url.searchParams.has('release_id') ? [] : items,
      first_milestone: url.searchParams.get('release_id') === '2' ? firstRun : null,
      availability: { start_available: false } } });
  });
  await open(page);
  const checks = page.locator('#platform-checks');
  await expect(checks.getByRole('link', { name: 'Открыть контур' })).toHaveCount(2);
  await expect(checks.getByRole('heading', { name: 'Журнал проверок' })).toBeVisible();
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 800 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    const [upper, lower] = await checks.locator('.check-catalogue article').evaluateAll(rows => rows.map(row => {
      const { top, bottom } = row.getBoundingClientRect();
      const [copy, actions] = Array.from(row.children, element => element.getBoundingClientRect());
      return { top, bottom, copyBottom: copy.bottom, copyRight: copy.right, actionsLeft: actions.left, actionsTop: actions.top };
    }));
    expect(lower.top).toBeGreaterThanOrEqual(upper.bottom);
    for (const row of [upper, lower]) {
      if (width === 1440) {
        expect(row.actionsLeft).toBeGreaterThan(row.copyRight);
        expect(row.actionsTop).toBeLessThan(row.copyBottom);
      } else {
        expect(row.actionsTop).toBeGreaterThan(row.copyBottom);
      }
    }
  }
  const neutral = checks.locator('article').filter({ hasText: 'От начала оценки до отчёта' });
  await neutral.getByRole('link', { name: 'Открыть контур' }).click();
  await expect(checks.getByRole('heading', { name: 'От начала оценки до отчёта', exact: true })).toBeVisible();
  await expect(checks.getByText('Режим просмотра.', { exact: false })).toBeVisible();
  await checks.getByRole('link', { name: 'Проверить версию программы' }).click();
  await checks.getByLabel('Опубликованная версия').selectOption('2');
  await checks.getByRole('button', { name: 'Показать версию' }).click();
  await expect(checks.getByText('Пока нет прогона этой версии.', { exact: true })).toBeVisible();
  await checks.getByRole('link', { name: 'Квитанция первого допуска' }).click();
  await expect(checks.getByText('Оценочных ответов — 0.', { exact: false })).toBeVisible();
  await expect(checks.getByText('Личный отчёт открыт', { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(checks.getByText(first, { exact: true })).toBeVisible();
  const back = checks.getByRole('link', { name: 'К журналу проверок' });
  await back.click();
  await expect(page).toHaveURL(preview.base + checksUrl({ profile: 'assessment', mode: 'program', release: 2 }));
  await expect(checks.getByLabel('Опубликованная версия')).toHaveValue('2');
  await expect(checks.getByText('Пока нет прогона этой версии.', { exact: true })).toBeVisible();
  for (const fields of [{ run: first }, { run: first, return_release: 7 }, { run: first, return_release: 'https://other.invalid' }]) {
    await page.goto(preview.base + checksUrl(fields));
    await expect(checks.getByText(first, { exact: true })).toBeVisible();
    await expect(back).toHaveAttribute('href', checksUrl({ profile: 'first' }));
  }
  await page.goto(preview.base + checksUrl({ run: full }));
  await expect(checks.getByRole('list').getByText('Личный отчёт открыт', { exact: true })).toBeVisible();
  await page.goto(preview.base + checksUrl({ run: unknown }));
  await expect(checks.getByText('Квитанция неполная', { exact: true })).toBeVisible();
  await expect(checks.getByText('Пока неизвестен', { exact: true })).toBeVisible();
  for (const label of ['Cycle', 'AS', 'Session', 'Оценочные ответы на первом допуске']) {
    await expect(checks.getByText(label, { exact: true })).toHaveCount(0);
  }
  await expect(checks.getByText('Оценочных ответов — 0.', { exact: false })).toHaveCount(0);
  await page.goto(preview.base + checksUrl({ profile: 'assessment', release: 7 }));
  await expect(checks.getByText('Для этой версии нужен другой профиль.', { exact: true })).toBeVisible();
  items = [];
  await page.goto(preview.base + checksUrl());
  await expect(checks.getByText('Журнал пока пуст.', { exact: true })).toBeVisible();
  unavailable = true;
  await page.reload();
  await expect(checks.getByText('Источник квитанций недоступен.', { exact: false })).toBeVisible();
});

test('reload reads an accepted start after a lost response and stops that same run', async ({ page }) => {
  let command, stopped = false, startCount = 0;
  await page.route(checksRequests, async route => {
    const request = route.request();
    const suffix = new URL(request.url()).pathname.slice(endpoint.length);
    if (suffix === '/runs' && request.method() === 'POST') {
      command = request.postDataJSON();
      startCount++;
      return route.abort('failed');
    }
    if (suffix.startsWith('/operations/')) {
      expect(suffix).toBe('/operations/' + command.operation_id);
      return route.fulfill({ json: { run_id: full, profile: 'assessment' } });
    }
    if (suffix === '/runs/' + full + '/stop') stopped = true;
    if (suffix.startsWith('/runs/')) return route.fulfill({ json: {
      ...reportRun, status: stopped ? 'stopped' : 'running', stages: [], stop_available: !stopped,
      reason: stopped ? 'OPERATOR_STOP' : null, cleanup: stopped ? 'verified' : 'unknown',
    } });
    return route.fulfill({ json: { items: [], availability: { start_available: true } } });
  });
  await open(page, { profile: 'assessment' });
  await page.getByRole('button', { name: 'Запустить', exact: true }).click();
  await expect(page.getByText('Сервер пока не подтвердил операцию.', { exact: false })).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(preview.base + checksUrl({ run: full }));
  await page.getByRole('button', { name: 'Остановить', exact: true }).click();
  await expect(page.getByText('Остановлена оператором', { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText('Остановлена оператором', { exact: true })).toBeVisible();
  expect(startCount).toBe(1);
});
