import { test, expect } from '@playwright/test';
import { startAdminProgramPreview } from '../../scripts/adm-program-ui-preview.mjs';
import { writeFile } from 'node:fs/promises';
import { observePlatformNavigation } from './fixtures/platform-navigation-evidence.mjs';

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

test('P4K-SUP-UX-NAV-02 AC2 the catalogue is responsive and receipts return to the selected publication', async ({ page }, info) => {
  const nav = await observePlatformNavigation(page);
  let unavailable = false;
  let firstReceipt = firstRun;
  let items = [firstRun, reportRun];
  await page.route(checksRequests, async route => {
    const url = new URL(route.request().url());
    if (unavailable) return route.fulfill({ json: {}, status: 503 });
    if (url.pathname === endpoint + '/programs') return route.fulfill({ json: { items: [
      version, { ...version, id: 7, version: '2.0', compatibility: 'different_profile', source_checksums: [] },
    ] } });
    if (url.pathname === endpoint + '/runs/' + first) return route.fulfill({ json: firstReceipt });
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
  let initial = await nav.record('Каталог проверок');
  await nav.clearTransitions();
  const measure = (label, fields = {}) => nav.assertInternal(label, initial, 'checks', preview.base + checksUrl(fields));
  const assertInitialAccess = async (label, previous) => {
    const current = await nav.record(label);
    expect(current.documentId).not.toBe(previous.documentId);
    expect(current.documents).toHaveLength(previous.documents.length + 1);
    expect(current.sessionReads).toHaveLength(previous.sessionReads.length + 1);
    expect(current.transitions).toContainEqual({ panel: 'session-restore-panel', visible: false });
    await nav.clearTransitions();
    return current;
  };
  const neutral = checks.locator('article').filter({ hasText: 'От начала оценки до отчёта' });
  const firstProfile = checks.locator('article').filter({ hasText: 'До первой ситуации' });
  const versionFields = { profile: 'assessment', mode: 'program', release: 2 };
  const receiptFields = { run: first, return_release: 2 };
  const back = checks.getByRole('link', { name: 'К журналу проверок' });
  const assertVersion = async () => {
    await expect(checks.getByLabel('Опубликованная версия')).toHaveValue('2');
    await expect(checks.getByText('Пока нет прогона этой версии.', { exact: true })).toBeVisible();
  };
  try {
    await firstProfile.getByRole('link', { name: 'Открыть контур' }).click();
    await expect(checks.getByRole('heading', { name: 'Что проверяется' })).toBeVisible();
    await measure('Первый контур', { profile: 'first' });
    await checks.getByRole('link', { name: 'К списку проверок' }).click();
    await expect(neutral).toBeVisible();
    await measure('Возврат к каталогу');
    await neutral.getByRole('link', { name: 'Открыть контур' }).click();
    await expect(checks.getByRole('heading', { name: 'От начала оценки до отчёта', exact: true })).toBeVisible();
    await expect(checks.getByText('Режим просмотра.', { exact: false })).toBeVisible();
    await measure('Контур до отчёта', { profile: 'assessment' });
    await checks.getByRole('link', { name: 'Проверить версию программы' }).click();
    await expect(checks.getByLabel('Опубликованная версия')).toBeVisible();
    await measure('Режим программы', { profile: 'assessment', mode: 'program' });
    await checks.getByLabel('Опубликованная версия').selectOption('2');
    await checks.getByRole('button', { name: 'Показать версию' }).click();
    await assertVersion();
    await measure('Публикация ID 2', versionFields);
    await checks.getByRole('link', { name: 'Квитанция первого допуска' }).click();
    await expect(checks.getByText('Оценочных ответов — 0.', { exact: false })).toBeVisible();
    await expect(checks.getByText('Удаление учебной БД и состояния подтверждено')).toBeVisible();
    await expect(checks.getByText('Личный отчёт открыт', { exact: true })).toHaveCount(0);
    await measure('Квитанция публикации', receiptFields);
    await back.click();
    await assertVersion();
    await measure('Из квитанции к публикации', versionFields);
    await page.goto(preview.base + checksUrl(receiptFields));
    await expect(checks.getByText(first, { exact: true })).toBeVisible();
    initial = await assertInitialAccess('Прямой адрес квитанции', initial);
    await back.click();
    await assertVersion();
    await measure('К публикации после прямого открытия', versionFields);
    await page.goBack();
    await expect(checks.getByText(first, { exact: true })).toBeVisible();
    await measure('Назад к квитанции перед обновлением', receiptFields);
    await page.reload();
    await expect(checks.getByText(first, { exact: true })).toBeVisible();
    initial = await assertInitialAccess('Явное обновление квитанции', initial);
    await back.click();
    await assertVersion();
    await measure('К публикации после обновления', versionFields);
  } finally {
    await writeFile(info.outputPath('nav02-version.json'), JSON.stringify(nav.measurements, null, 2));
  }
  for (const fields of [{ run: first }, { run: first, return_release: 7 }, { run: first, return_release: 'https://other.invalid' }]) {
    await page.goto(preview.base + checksUrl(fields));
    await expect(checks.getByText(first, { exact: true })).toBeVisible();
    await expect(back).toHaveAttribute('href', checksUrl({ profile: 'first' }));
  }
  firstReceipt = { ...firstRun, cleanup: 'unknown' };
  await page.goto(preview.base + checksUrl({ run: first }));
  await expect(checks.getByText('Оценочных ответов — 0.', { exact: false })).toBeVisible();
  await expect(checks.getByText('Оценка начата, первая ситуация предъявлена').first()).toBeVisible();
  await expect(checks.getByText('Сведения об очистке пока недоступны')).toBeVisible();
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

for (const response of ['confirmed', 'lost', 'delayed']) {
  test('P4K-SUP-UX-NAV-02 AC3 opens the accepted run after a ' + response + ' start response', async ({ page }, info) => {
    const nav = await observePlatformNavigation(page);
    await page.clock.install();
    const commands = [], readbacks = [];
    let runReads = 0, stopped = false, releaseStart;
    const held = new Promise((resolve) => { releaseStart = resolve; });
    const selection = preview.base + checksUrl({ profile: 'assessment' });
    const receiptUrl = preview.base + checksUrl({ run: full });
    const problemsUrl = preview.base + '/?screen=admin-platform-problems';
    await page.route('**/users/admin/support/preparation', (route) =>
      route.fulfill({ json: { items: [], next_before: null } }));
    await page.route(checksRequests, async (route) => {
      const request = route.request();
      const suffix = new URL(request.url()).pathname.slice(endpoint.length);
      const accepted = { run_id: full, profile: 'assessment' };
      if (suffix === '/runs' && request.method() === 'POST') {
        commands.push({ path: suffix, body: request.postDataJSON() });
        if (response === 'lost') return route.abort('failed');
        if (response === 'delayed') await held;
        return route.fulfill({ json: accepted });
      }
      if (suffix.startsWith('/operations/')) {
        readbacks.push(suffix);
        expect(suffix).toBe('/operations/' + commands[0].body.operation_id);
        return route.fulfill({ json: accepted });
      }
      if (suffix === '/runs/' + full + '/stop') {
        commands.push({ path: suffix, body: request.postDataJSON() });
        stopped = true;
        return route.fulfill({ json: { ...accepted, status: 'stopping' } });
      }
      if (suffix === '/runs/' + full) {
        runReads++;
        return route.fulfill({ json: {
          ...reportRun, status: stopped ? 'stopped' : 'running', stages: [], stop_available: !stopped,
          reason: stopped ? 'OPERATOR_STOP' : null, cleanup: stopped ? 'verified' : 'unknown',
        } });
      }
      return route.fulfill({ json: { items: [], availability: { start_available: true } } });
    });
    try {
      await open(page, { profile: 'assessment' });
      const start = page.getByRole('button', { name: 'Запустить', exact: true });
      await expect(start).toBeVisible();
      const initial = await nav.record('Профиль до запуска');
      await nav.clearTransitions();
      const measure = (label, url, section = 'checks') => nav.assertInternal(label, initial, section, url);
      const menu = page.locator('.platform-navigation');
      const checkReceipt = () => expect(page.locator('#platform-checks').getByText(full, { exact: true })).toBeVisible();
      await start.click();
      await expect.poll(() => commands.length).toBe(1);
      expect(commands[0].body).toMatchObject({ profile: 'assessment', operation_id: expect.any(String) });
      if (response === 'delayed') {
        await menu.getByRole('link', { name: 'Проблемы', exact: true }).click();
        await expect(page.getByText(/Неразрешённых сбоев/)).toBeVisible();
        const previous = await measure('Уход до ответа запуска', problemsUrl, 'problems');
        const lateResponse = page.waitForResponse((response) =>
          new URL(response.url()).pathname === endpoint + '/runs' && response.request().method() === 'POST');
        releaseStart();
        await (await lateResponse).finished();
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        await measure('Поздний ответ оставил Проблемы', problemsUrl, 'problems');
        expect(runReads).toBe(0);
        await page.goBack();
        await checkReceipt();
        expect((await measure('Возврат к принятому запуску', receiptUrl)).length).toBe(previous.length);
        const readsBeforeLeaving = runReads;
        await page.goForward();
        await expect(page.getByText(/Неразрешённых сбоев/)).toBeVisible();
        await page.clock.fastForward(2500);
        expect(runReads).toBe(readsBeforeLeaving);
        await measure('Вперёд к проблемам, опрос завершён', problemsUrl, 'problems');
        await page.goBack();
      } else {
        await checkReceipt();
        expect((await measure('Квитанция принятого запуска', receiptUrl)).length).toBe(initial.length + 1);
        await page.goBack();
        await expect(start).toBeVisible();
        await measure('Назад к исходному профилю', selection);
        await page.goForward();
      }
      await checkReceipt();
      await measure('История восстановила тот же run_id', receiptUrl);
      expect(commands).toHaveLength(1);
      expect(readbacks).toHaveLength(response === 'confirmed' ? 0 : 1);
      await page.getByRole('button', { name: 'Остановить', exact: true }).click();
      await expect(page.getByText('Остановлена оператором', { exact: true })).toBeVisible();
      await measure('Остановлен тот же run_id', receiptUrl);
      expect(commands.map(({ path }) => path)).toEqual(['/runs', '/runs/' + full + '/stop']);
      await page.reload();
      await expect(page.getByText('Остановлена оператором', { exact: true })).toBeVisible();
      expect(commands).toHaveLength(2);
    } finally {
      releaseStart();
      await writeFile(info.outputPath('nav02-command.json'), JSON.stringify({
        response, commands, readbacks, runReads, measurements: nav.measurements,
      }, null, 2));
    }
  });
}
