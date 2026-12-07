import { browserEvidence } from './fixtures/run-evidence.mjs';
import { test, expect } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

test('ADM28 real isolated backend: draft, publication, self-assignment and own journey', async ({ page }) => {
  test.setTimeout(150000);
  if (!process.env.STAND_ADMIN_URL) throw new Error('Explicit isolated STAND_ADMIN_URL required');
  const root = process.cwd();
  const python = process.env.BROWSER_PYTHON || path.join(root, '.venv/bin/python');
  const dir = browserEvidence(test.info(), 'adm28');
  fs.mkdirSync(dir, { recursive: true });
  const statePath = path.join(dir, 'state.json');
  const cli = (action) => {
    const result = spawnSync(python, ['scripts/test_stand.py', action, '--state', statePath, '--port', '18844', '--gateway', '1'], { encoding: 'utf8' });
    if (result.status !== 0) throw new Error(action + ': ' + result.stderr);
  };
  let server;
  cli('create');
  try {
    cli('bootstrap');
    cli('seed');
    const fixture = spawnSync(python, ['scripts/adm28_browser_fixture.py', '--state', statePath], { encoding: 'utf8' });
    if (fixture.status !== 0) throw new Error(fixture.stderr);
    const state = JSON.parse(fs.readFileSync(statePath, 'utf8'));
    const fd = fs.openSync(path.join(dir, 'server.log'), 'a');
    server = spawn(python, ['scripts/test_stand.py', 'serve', '--state', statePath], { stdio: ['ignore', fd, fd] });
    fs.closeSync(fd);
    const base = 'http://127.0.0.1:18844';
    await expect.poll(async () => { try { return (await fetch(base + '/health/ready')).status; } catch { return 0; } }, { timeout: 30000 }).toBe(200);
    let starts = 0;
    page.on('request', (request) => {
      if (request.method() === 'POST' && /\/(?:assessment|cycles)\/start/.test(request.url())) starts += 1;
    });
    await page.goto(base);
    await page.locator('#email-input').fill('admin@example.test');
    await page.locator('#request-magic-link-button').click();
    await page.locator('#magic-token-input').fill(state.password);
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#admin-organizations-panel')).toBeVisible();
    const summary = page.locator('.org-admin-account-menu summary');
    await summary.click();
    await expect(page.getByRole('button', { name: 'К сводке', exact: true })).toHaveCount(0);
    await page.goto(base + '/?screen=admin');
    await expect(page.locator('#admin-panel')).toBeVisible();
    await expect(page.locator('#admin-metrics-grid .admin-metric-card')).toHaveCount(2);
    await expect(page.locator('#admin-insights-grid')).toHaveCount(0);
    await page.locator('#admin-summary-organizations-button').click();
    await expect(page.locator('#admin-organizations-panel')).toBeVisible();
    const card = page.locator('.admin-organization-card');
    const organizationId = await card.getAttribute('data-organization-id');
    await expect(card.locator('.admin-organization-head')).toContainText('ADM28 synthetic Specialist pilot');
    const reason = card.locator('.admin-member-action-help').first();
    await reason.locator('summary').click();
    await expect(reason).toContainText('Анкета для выбранной оценки не подтверждена');
    await expect(card.locator('form[data-action="assign-member-assessment"]')).toHaveCount(0);
    await reason.getByRole('button', { name: 'Открыть данные организации' }).click();
    await expect(card.locator('.admin-data-readiness')).toContainText('Специалист / эксперт');
    await expect(card.locator('.admin-data-readiness')).not.toContainText('ADM28 isolated');
    const form = card.locator('form[data-action="preview-early-data"]');
    await expect(form.locator('[name="assignment_ref"]')).toHaveAttribute('type', 'hidden');
    await expect(form.locator('[name="assignment_ref"]')).toHaveValue('ADM28 isolated');
    const values = { source_author: 'Синтетический заказчик',
      organization_name: 'Синтетическая организация ADM28', organization_type: 'Компания', industry: 'ИТ',
      activity_description: 'Синтетическая проверка', purpose: 'Синтетическая цель', results_usage: 'Для развития',
      organizer: 'Синтетический HR',
      case_reality_level: 'Близко к реальной работе', organization_name_usage_rules: 'Можно использовать настоящее название' };
    const questionnaireUrl = `${base}/users/admin/organizations/${organizationId}/questionnaire`;
    const confirm = form.getByRole('button', { name: 'Подтвердить сведения', exact: true });
    await test.step('Сохранить пустые и частичные сведения без публикации имени', async () => {
      const saveDraft = async () => {
        const pending = page.waitForResponse((response) =>
          response.request().method() === 'POST' && response.url() === questionnaireUrl + '/preview');
        await confirm.click();
        const response = await pending;
        expect(response.status()).toBe(201);
        const draft = await response.json();
        expect(draft.effective_confirmed).toBeNull();
        await expect(form.locator('[data-organization-confirmed]')).toBeHidden();
        await expect(confirm).toBeEnabled();
        return draft;
      };
      const empty = await saveDraft();
      expect(empty.answers_json.C01.name).toBe(values.organization_name);
      const rejectedName = values.organization_name + ' · черновик';
      await form.locator('[name="organization_name"]').fill(rejectedName);
      for (const name of ['organization_type', 'industry', 'activity_description']) {
        await form.locator(`[name="${name}"]`).fill(values[name]);
      }
      const partial = await saveDraft();
      expect(partial.answers_json.C01.name).toBe(rejectedName);
      const revisionUrl = `${questionnaireUrl}/${partial.id}`;
      expect((await page.request.post(revisionUrl + '/confirm', { data: {} })).status()).toBe(409);
      const readback = await page.request.get(revisionUrl);
      expect(readback.status()).toBe(200);
      expect((await readback.json()).organization_name_current).toBe(values.organization_name);
    });
    for (const [name, value] of Object.entries(values)) {
      if (!['source_author', 'organizer'].includes(name)) {
        const field = form.locator(`[name="${name}"]`);
        if (['case_reality_level', 'organization_name_usage_rules'].includes(name)) await field.selectOption(value);
        else await field.fill(value);
      }
    }
    const previewResponse = page.waitForResponse((response) =>
      response.request().method() === 'POST' && response.url().endsWith('/questionnaire/preview'));
    const confirmationResponse = page.waitForResponse((response) =>
      response.request().method() === 'POST' && response.url().endsWith('/confirm'));
    await confirm.focus();
    await confirm.press('Enter');
    const previewReply = await previewResponse;
    expect(previewReply.status()).toBe(201);
    const { id: revisionId, expected_organization_name } = await previewReply.json();
    expect(expected_organization_name).toBe(values.organization_name);
    const confirmationReply = await confirmationResponse;
    expect(confirmationReply.status()).toBe(200);
    expect(confirmationReply.url()).toMatch(new RegExp('/questionnaire/' + revisionId + '/confirm$'));
    await expect(form.locator('[data-organization-confirmed]')).toBeVisible();
    await expect(confirm).toHaveCount(0);
    const savedResponse = await page.request.get(`${base}/users/admin/organizations/${organizationId}/questionnaire/${revisionId}`);
    expect(savedResponse.status()).toBe(200);
    const saved = await savedResponse.json();
    expect(saved.status).toBe('confirmed');
    expect(saved.recipient_user_ids).toBeUndefined();
    expect(saved.recipient_mapping).toBeUndefined();
    // Legacy payload is accepted but cannot change the current membership rule.
    expect((await page.request.post(`${base}/users/admin/organizations/${organizationId}/questionnaire/${revisionId}/confirm`, {
      data: { recipients: ['participant', 'organization_admin'], recipient_user_ids: [] },
    })).status()).toBe(200);
    expect((await page.request.post(`${base}/users/admin/organizations/${organizationId}/questionnaire/${revisionId}/confirm`, {
      data: { recipients: ['participant'], recipient_user_ids: [] },
    })).status()).toBe(200);
    await page.reload();
    await expect(form.locator('[name="source_author"]')).toHaveCount(0);
    await expect(form.locator('[name="purpose"]')).toHaveValue(values.purpose);
    await expect(form.locator('[data-organization-confirmed]')).toBeVisible();
    const readiness = card.locator('.admin-data-readiness');
    const readinessSummary = readiness.locator('summary');
    const questionnaireStatus = readiness.locator('dt:text-is("Анкета") + dd');
    await expect(readinessSummary).toHaveText(/^Готовность оценки · /);
    await expect(questionnaireStatus).toBeHidden();
    await readinessSummary.press('Enter');
    await expect(questionnaireStatus).toBeVisible();
    await expect(questionnaireStatus).toHaveText('подтверждена');
    await readinessSummary.press('Enter');
    await expect(questionnaireStatus).toBeHidden();
    await form.locator('[name="purpose"]').fill('Правка после подтверждения');
    await expect(confirm).toBeVisible();
    await expect(form.locator('[data-previous-organization-revision]')).toBeVisible();
    await form.locator('[name="purpose"]').fill(values.purpose);
    await expect(form.locator('[data-organization-confirmed]')).toBeVisible();
    await card.getByRole('button', { name: 'Участники оценки', exact: true }).click();
    await card.locator('input[name="invitation_email"]').evaluateAll((fields) => fields.forEach((field) => {
      field.checked = true;
      field.dispatchEvent(new Event('change', { bubbles: true }));
    }));
    await card.locator('form[data-action="assign-member-assessment"]').getByRole('button', { name: 'Назначить оценку', exact: true }).click();
    await expect(card.locator('[data-operation-status]')).toContainText('Синтетический admin: оценка назначена');
    await expect(card.locator('[data-operation-status]')).toContainText('Синтетический member: оценка назначена');
    await expect(card.locator('.admin-organization-member')).toHaveCount(2);
    await expect(card.locator('.admin-organization-member').first().locator('.admin-organization-current-stage')).toHaveText('Оценка назначена');
    const revisions = await (await page.request.get(`${base}/users/admin/organizations/${organizationId}/questionnaire`)).json();
    expect(revisions.items[0].readiness.roles.total).toBe(2);
    expect(revisions.items[0].readiness.roles.status).toBe('incomplete');
    expect(revisions.items[0].readiness.preparation.status).toBe('idle');
    const add = card.locator('form[data-action="add-member"]');
    await add.locator('[name="email"]').fill('added@example.test');
    await add.locator('[name="full_name"]').fill('Синтетический новый участник');
    await add.locator('[name="role_description"]').fill('Синтетический специалист');
    await add.getByRole('button', { name: 'Добавить', exact: true }).click();
    await expect(add.locator('[data-operation-status]')).toContainText('Участник привязан');
    await card.locator('.admin-people-import summary').click();
    const imported = card.locator('form[data-action="import-members"]');
    await imported.locator('[name="csv"]').setInputFiles({ name: 'synthetic.csv', mimeType: 'text/csv',
      buffer: Buffer.from('email,full_name,role_description,job_instructions\nimported@example.test,Синтетический импорт,Специалист,Проверять примеры\n') });
    await imported.getByRole('button', { name: 'Загрузить', exact: true }).click();
    await expect(imported.getByRole('status')).toContainText('Импортировано: 1');
    await card.locator('input[name="invitation_email"]').evaluateAll((fields) => fields.forEach((field) => { field.checked = false; }));
    await card.locator('input[name="invitation_email"][value="added@example.test"]').check();
    await card.getByRole('button', { name: 'Отправить приглашения', exact: true }).click();
    await expect(card.locator('.admin-invitation-common')).toContainText('Приглашения недоступны: сервис отправки не настроен');
    for (const width of [1440, 1280, 390, 320]) {
      await page.setViewportSize({ width, height: 936 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
      const bounds = await card.evaluate((element) => {
        const outer = element.getBoundingClientRect();
        return [...element.querySelectorAll('input, textarea, button')]
          .filter((control) => control.getClientRects().length && !control.closest('nav'))
          .filter((control) => { const rect = control.getBoundingClientRect(); return rect.left < outer.left - 1 || rect.right > outer.right + 1; })
          .map((control) => control.getAttribute('name') || control.textContent);
      });
      expect(bounds, `controls must fit the organization workspace at ${width}px`).toEqual([]);
      await page.screenshot({ path: path.join(dir, `management-${width}.png`), fullPage: true });
    }
    await page.setViewportSize({ width: 1440, height: 936 });
    await page.getByRole('button', { name: 'Моя оценка', exact: true }).click();
    await expect(page.locator('#onboarding-panel')).toBeVisible();
    await expect(page.locator('#admin-assessment-empty-panel')).toBeHidden();
    await expect(page.locator('#auth-panel')).toBeHidden();
    await page.reload();
    await expect(page.locator('#onboarding-panel')).toBeVisible();
    expect(starts).toBe(0);
    await page.getByRole('button', { name: 'Управление', exact: true }).click();
    await expect(page.locator('#admin-organizations-panel')).toBeVisible();
    const assignments = await (await page.request.get(`${base}/users/admin/organizations`)).json();
    expect(assignments.items[0].members.filter((member) => ['admin@example.test', 'colleague@example.test'].includes(member.email))
      .every((member) => member.assessment_assignments.includes('ADM28 isolated'))).toBe(true);
  } finally {
    if (server && server.exitCode === null) {
      const exited = new Promise((resolve) => server.once('exit', resolve));
      server.kill('SIGTERM');
      await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 5000))]);
      if (server.exitCode === null) { server.kill('SIGKILL'); await exited; }
    }
    cli('destroy');
  }
});
