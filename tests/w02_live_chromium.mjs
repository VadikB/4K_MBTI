import { chromium, expect } from '@playwright/test';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const input = JSON.parse(readFileSync(0, 'utf8'));
const origin = new URL(input.origin);
if (origin.hostname !== '127.0.0.1' || origin.protocol !== 'http:') throw new Error('Требуется loopback HTTP');

const browser = await chromium.launch();
const waitOptions = { timeout: 15000 };

async function enterOnboarding() {
  const context = await browser.newContext({ locale: 'ru-RU', viewport: { width: 390, height: 844 },
    serviceWorkers: 'block' });
  await context.addCookies([{ name: input.cookieName, value: input.session, url: input.origin, httpOnly: true }]);
  await context.route('**/*', route => new URL(route.request().url()).origin === origin.origin
    ? route.continue() : route.abort());
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const restored = page.waitForResponse(response => response.request().method() === 'GET' &&
    new URL(response.url()).pathname === '/users/session/restore');
  await page.goto(`${origin.origin}/?screen=onboarding`);
  expect((await restored).status()).toBe(200);
  return { page, button: page.locator('#onboarding-next'), title: page.locator('#onboarding-title'),
    summary: page.locator('#feature-list .onboarding-summary-answer') };
}

try {
  let { page, button, title, summary } = await enterOnboarding();
  const steps = [];
  const answersPath = `/users/${input.participant}/acquaintance/answers`;
  const runtime = `/users/assessment/${input.assessment}/runtime`;
  const responseFor = (method, pathname, kind) => page.waitForResponse(response => {
    const request = response.request();
    return request.method() === method && new URL(response.url()).pathname === pathname &&
      (kind === undefined || request.postDataJSON().kind === kind);
  });
  await expect(title).toContainText('Рады знакомству', waitOptions);
  await button.click();
  await expect(page.locator('#onboarding-panel')).toContainText(input.position, waitOptions);
  const consent = responseFor('POST', `/users/${input.participant}/acquaintance/consent`);
  await button.click();
  expect((await consent).status()).toBe(200);
  for (const value of input.original) {
    await page.locator('.onboarding-answer').fill(value);
    const saving = responseFor('PUT', answersPath);
    await button.click();
    expect((await saving).status()).toBe(200);
  }
  await expect(title).toHaveText('Всё верно?', waitOptions);
  await expect(summary).toHaveText(input.original);
  await expect(page.locator('#onboarding-panel input[type=checkbox]')).toHaveCount(0);
  steps.push('consent_and_three_saved_answers');

  await page.locator('#onboarding-edit-answers').click();
  const dialog = page.locator('#onboarding-dialog');
  await dialog.locator('#onboarding-edit-1').fill(input.edited);
  let releaseEdit;
  const holdEdit = new Promise(resolve => { releaseEdit = resolve; });
  await page.route(`**${answersPath}`, async route => {
    const response = await route.fetch();
    await holdEdit;
    await route.fulfill({ response });
  }, { times: 1 });
  const editResponse = responseFor('PUT', answersPath);
  try {
    await dialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
    await expect(dialog.getByRole('status')).toContainText('Сохраняем ответы');
    await expect(dialog.getByRole('button', { name: 'Сохранить', exact: true })).toBeDisabled();
  } finally {
    releaseEdit();
  }
  const edited = await editResponse;
  expect(edited.status()).toBe(200);
  const { answers_revision: revision } = await edited.json();
  expect(revision).toBeTruthy();
  await expect(dialog).toBeHidden();
  await page.context().close();
  ({ page, button, title, summary } = await enterOnboarding());
  await expect(title).toHaveText('Всё верно?', waitOptions);
  await expect(summary).toHaveText([input.original[0], input.edited, input.original[2]]);
  steps.push('delayed_edit_receipt_and_reentry');

  const confirm = async (expectedStatus) => {
    const pending = responseFor('PUT', answersPath);
    await expect(button).toHaveText('Подтвердить');
    await button.click();
    const response = await pending;
    expect(response.status()).toBe(expectedStatus);
    expect(response.request().postDataJSON()).toMatchObject({ confirm: true, expected_answers_revision: revision });
  };
  await confirm(409);
  await expect(title).toHaveText('Всё верно?');
  writeFileSync(join(input.control, 'check-rollback'), '');
  await expect.poll(() => existsSync(join(input.control, 'rollback-verified')), waitOptions).toBe(true);
  await confirm(200);
  await expect(title).toHaveText('Что такое 4К', waitOptions);
  await button.click();
  await expect(title).toHaveText('Как будет проходить оценка', waitOptions);
  await button.click();
  await expect(button).toHaveText('Перейти к оценке', waitOptions);
  steps.push('explicit_confirmation_after_rollback');

  const preparation = responseFor('POST', runtime + '/prepare');
  await button.click();
  expect((await preparation).status()).toBe(200);
  await expect.poll(() => new URL(page.url()).searchParams.get('assessment_id')).toBe(input.assessment);
  const panel = page.locator('#assessment-run-panel');
  await expect(panel).toContainText('Первая ситуация пока недоступна', { timeout: 25000 });
  const writes = [];
  const observeWrite = (request) => {
    const pathname = new URL(request.url()).pathname;
    if ((pathname === runtime || pathname.startsWith(runtime + '/')) && request.method() !== 'GET') {
      writes.push(request.method());
    }
  };
  page.on('request', observeWrite);
  const checked = responseFor('GET', runtime);
  await panel.getByRole('button', { name: 'Проверить готовность', exact: true }).click();
  const checkedResponse = await checked;
  expect(checkedResponse.status()).toBe(200);
  const failed = await checkedResponse.json();
  expect(failed).toMatchObject({ assessment_id: input.assessment, assignment_id: input.assignment,
    elapsed_seconds: 0, current_situation: { state: 'failed', materials: [], reply_to: null } });
  expect(JSON.stringify(failed)).not.toContain('AS_REVIEW_PROVIDER_FAILED');
  await expect(panel).toContainText('Первая ситуация пока недоступна');
  await expect(panel).not.toContainText('AS_REVIEW_PROVIDER_FAILED');
  await expect(panel.getByRole('timer')).toHaveCount(0);
  expect(writes).toEqual([]);
  page.off('request', observeWrite);
  steps.push('readiness_read_after_http_400');

  expect(failed.retry_target).toBeNull();
  await expect(panel.getByRole('button', { name: 'Повторить подготовку', exact: true })).toHaveCount(0);
  writeFileSync(join(input.control, 'review-format-fixed'), 'fixed');
  const checkedAfterFix = responseFor('GET', runtime);
  await panel.getByRole('button', { name: 'Проверить готовность', exact: true }).click();
  const correctedResponse = await checkedAfterFix;
  expect(correctedResponse.status()).toBe(200);
  const corrected = await correctedResponse.json();
  expect(corrected.retry_target).toMatchObject({ situation_id: failed.current_situation.situation_id });
  steps.push('unchanged_review_blocked_until_fix');

  const command = async (label, kind) => {
    const pending = responseFor('POST', runtime + '/commands', kind);
    await panel.getByRole('button', { name: label, exact: true }).click();
    const response = await pending;
    expect(response.status()).toBe(200);
    const view = await response.json();
    expect(view).toMatchObject({ assessment_id: input.assessment, assignment_id: input.assignment });
    return view;
  };
  const retry = await command('Повторить подготовку', 'retry');
  expect(retry.recovery_receipt.work_id).toBe(corrected.retry_target.work_id);
  const opening = panel.getByRole('button', { name: 'Открыть ситуацию 1', exact: true });
  await expect(opening).toBeVisible({ timeout: 25000 });
  await expect(panel.getByRole('timer')).toHaveCount(0);
  const opened = await command('Открыть ситуацию 1', 'start');
  expect(opened).toMatchObject({ state: 'active', position: 0,
    current_situation: { situation_id: failed.current_situation.situation_id } });
  steps.push('explicit_retry_and_open');
  await panel.getByRole('textbox', { name: 'Ваш ответ' }).fill('Проверю сроки и сообщу предложение с оговоркой.');
  const submitted = await command('Сдать итог ситуации', 'submit');
  expect(submitted).toMatchObject({ state: 'between', position: 1, accepted_answers: 1 });
  await expect(panel.getByRole('button', { name: 'Открыть ситуацию 2', exact: true })).toBeVisible({ timeout: 25000 });
  steps.push('first_submission_and_second_ready');
  writeFileSync(input.outcome, JSON.stringify({ browser: 'chromium', steps, elapsed_before_open: failed.elapsed_seconds }));
} finally {
  await browser.close();
}
