import { browserStand } from './fixtures/run-evidence.mjs';
import { dirname as standDirectory, join as standPath } from 'node:path';
import { expect, test } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { closeSync, mkdirSync, openSync } from 'node:fs';
import path from 'node:path';

const checkLabel = 'Проверить состояние';
const statuses = {
  first_failed: 'Не удалось подготовить оценку',
  unknown_failure: 'Не удалось подготовить оценку',
  failed: 'Ожидание следующей ситуации',
  processing_failed: 'Не удалось сформировать итоговый отчёт',
  running: 'Идёт подготовка оценки',
  stale: 'Не удалось подготовить оценку',
  sent: 'Письмо отправлено',
  ready: 'Отчёт готов',
};

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

async function rowGeometry(row) {
  return row.evaluate((node) => {
    const rect = (element) => {
      const box = element.getBoundingClientRect();
      return { left: box.left, right: box.right, top: box.top, bottom: box.bottom, center: (box.top + box.bottom) / 2 };
    };
    const type = (selector) => {
      const style = getComputedStyle(node.querySelector(selector));
      return [style.fontSize, style.lineHeight, style.fontWeight];
    };
    const name = '.admin-organization-member-name';
    const badge = '.admin-organization-current-stage';
    const stage = '.admin-organization-member-stage';
    return {
      row: rect(node), identity: rect(node.children[0]), stage: rect(node.children[1]), actions: rect(node.children[2]),
      width: innerWidth, scrollWidth: document.documentElement.scrollWidth, scale: visualViewport.scale, dpr: devicePixelRatio,
      nameType: type(name), badgeType: type(badge), detailType: type(stage + ' span'),
      badgeColor: getComputedStyle(node.querySelector(badge)).backgroundColor,
    };
  });
}

test('ADM-VIS-02 · Состояние, карточка и точная отмена на локальном PostgreSQL', async ({ page, context }, info) => {
  test.setTimeout(120000);
  if (!process.env.STAND_ADMIN_URL) throw new Error('Explicit isolated STAND_ADMIN_URL required');
  const port = 18883;
  const base = `http://127.0.0.1:${port}`;
  const listUrl = base + '/users/admin/organizations';
  const stand = standPath(browserStand(info, 'adm-vis-02'), 'state.json');
  const python = process.env.BROWSER_PYTHON || path.join(process.cwd(), '.venv/bin/python');
  mkdirSync(path.dirname(stand), { recursive: true });
  const run = (file, action, options = []) => {
    const result = spawnSync(python, [file, action, '--state', stand, ...options], { encoding: 'utf8', timeout: 45000 });
    if (result.status !== 0) throw new Error(`${action}: ${result.error || result.stderr}`);
    return result.stdout.trim().split('\n').at(-1);
  };
  const cli = (action) => run('scripts/test_stand.py', action, ['--port', String(port)]);
  const input = (action) => run('tests/path_admin_browser_inputs.py', action);
  const readback = () => JSON.parse(input('cabinet-state'));
  let server;
  cli('create');
  try {
    cli('bootstrap');
    cli('seed');
    const fixture = JSON.parse(input('visual-states'));
    const id = fixture.organization_id;
    const log = openSync(standPath(standDirectory(stand), 'server.log'), 'w');
    server = spawn(python, ['scripts/test_stand.py', 'serve', '--state', stand, '--no-workers'], { stdio: ['ignore', log, log] });
    closeSync(log);
    await expect.poll(async () => (await fetch(base + '/health/ready').catch(() => null))?.status, { timeout: 30000 }).toBe(200);
    await context.addCookies([{ name: fixture.cookie_name, value: fixture.session, url: base }]);

    const open = async (tab) => {
      await tab.goto(base);
      await tab.locator('#admin-organization-select').selectOption(String(id));
      await tab.waitForLoadState('networkidle');
    };
    const row = (key, tab = page) => tab.locator(`[data-organization-id="${id}"] [data-member-user-id="${fixture.members[key]}"]`);
    const name = (key, tab = page) => row(key, tab).locator('[data-action="open-member-card"]');
    const action = (key) => row(key).getByRole('button', { name: checkLabel, exact: true });
    const stage = (key) => row(key).locator('.admin-organization-current-stage');
    const status = (tab = page) => tab.locator('#admin-organizations-status');
    const dialog = page.locator('dialog.org-admin-member-card');
    const close = dialog.getByRole('button', { name: 'Закрыть карточку' });
    const feedback = dialog.locator('[data-card-check-feedback]');
    const caseDetails = dialog.locator('[data-card-case]');
    const requestIsRead = (response) => response.url() === listUrl && response.request().method() === 'GET';
    const project = (data, key) => data.items.find((item) => item.id === id)
      .members.find((member) => member.user_id === fixture.members[key]).assessment_stages[fixture.ref];
    const errors = [];
    const writes = [];
    const receiptRequests = [];
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('request', (request) => {
      if (new URL(request.url()).pathname.startsWith('/users/') && request.method() !== 'GET') writes.push(request.method());
      if (new URL(request.url()).pathname.includes('/personal-invitations/operations/')) receiptRequests.push(request);
    });
    await open(page);
    const original = readback();
    const geometry = [];

    await test.step('Четыре ветки статуса, приглашение, отчёт и три ширины', async () => {
      const projection = await (await page.request.get(listUrl)).json();
      const first = project(projection, 'first_failed');
      expect(first).toMatchObject({ assignment_id: fixture.assignments.first_failed,
        assessment_id: fixture.assessments.first_failed, program_definition_id: fixture.program_id,
        code: 'preparation_failed', action: 'check_preparation', can_cancel: true, progress: { completed: 0, planned: 2 } });
      expect(first).not.toHaveProperty('preparation');
      expect(project(projection, 'failed')).toMatchObject({ assignment_id: fixture.assignments.failed,
        assessment_id: fixture.assessments.failed, program_definition_id: fixture.program_id,
        code: 'between', action: 'check_preparation', can_cancel: false, progress: { completed: 1, planned: 2 } });
      expect(fixture.catalog_case_count).not.toBe(8);
      expect(project(projection, 'processing_failed')).toMatchObject({ code: 'failed', action: 'open_processing',
        runtime_kind: 'assessment', failure_stage: 'report', processing_stage: 'report' });
      expect(project(projection, 'stale')).toMatchObject({ assessment_id: fixture.assessments.stale,
        code: 'preparation_failed', action: 'check_preparation' });
      expect(project(projection, 'stale')).not.toHaveProperty('preparation');
      for (const width of [1440, 390, 320]) {
        await page.setViewportSize({ width, height: 1000 });
        await page.evaluate(() => document.fonts.ready);
        for (const [key, label] of Object.entries(statuses)) {
          await expect(stage(key)).toHaveText(label);
          const { row: bounds, identity, stage: state, actions, ...facts } = await rowGeometry(row(key));
          expect(facts).toMatchObject({ width, scale: 1, dpr: 1, scrollWidth: width,
            nameType: ['14px', '20px', '600'], badgeType: ['13px', '18px', '400'], detailType: ['13px', '19px', '400'] });
          expect(identity.right).toBeLessThanOrEqual(actions.left);
          expect(Math.abs(identity.center - actions.center)).toBeLessThan(1);
          if (width === 1440) {
            expect(identity.right).toBeLessThan(state.left);
            expect(state.right).toBeLessThan(actions.left);
            expect(Math.abs(identity.center - state.center)).toBeLessThan(1);
          } else {
            expect(state.top).toBeGreaterThan(identity.bottom);
            expect(state.top).toBeGreaterThan(actions.bottom);
            expect(state.left).toBe(identity.left);
            expect(state.right).toBe(actions.right);
          }
          if (['first_failed', 'unknown_failure', 'processing_failed'].includes(key)) {
            expect(facts.badgeColor).toBe('rgb(255, 229, 224)');
          }
          expect(actions.right).toBeLessThanOrEqual(bounds.right);
          geometry.push({ key, ...facts, bounds, identity, state, actions });
        }
        await expect(row('first_failed').locator('.admin-organization-member-actions button')).toHaveText([checkLabel]);
        await expect(row('first_failed')).toContainText('Требуется проверка подготовки оценки.');
        await expect(row('first_failed')).not.toContainText(/AS плана|Ответственный|Номер случая/);
        await expect(row('unknown_failure')).not.toContainText('первой ситуации');
        await expect(row('failed')).toContainText('Завершено 1 из 2 ситуаций. На текущем этапе подтверждён сбой.');
        await expect(row('stale')).toContainText('Требуется проверка подготовки оценки.');
        await expect(row('ready').getByRole('button', { name: 'Открыть отчёт' })).toHaveAttribute('data-report-id', fixture.reports.ready.report_id);
        await name('failed').focus();
        await page.keyboard.press('Tab');
        await expect(action('failed')).toBeFocused();
        const read = page.waitForResponse(requestIsRead);
        await page.keyboard.press('Enter');
        expect((await read).status()).toBe(200);
        await expect(feedback).toHaveText('Состояние обновлено.');
        await expect(dialog.locator('[data-card-last-stage]')).toBeHidden();
        await expect(caseDetails).toBeHidden();
        await expect(dialog.locator('[data-card-cancel-assignment]')).toBeHidden();
        await expect(close).toBeFocused();
        await page.keyboard.press('Tab');
        await expect(dialog.getByRole('button', { name: checkLabel })).toBeFocused();
        await expect(dialog.getByRole('button', { name: 'Скопировать номер' })).toHaveCount(0);
        await page.keyboard.press('Escape');
        await expect(dialog).toHaveCount(0);
        await expect(action('failed')).toBeFocused();
      }
      await page.setViewportSize({ width: 1440, height: 1000 });
      await expect(action('processing_failed')).toHaveCount(0);
      await row('processing_failed').getByRole('button', { name: 'Подробнее об обработке' }).click();
      const processing = page.getByRole('dialog', { name: 'Не удалось сформировать итоговый отчёт' });
      await expect(processing.getByRole('button', { name: 'Проверить состояние' })).toBeVisible();
      await expect(processing).not.toContainText(/Готовится отчёт|Сведения о подготовке/);
      await page.keyboard.press('Escape');
      await expect(processing).toHaveCount(0);
    });

    await test.step('Сбой подготовки и приглашение без подтверждённой привязки', async () => {
      const memberRow = row('unknown_failure');
      await expect(memberRow.locator('.admin-organization-member-actions button')).toHaveText([checkLabel]);
      await name('unknown_failure').click();
      const invitation = dialog.locator('[data-card-unbound-invitation]');
      const verifyInvitation = async () => {
        await expect(dialog.getByText('Не удалось подтвердить, к какой оценке относится отправка', { exact: true })).toBeVisible();
        await expect(invitation.locator('dt')).toHaveText(['Отправка', 'Ссылка', 'Регистрация']);
        await expect(invitation.locator('dd')).toHaveText([
          'Письмо принято почтовым сервисом', 'Ссылка использована', 'Ожидается',
        ]);
        await expect(dialog.getByRole('button', { name: 'Обновить сведения', exact: true, includeHidden: true })).toHaveCount(0);
        expect(receiptRequests).toHaveLength(0);
      };
      await verifyInvitation();
      const read = page.waitForResponse(requestIsRead);
      await dialog.getByRole('button', { name: checkLabel }).click();
      const reply = await read;
      expect(reply.status()).toBe(200);
      const member = (await reply.json()).items.find((item) => item.id === id)
        .members.find((item) => item.user_id === fixture.members.unknown_failure);
      expect(member).toMatchObject({
        invitation_id: fixture.invitations.unknown_failure.id,
        invitation_operation_id: fixture.invitations.unknown_failure.operation,
        invitation_delivery_status: 'accepted', invitation_link_status: 'used', registration_status: 'pending',
      });
      expect(member.invitation_assignment_ref || '').toBe('');
      await expect(feedback).toHaveText('Состояние обновлено.');
      await verifyInvitation();
      await page.keyboard.press('Escape');
      await expect(name('unknown_failure')).toBeFocused();
    });

    await test.step('Потеря ответа GET и повтор по тому же назначению', async () => {
      await page.route(listUrl, async (route) => {
        const confirmed = await route.fetch();
        expect(confirmed.status()).toBe(200);
        await route.abort('failed');
      }, { times: 1 });
      await action('first_failed').click();
      await expect(feedback).toContainText('Не удалось обновить состояние.');
      await expect(caseDetails).toBeHidden();
      await expect(dialog.locator('[data-card-description]')).toHaveText('Требуется проверка подготовки оценки.');
      await expect(page.locator('[data-organizations-stale]')).toBeVisible();
      const successful = page.waitForResponse(requestIsRead);
      await dialog.getByRole('button', { name: checkLabel }).click();
      const body = await (await successful).json();
      expect(project(body, 'first_failed')).toMatchObject({ assignment_id: fixture.assignments.first_failed,
        assessment_id: fixture.assessments.first_failed, program_definition_id: fixture.program_id,
        code: 'preparation_failed' });
      await expect(feedback).toHaveText('Состояние обновлено.');
      await expect(page.locator('[data-organizations-stale]')).toHaveCount(0);
      const prior = fixture.invitations.first_failed;
      const priorInvitation = dialog.locator('.admin-invitation-details');
      await priorInvitation.getByText('Сведения о приглашении', { exact: true }).click();
      const receiptRead = page.waitForResponse((response) =>
        new URL(response.url()).pathname.endsWith('/personal-invitations/operations/' + prior.operation));
      await priorInvitation.getByRole('button', { name: 'Обновить сведения' }).click();
      const receipt = await receiptRead;
      expect(receipt.status()).toBe(200);
      expect(receipt.request().method()).toBe('GET');
      expect(new URL(receipt.url()).searchParams.get('assignment_ref')).toBe(prior.ref);
      expect(new URL(receipt.url()).searchParams.get('email')).toBe(prior.email);
      expect(receiptRequests).toHaveLength(1);
      expect((await receipt.json()).items).toEqual([expect.objectContaining({
        invitation_id: prior.id, operation_id: prior.operation, email: prior.email,
      })]);
      await dialog.locator('[data-card-cancel-assignment]').click();
      await expect(page.getByRole('dialog', { name: 'Отменить назначение?' })).toContainText('Сбой до старта');
      await page.keyboard.press('Escape');
      await expect(dialog.locator('[data-card-cancel-assignment]')).toBeFocused();
      await page.keyboard.press('Escape');
      await expect(action('first_failed')).toBeFocused();
    });

    await test.step('Уход в другую организацию во время чтения', async () => {
      const captured = deferred();
      const release = deferred();
      await page.route(listUrl, async (route) => {
        const response = await route.fetch();
        captured.resolve();
        await release.promise;
        await route.fulfill({ response });
      }, { times: 1 });
      try {
        await action('stale').click();
        await captured.promise;
        await page.keyboard.press('Escape');
        const picker = page.locator('#admin-organization-select');
        await picker.selectOption(String(fixture.peer_org));
        await expect(page.locator(`[data-organization-id="${fixture.peer_org}"]`)).toBeVisible();
        const previousStatus = await status().textContent();
        const completed = page.waitForResponse(requestIsRead);
        release.resolve();
        await (await completed).finished();
        await expect(picker).toHaveValue(String(fixture.peer_org));
        await expect(dialog).toHaveCount(0);
        await expect(status()).toHaveText(previousStatus);
        await picker.selectOption(String(id));
        await expect(stage('stale')).toHaveText(statuses.stale);
      } finally {
        release.resolve();
      }
      expect(writes).toEqual([]);
      expect(readback()).toEqual(original);
    });

    const subjectDialog = (tab = page) => tab.getByRole('dialog', { name: 'Отменить назначение?' });
    const confirm = (tab = page) => subjectDialog(tab).getByRole('button', { name: 'Отменить назначение', exact: true });
    const cancelUrl = (key) => `${listUrl}/${id}/assessment-assignments/${fixture.assignments[key]}/cancel`;
    await test.step('Потеря ответа POST отмены и новое поколение во время старого чтения', async () => {
      const second = await context.newPage();
      const release = deferred();
      try {
        await open(second);
        await name('unknown_failure').click();
        await expect(dialog.locator('[data-card-last-stage]')).toBeHidden();
        const captured = deferred();
        await page.route(listUrl, async (route) => {
          captured.resolve();
          await release.promise;
          await route.continue();
        }, { times: 1 });
        await dialog.getByRole('button', { name: checkLabel }).click();
        await captured.promise;
        const url = cancelUrl('unknown_failure');
        await second.route(url, async (route) => {
          const response = await route.fetch();
          expect(response.status()).toBe(200);
          expect(await response.json()).toMatchObject({ assignment_id: fixture.assignments.unknown_failure,
            recipient_user_id: fixture.members.unknown_failure, organization_id: id, status: 'revoked' });
          await route.abort('failed');
        }, { times: 1 });
        await name('unknown_failure', second).click();
        await second.locator('[data-card-cancel-assignment]').click();
        await confirm(second).click();
        await expect(status(second)).toHaveText('Отмена подтверждена чтением после потери ответа команды.');
        const reassigned = await second.request.post(`${listUrl}/${id}/assessment-assignments`, { data: {
          user_ids: [fixture.members.unknown_failure], assignment_ref: fixture.ref,
          program_definition_id: fixture.program_id,
          role_profile_version_id: fixture.role, operation_id: randomUUID(),
        } });
        expect(reassigned.status()).toBe(200);
        const newId = (await reassigned.json()).items[0].assignment_id;
        expect(newId).not.toBe(fixture.assignments.unknown_failure);
        const updated = page.waitForResponse(requestIsRead);
        release.resolve();
        const current = project(await (await updated).json(), 'unknown_failure');
        expect(current).toMatchObject({ assignment_id: newId, code: 'assigned', runtime_kind: 'assessment' });
        expect(current.assessment_id).toBeTruthy();
        expect(current.assessment_id).not.toBe(fixture.assessments.unknown_failure);
        await expect(feedback).toHaveText('Назначение изменилось. Откройте карточку заново.');
        await expect(dialog.locator('[data-card-incident]')).toBeHidden();
        await expect(dialog.locator('[data-card-cancel-assignment]')).toBeHidden();
        await page.keyboard.press('Escape');
        await expect(stage('unknown_failure')).toHaveText(current.label);
      } finally {
        release.resolve();
        await second.close();
      }
      expect(writes).toEqual([]);
    });

    await test.step('Сервер отклоняет отмену после старта с кодом 409', async () => {
      await name('first_failed').click();
      await dialog.locator('[data-card-cancel-assignment]').click();
      expect(writes).toEqual([]);
      input('cabinet-race-start');
      const conflict = page.waitForResponse((response) => response.url() === cancelUrl('first_failed'));
      await confirm().click();
      const response = await conflict;
      expect(response.status()).toBe(409);
      expect(await response.json()).toEqual({ detail: 'ASSIGNMENT_ALREADY_STARTED' });
      await expect(stage('first_failed')).toHaveText('Оценка выполняется');
      await expect(status()).toContainText('больше не может быть отменено');
      await name('first_failed').click();
      await expect(dialog.locator('[data-card-cancel-assignment]')).toBeHidden();
      await page.keyboard.press('Escape');
      expect(writes).toEqual(['POST']);
      expect(readback().cancellations).toEqual([{ assignment_id: fixture.assignments.unknown_failure, count: 1 }]);
    });

    await test.step('Assessment с неподтверждённым завершением скрывает отмену в строке и карточке', async () => {
      const rowCancel = row('running').locator('[data-action="cancel-member-assignment"]');
      const cardCancel = dialog.locator('[data-card-cancel-assignment]');
      await expect(rowCancel).toHaveCount(1);
      await name('assessment_failed').click();
      await expect(cardCancel).toBeVisible();
      await page.keyboard.press('Escape');

      input('cabinet-unconfirmed-closure');
      await open(page);
      const projection = await (await page.request.get(listUrl)).json();
      expect(project(projection, 'running')).toMatchObject({
        assignment_id: fixture.assignments.running, runtime_kind: 'assessment', assessment_id: null,
        code: 'unknown', can_cancel: false,
      });
      expect(project(projection, 'assessment_failed')).toMatchObject({
        assignment_id: fixture.assignments.assessment_failed, runtime_kind: 'assessment', assessment_id: null,
        code: 'unknown', can_cancel: false,
      });
      await expect(rowCancel).toHaveCount(0);
      await name('assessment_failed').click();
      await expect(cardCancel).toBeHidden();
      await page.keyboard.press('Escape');
      expect(writes).toEqual(['POST']);
    });

    expect(errors).toEqual([]);
    await info.attach('viewports', { body: JSON.stringify({ catalogCases: fixture.catalog_case_count, geometry }),
      contentType: 'application/json' });
  } finally {
    if (server?.exitCode === null) {
      const ended = once(server, 'exit');
      server.kill('SIGTERM');
      await ended;
    }
    cli('destroy');
  }
});
