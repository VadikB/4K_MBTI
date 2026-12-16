import { readFile } from 'node:fs/promises';
import { test, expect } from '@playwright/test';
import { startAdminProgramPreview } from '../../scripts/adm-program-ui-preview.mjs';

const reference = 'P4K-AB0123456789CD0123456789';
const endpoint = '/users/admin/support/preparation';
const release = (await readFile(new URL('../../web/js/config.js', import.meta.url), 'utf8'))
  .match(/APP_RELEASE = "([^"]+)";/)?.[1];
if (!release) throw new Error('web/js/config.js must define APP_RELEASE');
const failure = {
  reference, organization_id: 3, assignment_id: 41, previous_position: 1, state: 'admission_denied', operation_status: 'failed',
  source: 'product_cycle_preparation_operations', stage_source: 'preparation_observations', stage: 'checking',
  stage_label: 'Проверяем материалы ситуации', started_at: '2026-11-21T07:14:00+00:00',
  stage_at: '2026-11-21T07:15:00+00:00', last_confirmed_at: '2026-11-21T07:21:00+00:00',
  read_at: '2026-11-21T07:22:00+00:00', failure_class: 'ASSESSMENT_AS_NOT_ADMITTED', result_confirmed_at: null,
};

let preview;
test.beforeAll(async () => {
  preview = await startAdminProgramPreview({ port: 18978 });
});
test.afterAll(async () => { await preview?.close(); });

const nativeProblem = (organizationId, index) => ({
  reference: 'P4K-' + (organizationId * 100 + index).toString(16).padStart(24, '0').toUpperCase(),
  organization_id: organizationId, kind: 'assessment_case', state: 'alarm', status: 'alarm',
  case_id: 'CASE.SYNTH.' + index, summary: 'Синтетическая находка ' + index,
  active: true, outcome_label: 'Зафиксирована', last_confirmed_at: '2026-12-11T12:00:00Z',
});

test('Organization problems, isolated empty view and recovery after failed reads', async ({ page }) => {
  const organizations = '/users/admin/organizations';
  const orgItems = [3, 4, 5].map(id => ({
    id, code: 'synthetic-' + id, name: 'Организация ' + id, is_active: true,
    members_count: 0, reports_count: 0, domains: [], admins: [], members: [],
  }));
  const issues = [...Array.from({ length: 17 }, (_, index) => nativeProblem(3, index + 1)), nativeProblem(4, 99)];
  const requests = [];
  let failProblems = false;
  let failOrganizations = false;
  await page.route('**/users/admin/**', async route => {
    const url = new URL(route.request().url());
    const org = url.searchParams.get('organization_id');
    if (url.pathname === organizations) {
      requests.push('organizations');
      if (failOrganizations) return route.abort('failed');
      return route.fulfill({ json: { is_superadmin: true, items: orgItems } });
    }
    if (url.pathname === endpoint + '/' + issues[0].reference) {
      return route.fulfill({ json: { ...issues[0], assignment_id: 23, assessment_id: 'synthetic-assessment',
        situation_id: 'synthetic-situation', diagnosis: { reason: issues[0].summary,
          consequence: 'Материал сохранён' }, history: [], handoff_text: 'Синтетическая запись' } });
    }
    if (url.pathname !== endpoint) return route.fallback();
    requests.push('problems:' + (org || 'all'));
    if (org && failProblems) return route.abort('failed');
    return route.fulfill({ json: {
      items: org ? issues.filter(item => item.organization_id === Number(org)) : issues, next_before: null,
    } });
  });
  const problemArea = page.locator('#platform-problems');
  const nav = page.locator('.platform-navigation');
  const openRegistry = () => nav.getByRole('link', { name: 'Организации', exact: true }).click();
  const problemLink = id => page.getByRole('link', { name: new RegExp('^Проблемы · Организация ' + id + '\\.') });
  await page.goto(preview.base + '/demo/superadmin/confirmed/');
  await expect(problemLink(3)).toHaveText('17 проблем');
  await expect(problemLink(5)).toHaveText('Нет проблем');
  expect(requests.slice(0, 2)).toEqual(['organizations', 'problems:all']);

  await page.getByRole('link', { name: 'Организация 3', exact: true }).click();
  await page.getByRole('link', { name: 'Открыть список' }).click();
  await expect(problemArea.locator('tbody tr')).toHaveCount(17);
  expect(requests.at(-1)).toBe('problems:3');
  await problemArea.getByRole('link', { name: 'SYNTH.1 · проблема AS', exact: true }).click();
  await expect(problemArea.getByRole('heading', { name: 'Диагностика Assessment' })).toBeVisible();
  await expect(problemArea).toContainText('synthetic-assessment');
  await expect(problemArea.getByRole('link', { name: 'Подготовка', exact: true })).toHaveCount(0);
  await expect(problemArea.locator('dt').filter({ hasText: /^Cycle$/ })).toHaveCount(0);
  await openRegistry();
  await problemLink(4).click();
  await expect(problemArea.locator('tbody tr')).toHaveCount(1);
  await expect(problemArea).toContainText('Синтетическая находка 99');
  await expect(problemArea).not.toContainText('Синтетическая находка 17');
  await openRegistry();
  await problemLink(5).click();
  await expect(problemArea.locator('.support-empty')).toContainText('сбоев');

  await openRegistry();
  failProblems = true;
  await problemLink(3).click();
  const retryProblems = problemArea.getByRole('button', { name: 'Повторить чтение' });
  await expect(retryProblems).toBeVisible();
  await openRegistry();
  await expect(problemLink(3)).toHaveText('17 проблем');
  await expect(page.locator('[data-organizations-stale]')).toBeHidden();

  await problemLink(3).click();
  await expect(retryProblems).toBeVisible();
  failProblems = false;
  await retryProblems.click();
  await expect(problemArea.locator('tbody tr')).toHaveCount(17);
  failOrganizations = true;
  const sessionCookie = (await page.context().cookies()).find(cookie => cookie.name === 'adm_preview');
  await openRegistry();
  const stale = page.locator('[data-organizations-stale]');
  await expect(stale).toContainText('Показано последнее подтверждённое состояние.');
  await expect(stale).not.toContainText('Failed to fetch');
  failOrganizations = false;
  await stale.getByRole('button', { name: 'Обновить безопасно' }).click();
  await expect(stale).toBeHidden();
  await expect(problemLink(3)).toHaveText('17 проблем');
  expect((await page.context().cookies()).find(cookie => cookie.name === 'adm_preview')).toEqual(sessionCookie);
});

test('Leaving Problems aborts its read without interrupting the organization registry', async ({ page }) => {
  const pendingResponse = Promise.withResolvers();
  await page.addInitScript(path => {
    const fetch = window.fetch;
    window.abortedOrganizationProblemReads = [];
    window.fetch = (input, options) => {
      const url = new URL(input, location.href);
      if (url.pathname === path && url.searchParams.has('organization_id')) {
        options?.signal?.addEventListener('abort', () => {
          window.abortedOrganizationProblemReads.push(url.searchParams.get('organization_id'));
        }, { once: true });
      }
      return fetch(input, options);
    };
  }, endpoint);
  const item = nativeProblem(3, 1);
  await page.route('**' + endpoint + '**', async route => {
    if (new URL(route.request().url()).searchParams.has('organization_id')) {
      await pendingResponse.promise;
    }
    await route.fulfill({ json: { items: [item], next_before: null } }).catch(() => {});
  });
  const nav = page.locator('.platform-navigation');
  const problemArea = page.locator('#platform-problems');
  try {
    await page.goto(preview.base + '/demo/superadmin/confirmed/');
    const problemLink = page.getByRole('link', { name: /^Проблемы · Синтетическая ИТ-организация/u });
    await expect(problemLink).toHaveText('1 проблема');
    const started = page.waitForRequest(request => new URL(request.url()).searchParams.get('organization_id') === '3');
    await problemLink.click();
    await started;
    await expect(problemArea.getByRole('status')).toHaveText('Загружаем проблемы…');
    await nav.getByRole('link', { name: 'Организации', exact: true }).click();
    await expect(problemLink).toHaveText('1 проблема');
    await expect.poll(() => page.evaluate(() => window.abortedOrganizationProblemReads)).toEqual(['3']);
    await expect(page.locator('[data-organizations-stale]')).toBeHidden();
    await expect(problemArea).toBeHidden();
  } finally {
    pendingResponse.resolve();
  }
});

for (const width of [1440, 390, 320]) {
  test('UX-05 case queue, stale read and handoff at ' + width + 'px', async ({ page, context }, info) => {
    await page.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    const packet = [
      'Подготовка следующей ситуации',
      'Контур: local · ' + preview.base,
      'Версия продукта при чтении: ' + release,
      'Организация: #3 · ' + preview.base + '/?screen=admin-organizations&org=3',
      'Поколение назначения: #41',
      'Номер подготовки: ' + reference,
      'Последний этап: Проверяем материалы ситуации',
      'Время подтверждённого факта: 2026-11-21T07:21:00+00:00',
      'Класс отказа: ASSESSMENT_AS_NOT_ADMITTED',
    ].join('\n');
    const reads = [], errors = [];
    page.on('pageerror', error => errors.push(error.message));
    let outcome = 'failure';
    await page.route('**' + endpoint + '**', route => {
      const request = route.request();
      const url = new URL(request.url());
      reads.push({ method: request.method(), pathname: url.pathname, organization: url.searchParams.get('organization_id') });
      if (url.pathname === endpoint) return route.fulfill({ json: { items: [failure], next_before: null } });
      expect(url.pathname).toBe(endpoint + '/' + reference);
      if (outcome === 'lost') return route.abort('failed');
      const detail = outcome === 'confirmed' ? { ...failure, state: 'result_confirmed',
        result_confirmed_at: '2026-11-21T07:26:00+00:00', last_confirmed_at: '2026-11-21T07:26:00+00:00',
        result_source: 'm7_route_assignments' } : failure;
      return route.fulfill({ json: { ...detail, handoff_text: packet } });
    });
    const root = page.locator('#platform-problems');
    const screenshot = async (name) => {
      await page.evaluate(() => document.fonts.ready);
      const geometry = await root.evaluate(node => ({
        width: document.documentElement.scrollWidth,
        headingFont: getComputedStyle(node.querySelector('h1')).fontFamily,
        headingColor: getComputedStyle(node.querySelector('h1')).color,
      }));
      expect(geometry.width).toBeLessThanOrEqual(width);
      expect(geometry.headingFont).toContain('Onest');
      expect(geometry.headingColor).toBe('rgb(34, 44, 48)');
      await page.screenshot({ path: info.outputPath('product-' + name + '-' + width + '.png'), fullPage: true, scale: 'css' });
    };
    await page.goto(preview.base + '/demo/superadmin/confirmed/');
    await page.getByRole('link', { name: 'Проблемы', exact: true }).click();
    const row = root.getByRole('link', { name: 'Следующая ситуация не допущена' });
    await expect(row).toBeVisible();
    await expect(page.locator('.platform-navigation [aria-current="page"]')).toHaveText('Проблемы');
    await screenshot('problems');
    await row.focus();
    await page.keyboard.press('Enter');
    await expect(root.getByRole('heading', { name: 'Следующая ситуация не допущена' })).toBeVisible();
    await expect(root.locator('.support-grid h2')).toHaveText([
      'Наблюдаемое поведение', 'Сведения для поиска', 'Что видят в продукте', 'Ход операции',
    ]);
    await expect(root).toContainText(reference);
    await expect(root).toContainText('#41');
    await screenshot('problem');
    const check = root.getByRole('button', { name: 'Проверить состояние' });
    outcome = 'lost';
    await check.focus();
    await page.keyboard.press('Enter');
    await expect(root.getByRole('status')).toContainText('Показан последний подтверждённый факт');
    await expect(root).toContainText('Исход не подтверждён');
    await expect(root).toContainText('10:21');
    await expect(check).toBeFocused();
    await expect(check).toBeEnabled();
    await screenshot('unknown');
    outcome = 'failure';
    await check.click();
    await expect(root.getByRole('status')).toHaveText('Состояние исходной операции обновлено.');
    await root.getByRole('link', { name: 'Подготовить передачу' }).click();
    await expect(root.getByRole('heading', { name: 'Передача разработчику' })).toBeFocused();
    const copy = root.getByRole('button', { name: 'Скопировать сведения' });
    await copy.focus();
    await page.keyboard.press('Enter');
    await expect(root.getByRole('status').filter({ hasText: 'Сведения скопированы.' })).toBeVisible();
    expect((await page.evaluate(() => navigator.clipboard.readText())).replaceAll('\r\n', '\n')).toBe(packet);
    await expect(root.getByRole('button', { name: 'Отметить передачу' })).toHaveCount(0);
    await screenshot('handoff');
    await root.getByRole('link', { name: 'К карточке проблемы' }).click();
    outcome = 'confirmed';
    await check.click();
    await expect(root.getByRole('heading', { name: 'Следующая ситуация допущена' })).toBeVisible();
    await expect(root).toContainText('#41');
    await expect(root.locator('.support-grid section').first()).toContainText('10:26');
    await screenshot('confirmed');
    await root.getByRole('link', { name: 'К организации' }).click();
    await expect(page).toHaveURL(/org=3/);
    const organization = page.locator('[data-organization-id="3"]');
    await expect(organization.getByRole('link', { name: 'Обзор', exact: true })).toHaveAttribute('aria-current', 'page');
    await expect(organization.getByRole('heading', { name: 'Проблемы организации' })).toBeVisible();
    await expect(page.locator('#admin-organizations-subtitle')).toHaveText('Код организации · synthetic-adm-program');
    await page.goto(preview.base + '/?screen=admin-platform-problems');
    await expect(root.getByRole('heading', { name: 'Проблемы' })).toBeVisible();
    await root.getByLabel('Организация').fill('3');
    await root.getByRole('button', { name: 'Найти' }).click();
    await expect.poll(() => reads.at(-1)?.organization).toBe('3');
    await root.getByRole('searchbox').fill(reference.toLowerCase());
    await root.getByRole('button', { name: 'Найти' }).click();
    await expect(root.getByRole('heading', { name: 'Следующая ситуация допущена' })).toBeVisible();
    expect(reads.map(item => item.method)).toEqual(reads.map(() => 'GET'));
    expect(errors).toEqual([]);
  });
}

test('Specialist alarms remain visible after a successful start and count in the organization', async ({ page }, info) => {
  const routeRef = 'P4K-111111111111111111111111';
  const deficitRef = 'P4K-222222222222222222222222';
  const scope = {
    organization_id: 3, assignment_id: 41, cycle_id: 'a25eb9f2-6af3-41cb-be81-06feb57f0287',
    questionnaire_revision_id: '71', preparation_reference: reference, status: 'alarm', state: 'alarm',
    operation_status: 'completed', last_confirmed_at: '2026-11-21T07:21:00+00:00', handoff_text: 'Синтетическая запись',
  };
  const routeAlarm = {
    ...scope, kind: 'route', reference: routeRef, outcome: 'started', outcome_label: 'Оценка началась',
    coverage: { available_target_count: 30, available_required_target_count: 30, required_target_count: 39,
      minimum_target_count: 39, minimum_target_count_met: false, missing_required_target_ids: ['K4.I17'],
      excluded_cases: [{ case_id: 'CASE.SPEC.09', reason_code: 'case_profile_data_insufficient',
        criteria: [{ label: 'Не указан рабочий образец', status: 'unspecified' }] }],
      battery_cases: [{ case_id: 'CASE.SPEC.01', target_ids: ['K4.I03'] }, { case_id: 'CASE.SPEC.09', target_ids: ['K4.I17'] }],
      selected_cases: [{ case_id: 'CASE.SPEC.01', target_ids: ['K4.I03'] }], case_discrepancies: [] },
  };
  const deficitAlarm = {
    ...scope, kind: 'deficit', reference: deficitRef, case_id: 'CASE.SPEC.02', case_version: 'v0.10-pilot.1',
    outcome: 'completed', outcome_label: 'Подготовка завершена', summary: 'Горизонт расчёта стоимости не задан',
    position: 1, situation_id: 'eef6879d-b384-4c48-9f35-6c8c0bd566b7', route_alarm_reference: routeRef,
    gaps: [{ label: 'Горизонт расчёта стоимости', material_id: 'M01', applied: true,
      supplement: 'Сравнить затраты за 12 месяцев', source: { kind: 'situation_condition' } }],
  };
  const reads = [];
  await page.route('**' + endpoint + '**', async intercepted => {
    const url = new URL(intercepted.request().url());
    if (url.pathname === endpoint) {
      reads.push(url.searchParams.get('organization_id'));
      await intercepted.fulfill({ json: { items: [routeAlarm, deficitAlarm], next_before: null } });
    } else {
      const item = url.pathname.endsWith(routeRef) ? routeAlarm : deficitAlarm;
      await intercepted.fulfill({ json: item });
    }
  });
  await page.goto(preview.base + '/demo/superadmin/confirmed/');
  await expect(page.getByRole('link', { name: /^Проблемы · Синтетическая ИТ-организация/u })).toHaveText('2 проблемы');
  await page.getByRole('link', { name: 'Синтетическая ИТ-организация', exact: true }).click();
  const card = page.locator('[data-organization-id="3"]');
  await expect(card.locator('[data-org-problem-count]')).toHaveText('2 проблемы');
  await card.getByRole('link', { name: 'Открыть список' }).click();
  const root = page.locator('#platform-problems');
  const deficitLink = root.getByRole('link', { name: 'SPEC.02 · дефицит данных' });
  await expect(deficitLink).toBeVisible();
  expect(reads).toContain('3');
  await expect(root).toContainText('Доступны 30 из 39 обязательных индикаторов · Не вошли SPEC.09');
  await expect(root).toContainText('Оценка началась');
  await deficitLink.click();
  await expect(root.getByRole('heading', { name: 'Горизонт расчёта стоимости' })).toBeVisible();
  for (const text of ['Подготовка завершена', 'alarm', 'Сравнить затраты за 12 месяцев', 'M01', 'Условие ситуации']) {
    await expect(root.getByText(text, { exact: true })).toBeVisible();
  }
  await page.screenshot({ path: info.outputPath('specialist-deficit-alarm.png'), fullPage: true });
  await root.getByRole('link', { name: 'Расхождение маршрута' }).click();
  await expect(root.getByRole('heading', { name: 'Расхождение маршрута оценки' })).toBeVisible();
  await expect(root).toContainText('K4.I17');
  await expect(root).toContainText('Недостаточно подтверждённых сведений');
  await expect(root).toContainText('Не указан рабочий образец');
  await expect(root.getByRole('heading', { name: 'Принятый маршрут' })).toBeVisible();
  await page.screenshot({ path: info.outputPath('specialist-route-alarm.png'), fullPage: true });
});

test('UX-05 organization administrator sees the same case number but cannot open the platform queue', async ({ page }, info) => {
  let called = false;
  await page.route('**' + endpoint + '**', route => { called = true; return route.abort('blockedbyclient'); });
  await page.route('**/users/admin/organizations', async route => {
    const response = await route.fetch();
    const body = await response.json();
    Object.assign(body.items[0].members[0], {
      has_password: true, assessment_assignments: ['synthetic-pilot-11'],
      assessment_stages: { 'synthetic-pilot-11': { assignment_id: 41, code: 'paused',
        preparation: { ...failure, kind: 'next', status: 'failed', freshness: 'confirmed' } } },
    });
    await route.fulfill({ response, json: body });
  });
  await page.goto(preview.base + '/demo/admin/confirmed/');
  const organization = page.locator('[data-organization-id="3"]');
  await organization.locator('.admin-organization-step[data-view="people"]').click();
  await organization.locator('[data-action="open-member-card"]').click();
  const dialog = page.locator('.org-admin-member-card');
  await expect(dialog.getByRole('button', { name: 'Проверить состояние', exact: true })).toBeVisible();
  await expect(dialog.locator('[data-card-case]')).toContainText(reference);
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
    await page.evaluate(() => document.fonts.ready);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: info.outputPath('product-administrator-' + width + '.png'), fullPage: true, scale: 'css' });
  }
  await page.goto(preview.base + '/?screen=admin-platform-problems&issue=' + reference);
  await expect(page.locator('#platform-problems')).toBeHidden();
  await expect(page.getByRole('link', { name: 'Проблемы', exact: true })).toBeHidden();
  expect(called).toBe(false);
});

test('S01 показывает позиции, причину и историю Assessment в карточке и передаче', async ({ page, context }) => {
  const dialogue = 'Модель выбрала персонажа, которому сообщение не направлено';
  const admission = 'Рецензент сослался на отсутствующий раздел паспорта';
  const unknown = 'Причину установить не удалось';
  const scenarios = [
    { summary: dialogue, case_id: 'CASE.SPEC.01', position: 0, position_number: 1, route_length: 9, stage_label: 'Диалог' },
    { summary: admission, case_id: 'CASE.SPEC.02', position: 1, position_number: 2, route_length: 9, stage_label: 'Допуск' },
    { summary: 'Последняя ситуация специалиста', case_id: 'CASE.SPEC.09', position: 8, position_number: 9, route_length: 9 },
    { summary: 'Первая ситуация студента', case_id: 'CASE.STUD.01', position: 0, position_number: 1, route_length: 5 },
    { summary: 'Последняя ситуация студента', case_id: 'CASE.STUD.05', position: 4, position_number: 5, route_length: 5 },
    { summary: unknown, case_id: 'CASE.SPEC.03', position: null, route_length: 9 },
  ];
  const items = scenarios.map((scenario, index) => ({ ...nativeProblem(3, index + 1), ...scenario }));
  const occurredAt = '2026-12-11T12:00:00Z';
  const firstDiagnosis = {
    reason: dialogue, error_code: 'AS_UNADDRESSED_RESPONSE',
    consequence: 'Новый ход ждёт обработки', saved: 'Текст сохранён',
    work_id: 'ea68450f-7c47-4a80-a32c-c4979bedc50a',
    package: { id: 'CASE.SPEC.01', version: '2.3' },
    attempts: { number: 3, limit: 3 }, occurred_at: occurredAt, http_status: 422, work_scope: 'current',
  };
  const packet = ['Проблема Assessment', 'Ситуация: 1 из 9', 'Диалог', dialogue,
    firstDiagnosis.error_code, firstDiagnosis.saved].join('\n');
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**' + endpoint + '**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === endpoint) return route.fulfill({ json: { items, next_before: null } });
    const item = items.find(candidate => url.pathname === endpoint + '/' + candidate.reference);
    expect(item).toBeDefined();
    const detail = {
      ...item, assignment_id: 41, assessment_id: 'synthetic-assessment', outcome: 'failed',
      diagnosis: { reason: item.summary }, history: [], handoff_text: item.summary,
    };
    if (item === items[0]) {
      Object.assign(detail, {
        diagnosis: firstDiagnosis, current_position_number: 2, handoff_text: packet,
        history: [
          { outcome: 'failed', occurred_at: occurredAt, position_number: 1, diagnosis: firstDiagnosis },
          { outcome: 'failed', occurred_at: '2026-12-11T12:07:00Z', position_number: 1,
            diagnosis: { reason: 'Повтор завершился другой ошибкой', error_code: 'AS_REVIEW_PROVIDER_FAILED' } },
        ],
      });
    }
    if (item === items[1]) {
      detail.diagnosis = { reason: admission, error_code: 'AS_SOURCE_POINTER_UNRESOLVED',
        consequence: 'Решение о допуске не принято', work_scope: 'background' };
    }
    return route.fulfill({ json: detail });
  });
  const root = page.locator('#platform-problems');
  const row = (summary) => root.getByRole('row').filter({ hasText: summary });
  const value = (label) => root.locator('.support-definitions > div')
    .filter({ has: page.getByText(label, { exact: true }) }).locator('dd');
  const backToQueue = () => root.getByRole('link', { name: 'К проблемам' }).click();
  await page.goto(preview.base + '/demo/superadmin/confirmed/');
  await page.getByRole('link', { name: 'Проблемы', exact: true }).click();

  for (const [summary, position] of [
    [dialogue, '1 из 9'], [admission, '2 из 9'], ['Последняя ситуация специалиста', '9 из 9'],
    ['Первая ситуация студента', '1 из 5'], ['Последняя ситуация студента', '5 из 5'],
  ]) {
    await expect(row(summary)).toContainText('Ситуация ' + position);
    await row(summary).getByRole('link').click();
    await expect(value('Позиция на момент сбоя')).toHaveText(position);
    if (summary === admission) {
      await expect(value('Внутренний код')).toHaveText('AS_SOURCE_POINTER_UNRESOLVED');
      await expect(value('Последствие')).toHaveText('Решение о допуске не принято');
      await expect(value('На момент сбоя')).toHaveText('Фоновая работа');
    }
    await backToQueue();
  }
  await row(unknown).getByRole('link').click();
  await expect(value('Позиция на момент сбоя')).toHaveText('Позиция не подтверждена');
  await expect(value('Причина')).toHaveText(unknown);
  await backToQueue();
  await row(dialogue).getByRole('link').click();
  await expect(value('Текущая позиция')).toHaveText('2 из 9');
  await expect(value('Причина')).toHaveText(dialogue);
  await expect(value('Внутренний код')).toHaveText('AS_UNADDRESSED_RESPONSE');
  await expect(value('Попытка в серии')).toHaveText('3 из 3');
  await expect(value('Что сохранилось')).toHaveText('Текст сохранён');
  await expect(value('Пакет')).toHaveText('CASE.SPEC.01 · 2.3');
  await expect(value('HTTP')).toHaveText('422');
  await expect(value('На момент сбоя')).toHaveText('Текущая работа');
  await expect(root.getByRole('heading', { name: 'История проблемы' })).toBeVisible();
  await expect(root).toContainText('Повтор завершился другой ошибкой · AS_REVIEW_PROVIDER_FAILED');
  await expect(root.getByRole('button', { name: /повторить|восстановить/i })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await root.getByRole('link', { name: 'Подготовить передачу' }).click();
  await expect(root.getByLabel('Текст передачи')).toHaveText(packet);
  await root.getByRole('button', { name: 'Скопировать сведения' }).click();
  await expect(root.getByText('Сведения скопированы.')).toBeVisible();
  expect((await page.evaluate(() => navigator.clipboard.readText())).replaceAll('\r\n', '\n')).toBe(packet);
});

const recoveryAssessment = '349922ba-831b-4b93-91fe-86f7160bbd4e';
const recoveryTarget = {
  problem_reference: reference,
  work_id: 'ea68450f-7c47-4a80-a32c-c4979bedc50a',
  situation_id: '012e7529-2673-473e-ab0b-0c7d093d3ed4',
  action_id: '452c9cdf-b254-4aa3-96db-60408765e259',
  failure_version: 3,
};
const workRetryPath = `/users/assessment/${recoveryAssessment}/work/${recoveryTarget.work_id}/retry`;
const workRetryLabel = 'Повторить обработку хода';
const workRetry = { method: 'POST', path: workRetryPath, label: workRetryLabel, target: recoveryTarget };
const firstReason = 'Ход сохранён. Ответ персонажа не подтверждён.';
const failureDiagnosis = { reason: firstReason, error_code: 'AS_UNADDRESSED_RESPONSE', work_scope: 'current' };
const recoveryCard = (fields) => ({
  ...nativeProblem(3, 73), reference, assessment_id: recoveryAssessment, assignment_id: 1041,
  situation_id: recoveryTarget.situation_id, outcome: 'failed', active: true, stage_label: 'Диалог',
  diagnosis: failureDiagnosis, handoff_text: firstReason,
  history: [{ outcome: 'failed', diagnosis: failureDiagnosis, occurred_at: '2026-12-11T12:00:00Z' }],
  ...fields,
});

const recoveryReceipt = (request) => ({ recovery_receipt: {
  request_id: request.request_id, assessment_id: recoveryAssessment, work_id: request.work_id,
  situation_id: request.situation_id, action_id: request.action_id, failure_version: request.failure_version,
  status: 'queued', queued_at: '2026-12-11T12:11:00Z',
} });

async function openRecoveryCard(page, card) {
  await page.route('**' + endpoint + '/' + reference, (route) => route.fulfill({ json: card() }));
  await page.goto(preview.base + '/demo/superadmin/confirmed/');
  await page.goto(preview.base + '/?screen=admin-platform-problems&issue=' + reference);
  return page.locator('#platform-problems');
}

test('S02 сверяет исходную квитанцию после тайм-аута и показывает состояние работы', async ({ page }) => {
  const warning = 'После обработки продолжится расход времени текущей ситуации.';
  const firstPost = Promise.withResolvers();
  const releaseFirst = Promise.withResolvers();
  const posts = [];
  let recovery;
  await page.route('**' + workRetryPath, async (route) => {
    expect(route.request().method()).toBe('POST');
    const request = route.request().postDataJSON();
    posts.push(request);
    if (posts.length === 1) {
      recovery = { state: 'queued', label: 'Повтор поставлен' };
      firstPost.resolve();
      await releaseFirst.promise;
      await route.abort().catch(() => {});
      return;
    }
    await route.fulfill({ json: recoveryReceipt(request) });
  });
  const root = await openRecoveryCard(page, () => recoveryCard({
    recovery, operator_actions: recovery ? [] : [{ ...workRetry, warning }],
  }));
  const retry = root.getByRole('button', { name: workRetryLabel });
  const check = root.getByRole('button', { name: 'Проверить состояние' });
  await expect(retry).toHaveAccessibleDescription(warning);
  await page.clock.install();
  try {
    await retry.click();
    await firstPost.promise;
    await expect(retry).toBeDisabled();
    await retry.evaluate((button) => button.click());
    expect(posts).toHaveLength(1);
    await page.clock.fastForward(10_050);
    await expect(root.getByRole('status')).toHaveText('Повтор поставлен в очередь.');
  } finally {
    releaseFirst.resolve();
  }
  expect(posts).toEqual([
    { ...recoveryTarget, request_id: expect.any(String) },
    { ...recoveryTarget, request_id: posts[0].request_id },
  ]);
  await expect(retry).toHaveCount(0);
  await expect(check).toBeFocused();
  await expect(root.getByText('Повтор поставлен', { exact: true })).toBeVisible();
  await expect(root.getByText('Восстановлено', { exact: true })).toHaveCount(0);

  for (const [state, label, reason] of [
    ['running', 'Выполняется'], ['restored', 'Восстановлено'],
    ['failed_again', 'Новый отказ', 'Сохранён новый отказ обработки ответа.'],
    ['obsolete', 'Утратило актуальность', 'Сбор ответов завершён.'],
  ]) {
    recovery = { state, label, reason };
    await check.click();
    await expect(root.getByText(label, { exact: true })).toBeVisible();
    if (reason) await expect(root.getByText(reason, { exact: true })).toBeVisible();
  }
  await expect(root.locator('.support-card').first()).toContainText(firstReason + ' · AS_UNADDRESSED_RESPONSE');
});

test('S02 держит ключ при неподтверждённой квитанции и обновляет цель после 409', async ({ page }) => {
  const posts = [];
  let obsolete = false;
  await page.route('**' + workRetryPath, async (route) => {
    const request = route.request().postDataJSON();
    posts.push(request);
    if (posts.length <= 2) {
      const wrongReceipt = recoveryReceipt({ ...request, work_id: recoveryTarget.situation_id });
      await route.fulfill({ json: wrongReceipt });
    } else {
      obsolete = true;
      await route.fulfill({ status: 409, json: { detail: 'ASSESSMENT_RECOVERY_TARGET_CHANGED' } });
    }
  });
  const root = await openRecoveryCard(page, () => recoveryCard(obsolete ? {
    recovery: { state: 'obsolete', label: 'Утратило актуальность', reason: 'Исходная работа больше не блокирует оценку.' },
    operator_actions: [],
  } : { operator_actions: [workRetry] }));
  const retry = root.getByRole('button', { name: workRetryLabel });
  await retry.click();
  await expect(root.getByRole('status')).toContainText('Не удалось подтвердить повтор.');
  await expect(retry).toBeEnabled();
  expect(posts).toHaveLength(2);
  await retry.click();
  await expect(root.getByRole('status')).toContainText('Состояние работы изменилось.');
  await expect(root.getByText('Утратило актуальность', { exact: true })).toBeVisible();
  await expect(retry).toHaveCount(0);
  expect(posts).toEqual([posts[0], posts[0], posts[0]]);
});

test('S02 скрывает несвязанные цели и сохраняет действующий повтор М6', async ({ page }) => {
  const legacyPath = `/users/assessment/${recoveryAssessment}/m6/${recoveryTarget.work_id}/retry`;
  const invalidActions = [
    { ...workRetry, label: 'Чужой маршрут', path: `${workRetryPath}?another=1` },
    { ...workRetry, label: 'Чужая проблема', target: { ...recoveryTarget, problem_reference: nativeProblem(3, 18).reference } },
    { ...workRetry, label: 'Чужая ситуация', target: { ...recoveryTarget, situation_id: recoveryTarget.work_id } },
    { ...workRetry, label: 'Неверная версия', target: { ...recoveryTarget, failure_version: '3' } },
    { ...workRetry, label: 'Неверное действие', target: { ...recoveryTarget, action_id: 'invalid' } },
  ];
  const posts = [];
  await page.route('**' + legacyPath, (route) => {
    posts.push({ method: route.request().method(), body: route.request().postData() });
    return route.fulfill({ json: { accepted: true } });
  });
  const root = await openRecoveryCard(page, () => recoveryCard({
    recovery: { state: 'unavailable', label: 'Повтор недоступен', reason: 'Исходный снимок отсутствует.' },
    operator_actions: [...invalidActions, { method: 'POST', path: legacyPath, label: 'Повторить М6' }],
  }));
  await expect(root.getByText('Повтор недоступен', { exact: true })).toBeVisible();
  await expect(root.getByText('Исходный снимок отсутствует.', { exact: true })).toBeVisible();
  for (const action of invalidActions) await expect(root.getByRole('button', { name: action.label })).toHaveCount(0);
  await root.getByRole('button', { name: 'Повторить М6' }).click();
  await expect(root.getByRole('status')).toHaveText('Повтор поставлен в очередь.');
  expect(posts).toEqual([{ method: 'POST', body: null }]);
});

test('Карточка расхождения показывает основание и исход в мобильной очереди', async ({ page }, info) => {
  const card = JSON.parse(await readFile(new URL(
    '../../docs/evc/evidence/context-case-alerts/student-card.json', import.meta.url,
  ), 'utf8'));
  const detail = { ...card, organization_id: 3, handoff_text: 'Синтетическая запись' };
  const closed = {
    ...detail, active: false, outcome: 'corrected', outcome_label: 'Выбранная версия устранила расхождение',
  };
  let resolved = false;
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**' + endpoint + '**', async intercepted => {
    const url = new URL(intercepted.request().url());
    const item = resolved ? closed : detail;
    if (url.pathname === endpoint) {
      const history = url.searchParams.get('history') === 'true';
      return intercepted.fulfill({ json: { items: history === resolved ? [item] : [], next_before: null } });
    }
    expect(url.pathname).toBe(endpoint + '/' + detail.reference);
    return intercepted.fulfill({ json: item });
  });
  const root = page.locator('#platform-problems');
  await page.goto(preview.base + '/demo/superadmin/confirmed/');
  await page.getByRole('link', { name: 'Проблемы', exact: true }).click();
  const open = root.getByRole('link', { name: 'STUD.01 · расхождение контекста' });
  await expect(root).toContainText(detail.summary);
  await open.click();
  await expect(root.getByRole('heading', { name: 'Недостаточно данных' })).toBeVisible();
  await expect(root).toContainText(detail.finding.evidence[0].quote);
  await expect(root).toContainText(detail.finding.consequence);
  await expect(root).toContainText(detail.outcome_label);
  await expect(root).toContainText(detail.preparation_reference);
  await expect(root.getByRole('heading', { name: 'История находки' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: info.outputPath('student-context-case-alarm.png'), fullPage: true });

  resolved = true;
  await root.getByRole('link', { name: 'К проблемам' }).click();
  await expect(open).toHaveCount(0);
  await root.getByRole('link', { name: 'История исправлений' }).click();
  await expect(open).toBeVisible();
  await open.click();
  await expect(root).toContainText(closed.outcome_label);
});
