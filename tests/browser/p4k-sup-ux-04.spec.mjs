import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { test, expect } from '@playwright/test';
import { startAdminProgramPreview } from '../../scripts/adm-program-ui-preview.mjs';

const evidence = process.env.P4K_UX04_SCREENSHOTS;
const reference = process.env.P4K_UX04_REFERENCE_URL;
const appVersion = /^version = "([^"]+)"$/m.exec(await readFile(new URL('../../pyproject.toml', import.meta.url), 'utf8'))[1];
let preview;
test.beforeAll(async () => { preview = await startAdminProgramPreview({ port: 18964 }); });
test.afterAll(async () => { await preview?.close(); });

const createOrganization = (id, code, name, active, reports) => ({
  id, code, name, is_active: active, admins: [], members: [], domains: [],
  members_count: 0, reports_count: reports, assessment_program: null,
});
const historyLink = (page) => page.getByRole('link', { name: 'Журнал и операции' });
const badge = (page) => page.locator('[data-platform-org-state]');
const availability = (page) => page.getByRole('region', { name: 'Управление доступностью' });
const writes = (state) => state.requests.filter(({ method }) => method !== 'GET');
const organizationUrl = (id) => '/users/admin/organizations/' + id;
const lifecycleCases = [
  { id: 3, code: 'vector', name: 'ООО «Вектор»', admins: 2, reports: 8, verb: 'Деактивировать',
    before: 'Активна', after: 'Неактивна', result: 'Организация деактивирована.',
    consequence: /Состав, назначения, отчёты и история сохраняются/,
    command: { method: 'DELETE', pathname: organizationUrl(3) } },
  { id: 5, code: 'liniya', name: 'АНО «Линия»', admins: 1, reports: 3, verb: 'Восстановить',
    before: 'Неактивна', after: 'Активна', result: 'Организация восстановлена.',
    consequence: /Доступ вернётся по текущим ролям/,
    command: { method: 'POST', pathname: organizationUrl(5) + '/restore' } },
];
const lifecycleTrigger = (page, org) => availability(page).getByRole('button', { name: org.verb + ' организацию', exact: true });
const lifecycleConfirm = (page, org) => availability(page).getByRole('button', { name: org.verb, exact: true });
const historyRead = (org) => ({ method: 'GET', pathname: organizationUrl(org.id) + '/history' });
const waitForCall = (page, call) => page.waitForRequest((request) =>
  request.method() === call.method && new URL(request.url()).pathname === call.pathname);
const showPurge = async (page) => {
  await page.getByRole('button', { name: 'Удалить организацию' }).click();
  await expect(page.getByRole('heading', { name: 'Состав полного удаления' })).toBeVisible();
};

async function fixture(page, { superadmin = true } = {}) {
  const vector = createOrganization(3, 'vector', 'ООО «Вектор»', true, 8);
  const liniya = createOrganization(5, 'liniya', 'АНО «Линия»', false, 3);
  vector.admins = [
    { user_id: 31, email: 'i.sokolov@example.test', full_name: 'Илья Соколов' },
    { user_id: 32, email: 'a.belova@example.test', full_name: 'Анна Белова' },
  ];
  liniya.admins = [{ user_id: 51, email: 'n.fomina@example.test', full_name: 'Нина Фомина' }];
  const state = { items: [vector, liniya], requests: [], posts: [], receipt: null, execution: false,
    blocked: false, stale: false, dropWrite: false, receiptMode: 'exact', lifecycleWriteLost: false,
    lifecycleRead: 'exact', lifecycleWriteGate: null, lifecycleReadGate: null, purgePreviewGate: null };
  const dashboard = { is_superadmin: superadmin, metrics: [], insights: [], activity_series: [], competency_average: [] };
  const listing = () => ({ is_superadmin: superadmin, purge_preview_available: true,
    physical_purge_available: state.execution, items: superadmin ? state.items : [vector], assessment_programs: [] });
  await page.route('**/users/**', async (route) => {
    const request = route.request();
    const { pathname, searchParams } = new URL(request.url());
    const method = request.method();
    state.requests.push({ method, pathname });
    const json = (data, status = 200) => route.fulfill({ json: data, status });
    if (['/users/session/restore', '/users/18/session-bootstrap'].includes(pathname)) return json({
      authenticated: true, user: { id: 18, email: 'synthetic@example.test', full_name: 'Синтетический оператор' },
      is_admin: true, admin_dashboard: dashboard,
    });
    if (pathname === '/users/version') return json({ version: appVersion });
    if (pathname === '/users/session/logout') return json({ ok: true });
    if (pathname === '/users/admin/dashboard') return json(dashboard);
    if (pathname === '/users/admin/organizations') return json(listing());
    if (pathname === '/users/admin/support/preparation') return json({ items: [], next_before: null });
    if (pathname.endsWith('/questionnaire')) return json({ items: [] });
    const target = pathname.match(/^\/users\/admin\/organizations\/(\d+)(.*)$/);
    if (!target || !superadmin) return json({}, 403);
    const id = Number(target[1]);
    const item = state.items.find((org) => org.id === id);
    const operation = target[2].match(/^\/purge\/operations\/(.+)$/);
    if (operation && method === 'GET') {
      if (state.receiptMode === 'down') return json({}, 503);
      if (!state.receipt || state.receipt.operation_id !== operation[1] ||
          state.receipt.preview_fingerprint !== searchParams.get('preview_fingerprint')) {
        return json({ detail: 'DELETION_RECEIPT_NOT_FOUND' }, 404);
      }
      return json({ ok: true, organization_id: id, operation_id: state.receiptMode === 'wrong' ? 'different' : operation[1],
        preview_fingerprint: state.receipt.preview_fingerprint });
    }
    if (!item) return json({}, 404);
    if (target[2] === '/history' && method === 'GET') {
      await state.lifecycleReadGate;
      if (state.lifecycleRead === 'down') return json({}, 503);
      return json({ organization_id: state.lifecycleRead === 'wrong' ? id + 1 : id, is_active: item.is_active, events: [
        ...(id === 3 ? [
          { kind: 'administrator_added', occurred_at: '2026-11-20T10:30:00', subject: 'Анна Белова', actor: 'Синтетический оператор' },
          { kind: 'program_connected', occurred_at: '2026-11-18T14:12:00', subject: 'Пилот 4К · 1.2', actor: null },
        ] : []),
        { kind: 'created', occurred_at: '2026-11-17T10:30:00', actor: null },
      ] });
    }
    if ((method === 'DELETE' && !target[2]) || (method === 'POST' && target[2] === '/restore')) {
      await state.lifecycleWriteGate;
      item.is_active = method === 'POST';
      return state.lifecycleWriteLost ? route.abort('connectionreset') : json(listing());
    }
    if (target[2] === '/purge-preview') {
      if (state.purgePreviewGate) {
        await state.purgePreviewGate;
        return json({ detail: 'Admin session not found' }, 401);
      }
      return json({
        target_id: id, target_type: 'organization', fingerprint: (state.stale ? 'a' : 'b').repeat(64),
        execution_available: state.execution,
        tables: { 'public.organizations': 1, 'public.m8_reports': item.reports_count },
        total_rows: 1 + item.reports_count,
        accounts: [
          { email: 'shared@example.test', will_delete_account: false },
          { email: null, will_delete_account: true },
          ...(state.blocked ? [{ email: 'protected@example.test', preserved_reason: 'configured_account', will_delete_account: false }] : []),
        ],
        execution_blockers: state.blocked ? [{ reason: 'configured_account', email: 'protected@example.test' }] : [],
      });
    }
    if (target[2] === '/purge' && method === 'POST') {
      const command = request.postDataJSON();
      state.posts.push(command);
      if (state.stale) {
        state.stale = false;
        return json({ detail: 'PURGE_PREVIEW_STALE' }, 409);
      }
      if (state.dropWrite) {
        state.dropWrite = false;
        return route.abort('connectionreset');
      }
      state.receipt = command;
      state.items = state.items.filter((org) => org !== item);
      return route.abort('connectionreset');
    }
    return json({}, 404);
  });
  await page.goto(preview.base + '/demo/' + (superadmin ? 'superadmin' : 'admin') + '/confirmed/');
  if (superadmin) await page.locator('#admin-open-organizations-button').click();
  return state;
}

async function openHistory(page, name) {
  await page.getByRole('link', { name, exact: true }).click();
  await historyLink(page).click();
  await expect(page.getByRole('heading', { name: 'Журнал организации' })).toBeVisible();
  await expect(page.getByText('Создана организация', { exact: true })).toBeVisible();
}

for (const org of lifecycleCases) {
  test(org.verb + ': confirmation and keyboard order stay inside the organization page', async ({ page }) => {
    const state = await fixture(page);
    await openHistory(page, org.name);
    await expect(page).toHaveURL(new RegExp('org=' + org.id + '&view=history'));
    if (org.id === 3) {
      await expect(page.getByText('Автор · Синтетический оператор')).toBeVisible();
      await expect(page.locator('time').first()).toHaveAttribute('datetime', '2026-11-20T10:30:00');
    }
    const trigger = lifecycleTrigger(page, org);
    await trigger.focus();
    await page.keyboard.press('Enter');
    const confirmation = availability(page).getByRole('group', { name: org.verb + ' организацию?' });
    const cancel = confirmation.getByRole('button', { name: 'Отмена' });
    await expect(confirmation).toBeVisible();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(confirmation).toContainText(org.name + ' · ' + org.code + ' · администраторов: ' +
      org.admins + ' · отчётов: ' + org.reports + '.');
    await expect(availability(page)).toContainText(org.consequence);
    await expect(cancel).toBeFocused();
    await page.keyboard.press('Shift+Tab');
    await expect(lifecycleConfirm(page, org)).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(cancel).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(page.getByRole('button', { name: 'Удалить организацию' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(confirmation).toBeHidden();
    await expect(trigger).toBeFocused();
    await trigger.click();
    await expect(cancel).toBeFocused();
    await cancel.click();
    await expect(confirmation).toBeHidden();
    await expect(trigger).toBeFocused();
    expect(writes(state)).toEqual([]);
  });

  for (const responseLost of [false, true]) {
    test(org.verb + ': one write and an exact read after ' + (responseLost ? 'a lost response' : 'success'), async ({ page }) => {
      const state = await fixture(page);
      await openHistory(page, org.name);
      await expect(badge(page)).toHaveText(org.before);
      await lifecycleTrigger(page, org).click();
      const confirm = lifecycleConfirm(page, org);
      const reading = Promise.withResolvers();
      state.lifecycleReadGate = reading.promise;
      state.lifecycleWriteLost = responseLost;
      const before = state.requests.length;
      try {
        const read = waitForCall(page, historyRead(org));
        await confirm.dblclick();
        await read;
        await expect(confirm).toBeDisabled();
        await expect(lifecycleTrigger(page, org)).toBeHidden();
        await expect(badge(page)).toHaveText(org.before);
        await expect(availability(page).getByRole('status')).toHaveText('Проверяем состояние после команды…');
        expect(writes(state)).toEqual([org.command]);
      } finally {
        reading.resolve();
      }
      await expect(badge(page)).toHaveText(org.after);
      await expect(availability(page).getByRole('status')).toHaveText(org.result);
      expect(state.requests.slice(before).filter(({ pathname }) => pathname.startsWith(organizationUrl(org.id))))
        .toEqual([org.command, historyRead(org)]);
      await expect(page.locator('.org-history-timeline li')).toHaveCount(org.id === 3 ? 3 : 1);
      await page.reload();
      await expect(badge(page)).toHaveText(org.after);
      await page.getByRole('link', { name: 'Обзор' }).click();
      await expect(page.getByText('Опубликованные отчёты за всё время:')).toContainText(String(org.reports));
    });
  }

  test(org.verb + ': an unknown outcome is checked by GET and rejects a different ID', async ({ page }) => {
    const state = await fixture(page);
    await openHistory(page, org.name);
    await lifecycleTrigger(page, org).click();
    state.lifecycleWriteLost = true;
    state.lifecycleRead = 'down';
    const before = state.requests.length;
    await lifecycleConfirm(page, org).click();
    const feedback = availability(page).getByRole('status');
    const check = availability(page).getByRole('button', { name: 'Проверить состояние', exact: true });
    await expect(feedback).toContainText('Не удалось подтвердить состояние после команды.');
    await expect(check).toBeFocused();
    await expect(lifecycleTrigger(page, org)).toBeHidden();
    await expect(badge(page)).toHaveText(org.before);

    state.lifecycleRead = 'wrong';
    await check.click();
    await expect(feedback).toContainText('Не удалось подтвердить состояние после команды.');
    await expect(badge(page)).toHaveText(org.before);
    state.lifecycleRead = 'exact';
    await check.click();
    await expect(feedback).toHaveText(org.result);
    await expect(badge(page)).toHaveText(org.after);
    expect(state.requests.slice(before)).toEqual([org.command, historyRead(org), historyRead(org), historyRead(org)]);
  });
}

test('a late lifecycle result leaves the other organization and its focus alone', async ({ page }) => {
  const state = await fixture(page);
  const [original, other] = lifecycleCases;
  state.items.find((item) => item.id === other.id).is_active = true;
  await openHistory(page, original.name);
  await lifecycleTrigger(page, original).click();
  const writing = Promise.withResolvers();
  state.lifecycleWriteGate = writing.promise;
  const registry = page.getByRole('navigation', { name: 'Путь к организации' }).getByRole('link', { name: 'Организации' });
  try {
    const sent = waitForCall(page, original.command);
    await lifecycleConfirm(page, original).click();
    await sent;
    await registry.click();
    await openHistory(page, other.name);
    await expect(badge(page)).toHaveText(original.before);
    await availability(page).getByRole('button', { name: 'Деактивировать организацию', exact: true }).click();
    const cancel = availability(page).getByRole('button', { name: 'Отмена' });
    await expect(cancel).toBeFocused();
    const read = page.waitForResponse((response) =>
      new URL(response.url()).pathname === historyRead(original).pathname);
    writing.resolve();
    await (await read).finished();
    await expect(badge(page)).toHaveText(original.before);
    await expect(cancel).toBeFocused();
    await expect(availability(page)).toContainText(other.name);
    await expect(availability(page).getByRole('status')).toBeHidden();
  } finally {
    writing.resolve();
  }
  await registry.click();
  await openHistory(page, original.name);
  await expect(badge(page)).toHaveText(original.after);
  await expect(availability(page).getByRole('status')).toHaveText(original.result);
  expect(writes(state)).toEqual([original.command]);
});

test('sign-out prevents the previous session from reading back the pending command', async ({ page }) => {
  const state = await fixture(page);
  const [org] = lifecycleCases;
  await openHistory(page, org.name);
  await lifecycleTrigger(page, org).click();
  const writing = Promise.withResolvers();
  state.lifecycleWriteGate = writing.promise;
  const before = state.requests.length;
  try {
    const sent = waitForCall(page, org.command);
    await lifecycleConfirm(page, org).click();
    await sent;
    await page.locator('#admin-organizations-account-name').click();
    await page.locator('#admin-organizations-logout-button').click();
    await expect(page.locator('#admin-organizations-panel')).toBeHidden();
    const response = page.waitForResponse((result) =>
      result.request().method() === org.command.method && new URL(result.url()).pathname === org.command.pathname);
    writing.resolve();
    await (await response).finished();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    expect(state.requests.slice(before)).toContainEqual(org.command);
    expect(state.requests.slice(before)).not.toContainEqual(historyRead(org));
  } finally {
    writing.resolve();
  }
});

test('registry offers both pending receipt formats even beside an unreadable entry', async ({ page }) => {
  const state = await fixture(page);
  await page.evaluate(() => {
    const seed = (id, fields) => localStorage.setItem('agent4k.organizationPurge.18.' + id, JSON.stringify({
      actorId: 18, organizationId: id, operation_id: 'operation-' + id,
      preview_fingerprint: 'b'.repeat(64), acknowledge_irreversible: true, ...fields,
    }));
    seed(3, { organizationName: 'ООО «Вектор»' });
    seed(5, { confirmation_code: 'liniya' });
    seed(6, { actorId: 19 });
    localStorage.setItem('agent4k.organizationPurge.18.4', '{');
  });
  await page.reload();
  await expect(page.getByRole('button', { name: 'Проверить результат удаления' })).toHaveCount(2);
  await expect(page.locator('[data-org-purge-recovery="3"]')).toBeVisible();
  await expect(page.locator('[data-org-purge-recovery="5"]')).toBeVisible();
  expect(writes(state)).toEqual([]);
});

test('preview enforces safeguards and reload recovers the original purge receipt by GET', async ({ page }) => {
  const state = await fixture(page);
  await page.getByRole('link', { name: 'ООО «Вектор»', exact: true }).click();
  const openPurge = page.getByRole('link', { name: 'Удалить организацию', exact: true });
  await openPurge.focus();
  await page.keyboard.press('Enter');
  const heading = page.getByRole('heading', { name: 'Полное удаление организации' });
  await expect(heading).toBeFocused();
  await expect(page).toHaveURL(/org=3&view=history.*#org-purge-heading$/u);
  await expect(page.getByRole('link', { name: 'Журнал и операции' })).toHaveAttribute('aria-current', 'page');
  await page.reload();
  await expect(heading).toBeFocused();
  expect(state.requests.filter(({ method }) => method !== 'GET')).toEqual([]);
  await showPurge(page);
  await expect(page.getByText('Удаление недоступно в этом контуре. Обратитесь к техническому администратору.').first()).toBeVisible();
  await expect(page.getByRole('button', { name: 'Удалить полностью' })).toHaveCount(0);
  const close = () => page.getByRole('region', { name: 'Полное удаление организации' }).getByRole('button', { name: 'Отмена' }).click();
  const reopen = () => page.getByRole('button', { name: 'Удалить организацию' }).click();
  state.blocked = state.execution = true;
  await close();
  await expect(page.getByRole('button', { name: 'Удалить организацию' })).toBeFocused();
  await reopen();
  await expect(page.getByText('Аккаунт защищён настройками доступа')).toBeVisible();
  await expect(page.getByText(/Удаление заблокировано/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Удалить полностью' })).toHaveCount(0);
  state.blocked = false;
  state.stale = true;
  await close();
  await reopen();
  const purge = page.getByRole('region', { name: 'Полное удаление организации' });
  const send = purge.getByRole('button', { name: 'Удалить полностью' });
  await expect(purge.getByRole('textbox')).toHaveCount(0);
  await expect(purge.getByRole('checkbox')).toHaveCount(0);
  await expect(purge.getByText('Технический участник')).toBeVisible();
  expect(state.posts).toHaveLength(0);
  await page.keyboard.press('Escape');
  await expect(purge.getByRole('button', { name: 'Удалить организацию' })).toBeFocused();
  expect(state.posts).toHaveLength(0);
  await reopen();
  await send.click();
  await expect(page.getByText(/Состав удаления изменился/)).toBeVisible();
  await page.getByRole('button', { name: 'Обновить состав удаления' }).click();
  await expect(send).toBeVisible();
  expect(state.posts).toHaveLength(1);
  state.receiptMode = 'down';
  await send.click();
  await expect(page.getByRole('button', { name: 'Проверить результат удаления' })).toBeVisible();
  const original = state.posts.at(-1);
  expect(original).toEqual({ preview_fingerprint: 'b'.repeat(64),
    operation_id: expect.any(String), acknowledge_irreversible: true });
  expect(original.operation_id).not.toBe(state.posts[0].operation_id);
  await page.reload();
  const check = page.getByRole('button', { name: 'Проверить результат удаления' });
  await expect(check).toBeVisible();
  state.receiptMode = 'wrong';
  await check.click();
  await expect(page.getByText(/Исход удаления пока неизвестен/)).toBeVisible();
  state.receiptMode = 'exact';
  await check.click();
  await expect(page.getByText(/подтверждено квитанцией/)).toBeVisible();
  expect(state.posts).toHaveLength(2);
  expect(state.requests.filter(({ method, pathname }) => method === 'GET' &&
    pathname.endsWith('/purge/operations/' + original.operation_id))).toHaveLength(3);
  await expect(page.getByRole('link', { name: 'АНО «Линия»', exact: true })).toBeVisible();
});

test('organization administrators cannot open the platform history view', async ({ page }) => {
  const state = await fixture(page, { superadmin: false });
  await page.goto(preview.base + '/?screen=admin-organizations&org=3&view=history');
  await expect(page.locator('#admin-organizations-panel')).toBeVisible();
  await expect(historyLink(page)).toHaveCount(0);
  expect(state.requests.some(({ pathname }) => pathname.endsWith('/history'))).toBe(false);
});

test('an absent receipt permits an explicit retry of the same confirmed command', async ({ page }) => {
  const state = await fixture(page);
  state.execution = state.dropWrite = true;
  await openHistory(page, 'ООО «Вектор»');
  await showPurge(page);
  await page.getByRole('button', { name: 'Удалить полностью' }).click();
  await expect(page.getByText(/Квитанция пока отсутствует/)).toBeVisible();
  expect(state.posts).toHaveLength(1);
  const check = page.getByRole('button', { name: 'Проверить результат удаления' });
  state.execution = false;
  await page.reload();
  await check.click();
  await expect(page.getByText(/Повтор команды недоступен/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Повторить ту же команду' })).toBeHidden();
  expect(state.posts).toHaveLength(1);
  state.execution = true;
  await page.reload();
  await check.click();
  await page.getByRole('button', { name: 'Повторить ту же команду' }).click();
  await expect(page.getByText(/подтверждено квитанцией/)).toBeVisible();
  expect(state.posts).toEqual([state.posts[0], state.posts[0]]);
});

test('a late purge response for a previous card does not recover the session or replace the current card', async ({ page }) => {
  const state = await fixture(page);
  await openHistory(page, 'ООО «Вектор»');
  const delayed = Promise.withResolvers();
  state.purgePreviewGate = delayed.promise;
  const started = waitForCall(page, { method: 'GET', pathname: organizationUrl(3) + '/purge-preview' });
  try {
    await page.getByRole('button', { name: 'Удалить организацию', exact: true }).click();
    await started;
    await expect(page.getByText('Читаем состав удаления…')).toBeVisible();
    await page.getByRole('navigation', { name: 'Путь к организации' }).getByRole('link', { name: 'Организации' }).click();
    await openHistory(page, 'АНО «Линия»');
    const before = state.requests.filter(({ pathname }) => pathname.includes('/session')).length;
    const response = page.waitForResponse((value) => new URL(value.url()).pathname === organizationUrl(3) + '/purge-preview');
    delayed.resolve();
    expect((await response).status()).toBe(401);
    await expect(page.getByRole('heading', { name: 'АНО «Линия»', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Состав полного удаления' })).toHaveCount(0);
    expect(state.requests.filter(({ pathname }) => pathname.includes('/session'))).toHaveLength(before);
    expect(state.posts).toHaveLength(0);
  } finally {
    delayed.resolve();
  }
});

test('product and v1.6 comparison at 1440, 390 and 320 px', async ({ page, browser }) => {
  test.skip(!reference || !evidence, 'Visual comparison requires local reference and an evidence directory.');
  await mkdir(evidence, { recursive: true });
  const metrics = [];
  const documentWidth = (target) => target.evaluate(() => document.documentElement.scrollWidth);
  const measure = (target, selectors) => target.getByRole('heading', { name: 'Управление доступностью' })
    .evaluate((heading, { summary, confirm, cancel }) => {
      const section = heading.closest('section');
      const region = section.getBoundingClientRect();
      const elements = { description: heading.nextElementSibling, summary: section.querySelector(summary),
        confirm: section.querySelector(confirm), cancel: section.querySelector(cancel) };
      return {
        viewport: innerWidth,
        document: document.documentElement.scrollWidth,
        section: { x: region.x, width: region.width, height: region.height },
        font: getComputedStyle(heading).fontFamily,
        elements: Object.fromEntries(Object.entries(elements).map(([name, element]) => {
          const rect = element.getBoundingClientRect();
          const style = getComputedStyle(element);
          return [name, { x: rect.x - region.x, y: rect.y - region.y, width: rect.width, height: rect.height,
            background: style.backgroundColor, fontSize: style.fontSize,
            outline: style.outlineStyle, outlineWidth: style.outlineWidth, outlineColor: style.outlineColor,
            outlineOffset: style.outlineOffset, focused: element === document.activeElement }];
        })),
      };
    }, selectors);
  const state = await fixture(page);
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({ width, height: 1000 });
    const demo = await browser.newPage({ viewport: { width, height: 1000 }, locale: 'ru-RU' });
    for (const org of lifecycleCases) {
      await page.goto(preview.base + '/?screen=admin-organizations&org=' + org.id + '&view=history');
      await expect(page.getByText('Создана организация', { exact: true })).toBeVisible();
      await expect(badge(page)).toHaveText(org.before);
      await demo.goto(reference + '/v1.6/?screen=organization-history&org=' + org.code + '&view=screen');
      await expect(demo.getByRole('heading', { name: 'Журнал организации' })).toBeVisible();
      const operation = lifecycleTrigger(page, org);
      await operation.focus();
      await page.keyboard.press('Enter');
      await expect(availability(page).getByRole('button', { name: 'Отмена' })).toBeFocused();
      await demo.locator('[data-act="org-lifecycle-open"]').focus();
      await demo.keyboard.press('Enter');
      await demo.locator('[data-act="org-lifecycle-confirm"]').focus();
      await demo.keyboard.press('Tab');
      await expect(demo.locator('[data-act="org-dismiss"]')).toBeFocused();
      await Promise.all([page, demo].map((target) => target.evaluate(async () => {
        await document.fonts.ready;
        window.scrollTo({ top: 0, behavior: 'instant' });
      })));
      const product = await measure(page, { summary: '.org-lifecycle-summary',
        confirm: '[data-history-action="confirm-lifecycle"]', cancel: '[data-history-action="cancel-lifecycle"]' });
      const prototype = await measure(demo, { summary: 'div.org-details',
        confirm: '[data-act="org-lifecycle-confirm"]', cancel: '[data-act="org-dismiss"]' });
      for (const measured of [product, prototype]) {
        expect(measured.document).toBe(width);
        expect(measured.font).toContain('Onest');
        const { description, summary, confirm, cancel } = measured.elements;
        expect(summary.y).toBeGreaterThanOrEqual(description.y + description.height);
        expect(confirm.y).toBeGreaterThanOrEqual(summary.y + summary.height);
        expect(confirm.height).toBeGreaterThanOrEqual(48);
        expect(cancel.height).toBeGreaterThanOrEqual(48);
        expect(cancel.x + cancel.width).toBeLessThan(measured.section.width);
        expect(cancel.focused).toBe(true);
        expect(cancel.outline).toBe('solid');
      }
      metrics.push({ organization: org.code, width, product, reference: prototype });
      const filename = width + '-' + org.code;
      await page.screenshot({ path: path.join(evidence, filename + '-product.png'), fullPage: true });
      await demo.screenshot({ path: path.join(evidence, filename + '-reference.png'), fullPage: true });
      await page.keyboard.press('Escape');
      await expect(operation).toBeFocused();
      await showPurge(page);
      await expect(page.getByRole('heading', { name: 'Состав полного удаления' })).toBeFocused();
      expect(await documentWidth(page)).toBe(width);
      if (org.id === 3) {
        state.execution = state.blocked = true;
        const close = page.getByRole('region', { name: 'Полное удаление организации' }).getByRole('button', { name: 'Отмена' });
        const open = page.getByRole('button', { name: 'Удалить организацию' });
        await close.click();
        await open.click();
        await expect(page.getByText('Аккаунт защищён настройками доступа')).toBeVisible();
        expect(await documentWidth(page)).toBe(width);
        state.blocked = false;
        await close.click();
        await open.click();
        await expect(page.getByRole('button', { name: 'Удалить полностью' })).toBeVisible();
        expect(await documentWidth(page)).toBe(width);
        state.execution = false;
      }
    }
    await demo.close();
  }
  await writeFile(path.join(evidence, 'measurements.json'), JSON.stringify({
    sourceHeadSha: preview.identity.source_head_sha, appVersion, chromium: browser.version(), comparisons: metrics,
  }, null, 2) + '\n');
});
