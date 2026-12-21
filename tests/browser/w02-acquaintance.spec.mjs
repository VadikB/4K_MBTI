import { accountMenuButton, chooseAccountItem } from './helpers/account-menu.mjs';
import { browserEvidence, isolatedLog } from './fixtures/run-evidence.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';

let server, base;
const evidence = process.env.W02_EVIDENCE_DIR;
const schema = JSON.parse(await fs.readFile('assessment_definitions/questionnaires/participant_context/corporate/1.0/definition.json'));
const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
let resourceLog;
test.beforeAll(async ({}, info) => {
  resourceLog = isolatedLog(info, process.env.W02_RESOURCE_LOG);
  server = http.createServer(async (request, response) => {
    try {
      const pathname = new URL(request.url, 'http://127.0.0.1').pathname;
      const file = path.join(process.cwd(), pathname === '/' ? 'web/index.html' : pathname);
      response.setHeader('Content-Type', ({ '.css': 'text/css', '.html': 'text/html', '.js': 'application/javascript', '.woff': 'font/woff', '.svg': 'image/svg+xml' })[path.extname(file)] || 'application/octet-stream');
      response.end(await fs.readFile(file));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  base = `http://127.0.0.1:${server.address().port}`;
  if (resourceLog) await fs.appendFile(resourceLog, JSON.stringify({ event: 'start', owner: 'P4K-W02-01', pid: process.pid, port: server.address().port, db: null }) + '\n');
});
test.afterAll(async () => {
  if (!server?.listening) return;
  const port = server.address().port;
  await new Promise((resolve) => server.close(resolve));
  if (resourceLog) await fs.appendFile(resourceLog, JSON.stringify({ event: 'stop', pid: process.pid, port, listening: server.listening }) + '\n');
});
async function fixture(page) {
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Синтетический Участник' };
  const model = {
    readiness: { status: 'ready', organization_id: 10, organization_name: 'Синтетическая организация', assignment_ref: 'w02-owned', questionnaire_revision_id: 41,
      briefing: { organizer: 'Синтетическая организация', purpose: 'Цель из назначенного briefing', results_usage: 'Использование из назначенного briefing',
        result_recipients: 'Свой готовый отчёт видит участник. Готовые отчёты организации видят её действующие администраторы.',
        question_schema: { variant: schema.variant, version: schema.version, questions: schema.questions }, questions: schema.questions.map((q) => q.text),
        provided_participant_fields: [{ key: 'full_name', label: 'ФИО', value: user.full_name }, { key: 'position', label: 'Должность', value: null }, { key: 'role', label: 'Роль в оценке', value: 'Специалист из назначения' }],
        consent_text: 'Действующий серверный текст согласия, версия 7.', consent_version: 7 } },
    assigned_timing: { status: 'resolved', calendar_window_seconds: 172800, return_policy_snapshot: { resume_mode: 'replace_assessment_situation' } },
    assignment_id: 91, state: { answers_json: {}, answers_revision: 'a'.repeat(64) }, mandatory_complete: false,
    onboarding: { status: 'not_started', current_step: 0 }, late_readiness: { status: 'waiting_for_assessment_data' },
    competency_explanation: { status: 'ready', items: ['Коммуникация', 'Командная работа', 'Креативность', 'Критическое мышление'].map((name) => ({ name, definition: 'Синтетическое назначенное определение' })) },
  };
  const writes = [], unexpected = [];
  let failSave = false, failIssue = false;
  await page.route('**/users/**', async (route) => {
    const req = route.request(), pathname = new URL(req.url()).pathname;
    if (req.method() !== 'GET') writes.push({ path: pathname, body: req.postDataJSON() });
    if (pathname === '/users/session/restore') return json(route, { authenticated: true, user, is_admin: false, dashboard: {} });
    if (pathname === '/users/8/session-bootstrap') return json(route, { user, is_admin: false, dashboard: {} });
    if (pathname === '/users/8/journey-state') return json(route, { next_action: 'show_onboarding', can_open_dashboard: true,
      profile: { status: 'complete' }, onboarding: model.onboarding, assessment: { status: 'not_started' }, acquaintance: model });
    if (pathname === '/users/8/acquaintance' || pathname === '/users/8/acquaintance/resolve-profile') return json(route, model);
    if (pathname === '/users/8/onboarding') { model.onboarding = req.postDataJSON(); return json(route, model.onboarding); }
    if (pathname === '/users/8/acquaintance/consent') {
      expect(req.postDataJSON()).toEqual({ version: 7 });
      model.state.consent_accepted_at = 'synthetic'; model.state.consent_version = 7; return json(route, model.state);
    }
    if (pathname === '/users/8/acquaintance/answers') {
      if (failSave) { failSave = false; return json(route, { detail: 'controlled save failure' }, 503); }
      const body = req.postDataJSON();
      Object.assign(model.state.answers_json, body.answers);
      if (body.confirm) { model.mandatory_complete = true; model.state.answers_confirmed_at = 'synthetic'; }
      return json(route, model.state);
    }
    if (pathname.startsWith('/users/8/acquaintance/issues/operations/')) return json(route, {detail: 'ISSUE_OPERATION_NOT_FOUND'}, 404);
    if (pathname === '/users/8/acquaintance/issues') {
      if (failIssue) { failIssue = false; return route.abort('failed'); }
      return json(route, { id: 42, status: 'new', ...req.postDataJSON(), created_at: '2026-11-14T12:00:00Z' }, 201);
    }
    if (pathname === '/users/version') return json(route, { version: 'w02-controlled' });
    unexpected.push(`${req.method()} ${pathname}`); return json(route, {}, 404);
  });
  return { model, writes, unexpected, failSave: () => { failSave = true; }, failIssue: () => { failIssue = true; } };
}
const next = (page) => page.locator('#onboarding-next');
const dialog = (page) => page.locator('#onboarding-dialog');
async function specialistFixture(page, version = '2.4.1') {
  const run = await fixture(page);
  const { model } = run;
  model.readiness.assignment_id = model.assignment_id;
  model.readiness.assignment_ref = 'specialist-pilot';
  model.readiness.briefing.provided_participant_fields.find(f => f.key === 'position').value = 'Специалист';
  model.state = { consent_accepted_at: 'synthetic', consent_version: 7,
    assignment_id: model.assignment_id, answers_revision: 'a'.repeat(64), profile_revision: 'c'.repeat(64),
    answers_json: { answer_1: 'Подготовка заявок', answer_2: 'Сверяю сроки', answer_3: 'Согласую с командой' } };
  model.assigned_assessment = { assessment_id: 'written', assignment_id: model.assignment_id, status: 'awaiting_profile',
    program: { code: 'specialist_pilot', version }, execution_contract: 'one_reply_v1',
    timing: { time_budget_seconds: 7200, calendar_window_seconds: 259200 }, planned_total: 8 };
  await page.route('**/users/8/acquaintance/resolve-profile', route => {
    model.assigned_assessment.status = 'planned';
    model.assigned_assessment.route = ['01', '02', '03', '04', '05', '06', '07', '09']
      .map(id => ({ id: 'CASE.SPEC.' + id, version: '1' }));
    return json(route, model);
  });
  await page.goto(base);
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  return run;
}

for (const [width, version] of [[1440, '2.4.1'], [320, '2.4.1'], [390, '2.4']]) {
  test(`W02 Specialist ${version} confirms only three editable answers at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 844 });
    const run = await specialistFixture(page, version);
    const summary = page.locator('#feature-list .onboarding-summary-answer');
    const requests = () => run.writes.filter(command => command.path.endsWith('/answers')).map(command => command.body);
    const original = { ...run.model.state.answers_json };
    const previous = run.model.state.answers_revision;
    await expect(summary).toHaveText(Object.values(original));
    await expect(page.locator('#onboarding-panel input[type="checkbox"]')).toHaveCount(0);
    await expect(page.locator('#onboarding-panel')).not.toContainText(/входят в ваши полномочия|Отмечено|Я могу/);
    await expect(page.locator('#onboarding-actions button:visible')).toHaveText([
      'Подтвердить', 'Изменить мои ответы', 'Сообщить о неточности',
    ]);
    await expect(next(page)).toBeEnabled();
    await page.screenshot({ path: testInfo.outputPath(`W02-${version}-${width}.png`) });
    await page.locator('#onboarding-edit-answers').click();
    await expect(dialog(page).locator('textarea')).toHaveCount(3);
    const change = { answer_2: 'Самостоятельно проверяю даты, перенос согласует руководитель.' };
    await page.locator('#onboarding-edit-1').fill(change.answer_2);
    const revision = 'b'.repeat(64);
    run.model.state.answers_revision = revision;
    await dialog(page).getByRole('button', { name: 'Сохранить', exact: true }).click();
    const answers = { ...original, ...change };
    await expect(summary).toHaveText(Object.values(answers));
    expect(requests()).toEqual([{ answers: change, confirm: false, expected_answers_revision: previous }]);
    run.failSave();
    await next(page).click();
    await expect(page.locator('#onboarding-error')).toContainText('Не удалось подтвердить действие');
    await expect(summary).toHaveText(Object.values(answers));
    await next(page).click();
    await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
    const expected = { answers, confirm: true, expected_answers_revision: revision };
    expect(requests().slice(1)).toEqual([expected, expected]);
    await expect(page.locator('#onboarding-panel input[type="checkbox"]')).toHaveCount(0);
    expect(run.unexpected).toEqual([]);
  });
}

test('W02 Specialist waits for the saved edit and confirms only its new revision', async ({ page }, info) => {
  const run = await specialistFixture(page);
  const oldRevision = run.model.state.answers_revision;
  const newRevision = 'e'.repeat(64);
  const changed = 'Сверяю сроки. '.repeat(88) + 'Окончательное решение принимает руководитель. 🚀';
  expect(changed.length).toBeGreaterThan(1000);
  const receipts = [];
  const sent = Promise.withResolvers();
  const release = Promise.withResolvers();
  const elapsed = () => Math.round(performance.now());
  await page.route('**/users/8/acquaintance/answers', async (route) => {
    const command = route.request().postDataJSON();
    receipts.push({ event: 'request', confirm: command.confirm, revision: command.expected_answers_revision, at: elapsed() });
    if (!command.confirm) {
      expect(command.answers).toEqual({ answer_2: changed });
      sent.resolve();
      await release.promise;
      Object.assign(run.model.state.answers_json, command.answers);
      run.model.state.answers_revision = newRevision;
    } else {
      expect(command.answers).toEqual(run.model.state.answers_json);
      run.model.state.answers_confirmed_at = 'synthetic';
      run.model.mandatory_complete = true;
    }
    receipts.push({ event: 'response', status: 200, confirm: command.confirm, at: elapsed() });
    await json(route, run.model.state);
  });
  await page.locator('#onboarding-edit-answers').click();
  const form = dialog(page).locator('form');
  const save = form.getByRole('button', { name: 'Сохранить', exact: true });
  await form.locator('#onboarding-edit-1').fill(changed);
  await save.click();
  await sent.promise;
  try {
    await expect(form.getByRole('status')).toContainText('Сохраняем ответы');
    await expect(save).toBeDisabled();
    await form.evaluate(node => node.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
    await next(page).evaluate(node => node.click());
    expect(receipts.filter(item => item.event === 'request')).toHaveLength(1);
    receipts.push({ event: 'saving_visible', at: elapsed() });
  } finally {
    release.resolve();
  }
  await expect(dialog(page)).not.toBeVisible();
  await expect(page.locator('#feature-list .onboarding-summary-answer').nth(1)).toHaveText(changed);
  await expect(next(page)).toBeEnabled();
  receipts.push({ event: 'confirmation_available', at: elapsed() });
  await page.reload();
  await expect(page.locator('#feature-list .onboarding-summary-answer').nth(1)).toHaveText(changed);
  await next(page).click();
  await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
  expect(receipts.filter(item => item.event === 'request').map(item => [item.confirm, item.revision]))
    .toEqual([[false, oldRevision], [true, newRevision]]);
  await fs.writeFile(info.outputPath('w02-save-and-confirm.json'), JSON.stringify(receipts, null, 2));
});

test('W02 Specialist keeps a submitted edit when the response is lost before a reload', async ({ page }) => {
  const run = await specialistFixture(page);
  const changed = 'Сверяю сроки и предлагаю план. Изменения утверждает руководитель.';
  const open = () => page.locator('#onboarding-edit-answers').click();
  const field = () => dialog(page).locator('#onboarding-edit-1');
  const save = () => dialog(page).getByRole('button', { name: 'Сохранить', exact: true });
  await page.route('**/users/8/acquaintance/answers', route => route.abort('connectionreset'), { times: 1 });
  await open();
  await field().fill(changed);
  await save().click();
  await expect(dialog(page).getByRole('alert')).toBeVisible();
  await expect(save()).toBeEnabled();
  expect(run.model.state.answers_json.answer_2).not.toBe(changed);
  await page.reload();
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await open();
  await expect(field()).toHaveValue(changed);
  run.model.state.answers_revision = 'e'.repeat(64);
  await save().click();
  await expect(dialog(page)).not.toBeVisible();
  await expect(page.locator('#feature-list .onboarding-summary-answer').nth(1)).toHaveText(changed);
  expect(run.model.state.answers_json.answer_2).toBe(changed);
});

test('W02 Specialist reviews changed position before explicitly retrying confirmation', async ({ page }) => {
  const run = await specialistFixture(page);
  const answers = { ...run.model.state.answers_json };
  const expected = { answers, confirm: true, expected_answers_revision: run.model.state.answers_revision };
  await page.route('**/users/8/acquaintance/answers', async route => {
    expect(route.request().postDataJSON()).toEqual(expected);
    run.model.readiness.briefing.provided_participant_fields.find(f => f.key === 'position').value = 'Ведущий специалист';
    run.model.state.answers_revision = 'c'.repeat(64);
    return json(route, { detail: 'W02_ANSWERS_STALE' }, 409);
  }, { times: 1 });
  await next(page).click();
  await expect(page.locator('#onboarding-error')).toContainText('Должность изменилась');
  await expect(page.locator('#onboarding-panel')).toContainText('Ведущий специалист');
  await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(Object.values(answers));
  expect(run.model.mandatory_complete).toBe(false);
  await next(page).click();
  await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
  expect(run.writes.filter(w => w.path.endsWith('/answers')).map(w => w.body))
    .toEqual([{ ...expected, expected_answers_revision: run.model.state.answers_revision }]);
});

test('W02 Specialist does not carry an open edit into a new assignment', async ({ page }) => {
  const run = await specialistFixture(page);
  const { model } = run;
  await page.locator('#onboarding-edit-answers').click();
  await page.locator('#onboarding-edit-1').fill('Черновик предыдущей оценки');
  await page.route('**/users/8/acquaintance/answers', async route => {
    expect(route.request().postDataJSON().expected_answers_revision).toBe(model.state.answers_revision);
    model.assignment_id = model.readiness.assignment_id = model.assigned_assessment.assignment_id = 92;
    model.state = { assignment_id: 92, consent_accepted_at: 'synthetic', consent_version: 7,
      answers_json: {}, answers_revision: 'd'.repeat(64) };
    return json(route, { detail: 'W02_ANSWERS_STALE' }, 409);
  }, { times: 1 });
  await dialog(page).getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(dialog(page)).not.toBeVisible();
  await expect(page.locator('#onboarding-error')).toContainText('Назначение изменилось');
  await expect(page.locator('#onboarding-title')).toHaveText(schema.questions[0].text);
  await expect(page.locator('#onboarding-panel .onboarding-answer')).toHaveValue('');
  await expect(page.locator('#onboarding-panel')).not.toContainText(/Черновик предыдущей оценки|Подготовка заявок/);
  expect(run.writes.filter(w => w.path.endsWith('/answers'))).toHaveLength(0);
  expect(model.mandatory_complete).toBe(false);
});

test('W02 Specialist reloads a missing revision without sending or auto-confirming the answers', async ({ page }) => {
  const run = await specialistFixture(page);
  delete run.model.state.answers_revision;
  await page.reload();
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  const current = 'e'.repeat(64);
  run.model.state.answers_revision = current;
  await next(page).click();
  await expect(page.locator('#onboarding-error')).toContainText('Ответы изменились');
  const requests = () => run.writes.filter(command => command.path.endsWith('/answers'));
  expect(requests()).toHaveLength(0);
  await next(page).click();
  await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
  expect(requests()).toHaveLength(1);
  expect(requests()[0].body.expected_answers_revision).toBe(current);
});

test('W02 Specialist rejects an answer receipt from another assignment before preparing a plan', async ({ page }) => {
  const run = await specialistFixture(page);
  const { model } = run;
  await page.route('**/users/8/acquaintance/answers', route => json(route, {
    ...model.state, assignment_id: 93, answers_confirmed_at: 'synthetic', answers_revision: 'f'.repeat(64),
  }), { times: 1 });
  await next(page).click();
  await expect(page.locator('#onboarding-error')).toContainText('Ответы изменились');
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(Object.values(model.state.answers_json));
  expect(model.assigned_assessment.status).toBe('awaiting_profile');
  expect(model.mandatory_complete).toBe(false);
});

test('W02 Specialist rejects an answer receipt from a changed profile before preparing a plan', async ({ page }) => {
  const run = await specialistFixture(page);
  const { model } = run;
  await page.route('**/users/8/acquaintance/answers', route => json(route, {
    ...model.state, profile_revision: 'e'.repeat(64), answers_confirmed_at: 'synthetic', answers_revision: 'f'.repeat(64),
  }), { times: 1 });
  await next(page).click();
  await expect(page.locator('#onboarding-error')).toContainText('Ответы изменились');
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(Object.values(model.state.answers_json));
  expect(model.assigned_assessment.status).toBe('awaiting_profile');
  expect(model.mandatory_complete).toBe(false);
});

async function checkIssue(page, run, fail = false, screenshot = null) {
  const before = JSON.stringify(run.model);
  await page.getByRole('button', { name: 'Сообщить о неточности', exact: true }).click();
  await expect(dialog(page).getByLabel('Какие сведения нужно проверить?').locator('option')).toHaveText(['ФИО', 'Организация', 'Должность', 'Роль']);
  await dialog(page).getByLabel('Какие сведения нужно проверить?').selectOption('Роль');
  await dialog(page).getByLabel('Что нужно уточнить?').fill('Синтетическая неточность сведений');
  if (screenshot) await screenshot();
  if (fail) run.failIssue();
  await dialog(page).getByRole('button', { name: 'Отправить', exact: true }).click();
  if (fail) {
    await expect(dialog(page).getByRole('alert')).toBeVisible();
    await expect(dialog(page).getByLabel('Что нужно уточнить?')).toHaveValue('Синтетическая неточность сведений');
    await expect(dialog(page).getByRole('status')).toBeHidden();
    await dialog(page).getByRole('button', { name: 'Отправить', exact: true }).click();
  }
  expect(run.writes.filter((w) => w.path.endsWith('/issues')).every((w) => w.body.message === 'Поле: Роль\nСинтетическая неточность сведений')).toBe(true);
  await expect(dialog(page).getByRole('status')).toContainText('Сообщение сохранено в вашей организации');
  await dialog(page).getByRole('button', { name: 'Продолжить знакомство', exact: true }).click();
  await expect(page.locator('#onboarding-report-issue')).toBeFocused();
  expect(JSON.stringify(run.model)).toBe(before);
}
for (const width of [1440, 390, 320]) {
  test(`W02 path, shared edit, failures, issue receipts and history at ${width}px`, async ({ page }, info) => {
    test.setTimeout(90000);
    const screenshot = async (name) => {
      if (process.env.W02_FIX_EVIDENCE ? ['form-1440', 'form-390', 'competencies-1440', 'process-1440'].includes(name) : (!process.env.W02_SUMMARY_ONLY || name === 'summary-1440')) await page.screenshot({ path: info.outputPath(`${name}.png`) });
    };
    await page.setViewportSize({ width, height: width === 1440 ? 1024 : 844 });
    const run = await fixture(page);
    const errors = []; page.on('pageerror', (error) => errors.push(error.message));
    await page.goto(base);
    await expect(page.locator('#onboarding-title')).toHaveText('Рады знакомству!');
    await expect(page.locator('#onboarding-panel')).toContainText('Цель из назначенного briefing');
    await expect(page.locator('.onboarding-answer')).toBeDisabled();
    expect(await page.locator('.onboarding-send-placeholder').evaluate((node) => getComputedStyle(node).opacity)).toBe('1');
    await expect(page.locator('#onboarding-panel .step-progress')).toHaveCount(0);
    await expect(page.locator('#onboarding-panel')).not.toContainText('алгоритмами AI');
    await screenshot(`welcome-${width}`);
    await next(page).click();
    await expect(page.locator('#onboarding-panel')).toContainText('Действующий серверный текст согласия, версия 7.');
    await expect(page.locator('#onboarding-panel')).toContainText('Специалист из назначения');
    await expect(page.locator('#onboarding-panel')).toContainText('Не указано');
    await checkIssue(page, run, width === 1440, () => screenshot(`form-${width}`));
    await next(page).click();
    const original = ['Синтетические рабочие задачи.', 'Синтетические решения.', 'Ограничение и взаимодействие.'];
    for (let index = 0; index < 3; index++) {
      await expect(page.locator('#onboarding-title')).toHaveText(schema.questions[index].text);
      await expect(page.locator('#onboarding-question-number')).toHaveText(`ВОПРОС ${index + 1} ИЗ 3`);
      if (index === 0) await screenshot(`question-${width}`);
      await page.locator('.onboarding-answer').fill(original[index]);
      await next(page).click();
    }
    await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
    await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(original);
    await expect(page.locator('#onboarding-title')).toBeFocused();
    await next(page).focus(); await page.keyboard.press('Tab');
    await expect(page.locator('#onboarding-edit-answers')).toBeFocused();
    expect(await page.locator('#onboarding-edit-answers').evaluate((node) => getComputedStyle(node).outlineColor)).toBe('rgb(0, 125, 137)');
    await screenshot(`summary-${width}`);
    if (process.env.W02_SUMMARY_ONLY) {
      const styles = await page.evaluate(() => {
        const selectors = ['.app-header-brand', '#onboarding-report-issue', '.onboarding-composer', '.onboarding-composer-inner',
          '.onboarding-send-placeholder', '.onboarding-answer', '#feature-list .onboarding-summary-label',
          '#feature-list .onboarding-summary-answer', '.onboarding-question-hint', '#feature-list .onboarding-summary-note',
          '.onboarding-section-label', '#onboarding-step-back', '#onboarding-next', '#onboarding-edit-answers'];
        const properties = ['color', 'backgroundColor', 'fontSize', 'lineHeight', 'fontWeight', 'textDecorationLine',
          'borderTopWidth', 'borderLeftWidth', 'borderLeftColor', 'borderRadius', 'paddingLeft', 'paddingTop', 'gap',
          'marginTop', 'marginBottom', 'maxWidth', 'display', 'outlineColor'];
        return Object.fromEntries(selectors.map((selector) => {
          const node = document.querySelector(selector), css = getComputedStyle(node), rect = node.getBoundingClientRect();
          return [selector, { ...Object.fromEntries(properties.map((key) => [key, css[key]])),
            rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height }, text: node.textContent, placeholder: node.placeholder }];
        }));
      });
      await fs.writeFile(info.outputPath('add01-computed.json'), JSON.stringify(styles, null, 2));
    }
    await checkIssue(page, run);
    await page.getByRole('button', { name: 'Изменить мои ответы', exact: true }).click();
    await expect(dialog(page).locator('textarea')).toHaveCount(3);
    await page.locator('#onboarding-edit-1').fill('Отменяемый ответ');
    await dialog(page).getByRole('button', { name: 'Отмена', exact: true }).click();
    await expect(page.locator('#onboarding-edit-answers')).toBeFocused();
    await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(original);
    await page.getByRole('button', { name: 'Изменить мои ответы', exact: true }).click();
    const edited = width === 320 ? 'ДлинныйОтвет'.repeat(250) : 'Уточнённые решения из общей формы';
    await page.locator('#onboarding-edit-1').fill(edited);
    run.failSave();
    await dialog(page).getByRole('button', { name: 'Сохранить', exact: true }).click();
    await expect(dialog(page).getByRole('alert')).toBeVisible();
    await expect(page.locator('#onboarding-edit-1')).toHaveValue(edited);
    expect(run.model.mandatory_complete).toBe(false);
    await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(original);
    await screenshot(`edit-error-${width}`);
    await dialog(page).getByRole('button', { name: 'Сохранить', exact: true }).click();
    await expect(dialog(page)).not.toBeVisible();
    original[1] = edited;
    await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(original);
    await page.reload();
    await expect(page.locator('#feature-list .onboarding-summary-answer')).toHaveText(original);
    await next(page).click();
    await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
    await expect(page.locator('#feature-list')).toContainText('Один ответ не определяет общую картину');
    await page.reload();
    await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
    await expect(page.locator('#onboarding-actions button:visible')).toHaveText(['Как проходит оценка']);
    await screenshot(`competencies-${width}`);
    await next(page).click();
    await expect(page.locator('#onboarding-title')).toHaveText('Как будет проходить оценка');
    await expect(page.locator('#feature-list ol li')).toHaveCount(4);
    await expect(page.locator('#feature-list')).toContainText('48 ч.');
    await expect(page.locator('#feature-list')).toContainText('Время отсутствия внутри открытой ситуации расходует бюджет');
    await expect(page.locator('#feature-list .onboarding-summary-note')).toContainText('Перед началом');
    await expect(page.locator('#onboarding-actions button:visible')).toHaveText(['Завершить знакомство']);
    await page.reload();
    await expect(page.locator('#onboarding-title')).toHaveText('Как будет проходить оценка');
    await screenshot(`process-${width}`);
    await next(page).click();
    await expect(page.locator('#onboarding-title')).toHaveText('Нужны сведения организации');
    await expect(page.locator('#onboarding-status-tail #onboarding-view-history')).toBeVisible();
    // Return through the product dashboard and its existing read-only history entry.
    await chooseAccountItem(page, 'Мои оценки');
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    await chooseAccountItem(page, 'Как это работает');
    await expect(page.locator('#onboarding-title')).toHaveText('Знакомство завершено');
    await expect(page.locator('.onboarding-answer')).toBeHidden();
    await expect(accountMenuButton(page)).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Изменить мои ответы', exact: true })).toHaveCount(0);
    await expect(page.locator('#onboarding-messages')).toContainText(edited);
    const geometry = await page.evaluate(() => {
      const panel = document.getElementById('onboarding-panel');
      const style = (selector) => getComputedStyle(panel.querySelector(selector));
      const brand = document.querySelector('.app-header-brand').getBoundingClientRect();
      return { bodyWidth: document.documentElement.scrollWidth, panel: getComputedStyle(panel).backgroundColor,
        assistant: style('.onboarding-bubble').backgroundColor, user: style('.onboarding-message--user .onboarding-bubble').backgroundColor,
        focus: style('#onboarding-next').outlineColor, buttonHeight: panel.querySelector('#onboarding-next').getBoundingClientRect().height,
        composer: panel.querySelector('.onboarding-composer').getBoundingClientRect().bottom,
        brandLeft: brand.left, font: style('.onboarding-bubble').fontFamily };
    });
    expect(geometry.bodyWidth).toBeLessThanOrEqual(width);
    expect(geometry.panel).toBe('rgb(247, 247, 247)');
    expect(geometry.assistant).toBe('rgb(255, 255, 255)');
    expect(geometry.user).toBe('rgb(179, 235, 239)');
    expect(geometry.font).toContain('Onest');
    expect(geometry.composer).toBeLessThanOrEqual(width === 1440 ? 1024 : 844);
    expect(geometry.buttonHeight).toBe(0);
    expect(geometry.brandLeft).toBe(width === 1440 ? 48 : 16);
    await fs.writeFile(info.outputPath('computed-styles.json'), JSON.stringify(geometry, null, 2));
    await screenshot(`history-${width}`);
    expect(errors).toEqual([]); expect(run.unexpected).toEqual([]);
    expect(run.writes.filter((w) => /prepare|\/start$/.test(w.path))).toEqual([]);
    expect(run.writes.filter((w) => w.body?.confirm === true)).toHaveLength(1);
    // The local history link still returns to readiness, independently of the read-only menu entry.
    await page.goto(base + '/?screen=onboarding');
    await expect(page.locator('#onboarding-title')).toHaveText('Нужны сведения организации');
    await page.locator('#onboarding-view-history').click();
    await expect(page.locator('#onboarding-title')).toHaveText('Знакомство завершено');
    await next(page).click();
    await expect(page.locator('#onboarding-title')).toHaveText('Нужны сведения организации');
    expect(run.writes.filter((w) => /prepare|\/start$/.test(w.path))).toEqual([]);
    if (evidence) {
      const directory = browserEvidence(info, 'w02-acquaintance', evidence);
      await fs.mkdir(directory, { recursive: true });
      const selected = new Set(process.env.W02_FIX_EVIDENCE ? ['form-1440.png', 'form-390.png', 'competencies-1440.png', 'process-1440.png'] : ['computed-styles.json', 'add01-computed.json', ...(width === 1440 ? ['welcome-1440.png', 'summary-1440.png'] :
        width === 390 ? ['question-390.png', 'history-390.png'] : ['edit-error-320.png', 'history-320.png'])]);
      for (const file of await fs.readdir(info.outputDir)) if (selected.has(file)) {
        await fs.copyFile(path.join(info.outputDir, file), path.join(directory, `${width}-${file}`));
      }
    }
  });
}


test('W02 FIX issue total length, retry draft reload, assignment isolation and double submit', async ({ page }) => {
  const run = await fixture(page); await page.goto(base); await next(page).click();
  const open = () => page.locator('#onboarding-report-issue').click();
  const field = () => dialog(page).getByLabel('Какие сведения нужно проверить?');
  const input = () => dialog(page).getByLabel('Что нужно уточнить?');
  const send = () => dialog(page).getByRole('button', { name: 'Отправить', exact: true });
  await open(); await field().selectOption('Организация');
  const prefix = 'Поле: Организация\n';
  const text = 'я'.repeat(2001 - prefix.length);
  await input().fill(text); await send().click();
  await expect(dialog(page).getByRole('alert')).toContainText('не более 2000');
  await expect(input()).toHaveValue(text);
  expect(run.writes.filter((w) => w.path.endsWith('/issues'))).toHaveLength(0);
  await input().fill('я'.repeat(2000 - prefix.length)); run.failIssue(); await send().click();
  await expect(dialog(page).getByRole('alert')).toBeVisible();
  await page.reload(); await open();
  await expect(field()).toHaveValue('Организация');
  await expect(input()).toHaveValue('я'.repeat(2000 - prefix.length));
  // Context switch cannot expose the old assignment draft.
  await dialog(page).getByRole('button', { name: 'Отмена', exact: true }).click();
  run.model.assignment_id = 92; await page.reload(); await open();
  await expect(field()).toHaveValue('ФИО'); await expect(input()).toHaveValue('');
  await dialog(page).getByRole('button', { name: 'Отмена', exact: true }).click();
  run.model.assignment_id = 91; await page.reload(); await open();
  await expect(field()).toHaveValue('Организация');
  // Delay the receipt: the pending guard must prevent duplicate submissions.
  let release; const held = new Promise((resolve) => { release = resolve; }); let posts = 0, message;
  await page.route('**/users/8/acquaintance/issues', async (route) => {
    posts++; message = route.request().postDataJSON().message;
    await held; return json(route, { id: 99, status: 'new', ...route.request().postDataJSON() }, 201);
  });
  await send().click(); await expect(send()).toBeDisabled(); await expect(field()).toBeDisabled();
  await dialog(page).locator('form').evaluate((form) => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
  expect(posts).toBe(1); expect([...message]).toHaveLength(2000);
  expect(message.startsWith(prefix)).toBe(true); expect(message.match(/Поле:/g)).toHaveLength(1);
  release(); await expect(dialog(page).getByRole('status')).toBeVisible();
  await dialog(page).getByRole('button', { name: 'Продолжить знакомство', exact: true }).click();
  await open(); await expect(input()).toHaveValue('');
  await page.keyboard.press('Escape'); await expect(page.locator('#onboarding-report-issue')).toBeFocused();
});


test('ADM-FIX-03 form pins the shown pair and recovers only its original command after a lost reply', async ({page}) => {
  const run = await fixture(page);
  run.model.readiness.assignment_id = 91;
  let command, reads = 0;
  await page.route('**/users/8/acquaintance/issues**', async route => {
    if (route.request().method() === 'POST') {
      command = route.request().postDataJSON();
      expect(command.assignment_id).toBe(91);
      expect(command.questionnaire_revision_id).toBe(41);
      expect(command.operation_id).toBeTruthy();
      // Server committed A; B becomes active before the original receipt is read.
      run.model.readiness.assignment_id = 92;
      run.model.readiness.questionnaire_revision_id = 43;
      return route.abort('failed');
    }
    reads++;
    const url = new URL(route.request().url());
    expect(url.pathname).toBe('/users/8/acquaintance/issues/operations/' + command.operation_id);
    expect(url.searchParams.get('assignment_id')).toBe('91');
    expect(url.searchParams.get('questionnaire_revision_id')).toBe('41');
    return json(route, {id: 301, status: 'open', ...command});
  });
  await page.goto(base); await next(page).click();
  await page.locator('#onboarding-report-issue').click();
  await dialog(page).getByLabel('Что нужно уточнить?').fill('Исходное обращение А');
  await dialog(page).getByRole('button', {name:'Отправить', exact:true}).click();
  await expect(dialog(page).getByRole('status')).toContainText('Сообщение сохранено');
  expect(reads).toBe(1);
});


test('ADM-FIX-03 stale conflict and substituted receipt keep the draft and command across reload', async ({page}) => {
  const run = await fixture(page);
  run.model.readiness.assignment_id = 91;
  const commands = [];
  let wrongReceipt = false;
  await page.route('**/users/8/acquaintance/issues**', async route => {
    if (route.request().method() === 'POST') {
      commands.push(route.request().postDataJSON());
      return json(route, {detail:'W02_ASSIGNMENT_SCOPE_MISMATCH'}, 409);
    }
    if (!wrongReceipt) return json(route, {detail:'ISSUE_OPERATION_NOT_FOUND'}, 404);
    return json(route, {id:301,status:'open',...commands.at(-1),operation_id:'other-command'});
  });
  await page.goto(base); await next(page).click();
  const open = () => page.locator('#onboarding-report-issue').click();
  const input = () => dialog(page).getByLabel('Что нужно уточнить?');
  const send = () => dialog(page).getByRole('button', {name:'Отправить',exact:true});
  await open(); await input().fill('Сохранить исходный текст'); await send().click();
  await expect(dialog(page).getByRole('alert')).toContainText('Назначение изменилось');
  await expect(input()).toHaveValue('Сохранить исходный текст');
  wrongReceipt = true;
  await page.reload(); await open();
  await expect(input()).toHaveValue('Сохранить исходный текст'); await send().click();
  await expect(dialog(page).getByRole('alert')).toBeVisible();
  await expect(dialog(page).getByRole('status')).toBeHidden();
  expect(commands).toHaveLength(2);
  expect(commands[1]).toEqual(commands[0]);
  // A different assignment cannot reuse A's draft/key.
  await dialog(page).getByRole('button',{name:'Отмена',exact:true}).click();
  run.model.readiness.assignment_id = 92; run.model.assignment_id = 92;
  await page.reload(); await open(); await expect(input()).toHaveValue('');
});

test('W02 retains an old long draft and validates UTF-16 before sending a revisioned edit', async ({ page }) => {
  const run = await specialistFixture(page);
  const { model } = run;
  const revision = 'a'.repeat(64);
  const draft = 'я'.repeat(3998) + '😀\n';
  const valid = 'я'.repeat(3997) + '😀\n';
  model.state.answers_json.answer_1 = draft;
  model.state.answers_revision = revision;
  model.state.answers_max_utf16 = 4000;
  await page.reload();
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await page.locator('#onboarding-edit-answers').click();
  const form = dialog(page);
  const input = form.getByLabel('Задачи и рабочие ситуации');
  const save = form.getByRole('button', { name: 'Сохранить', exact: true });
  await expect(input).toHaveValue(draft);
  await save.click();
  await expect(form.getByRole('alert')).toContainText('Сократите ответ «Задачи и рабочие ситуации»');
  await expect(input).toHaveValue(draft);
  expect(run.writes.filter(command => command.path.endsWith('/answers'))).toHaveLength(0);
  await input.fill(valid);
  run.failSave();
  await save.click();
  await expect(form.getByRole('alert')).toBeVisible();
  await expect(input).toHaveValue(valid);
  await save.click();
  await expect(form).not.toBeVisible();
  const edits = run.writes.filter(command => command.path.endsWith('/answers'));
  expect(edits.map(command => command.body.expected_answers_revision)).toEqual([revision, revision]);
  expect(edits.map(command => command.body.answers.answer_1)).toEqual([valid, valid]);
  expect(model.state.answers_json.answer_1).toBe(valid);
});

test('W02 remaps untouched answers after a concurrent edit without discarding the local change', async ({ page }) => {
  const run = await specialistFixture(page);
  const originalRevision = 'a'.repeat(64);
  const concurrentRevision = 'b'.repeat(64);
  const localAnswer = 'Уточняю условия заявки';
  const concurrentAnswer = 'Ответ изменён в другой вкладке';
  run.model.state.answers_revision = originalRevision;
  await page.reload();
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await page.route('**/users/8/acquaintance/answers', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ answers: { answer_1: localAnswer },
      confirm: false, expected_answers_revision: originalRevision });
    run.model.state.answers_json.answer_2 = concurrentAnswer;
    run.model.state.answers_revision = concurrentRevision;
    await json(route, { detail: 'W02_ANSWERS_STALE: Ответы изменились.' }, 409);
  }, { times: 1 });
  await page.locator('#onboarding-edit-answers').click();
  const editor = dialog(page);
  const first = editor.getByLabel('Задачи и рабочие ситуации');
  const second = editor.getByLabel('Решения в вашей роли');
  const save = editor.getByRole('button', { name: 'Сохранить', exact: true });
  await first.fill(localAnswer);
  await save.click();
  await expect(editor.getByRole('alert')).toContainText('Ответы изменились');
  await expect(first).toHaveValue(localAnswer);
  await expect(second).toHaveValue(concurrentAnswer);
  await save.click();
  await expect(editor).not.toBeVisible();
  const edits = run.writes.filter(command => command.path.endsWith('/answers'));
  expect(edits.at(-1).body).toEqual({ answers: { answer_1: localAnswer }, confirm: false, expected_answers_revision: concurrentRevision });
  expect(run.model.state.answers_json.answer_2).toBe(concurrentAnswer);
});

for (const [action, close] of [
  ['cancel', (page) => dialog(page).getByRole('button', { name: 'Отмена', exact: true }).click()],
  ['Escape', (page) => page.keyboard.press('Escape')],
  ['close', (page) => dialog(page).getByRole('button', { name: 'Закрыть', exact: true }).click()],
]) {
  test(`W02-R1 shows the revision that will be confirmed after closing the editor with ${action}`, async ({ page }) => {
    const run = await specialistFixture(page);
    const previous = { ...run.model.state.answers_json };
    const oldRevision = run.model.state.answers_revision;
    const newRevision = 'd'.repeat(64);
    const localAnswer = 'Проверю сроки вместе с руководителем';
    const concurrentAnswer = 'Окончательное решение принимает руководитель';
    const summary = page.locator('#feature-list .onboarding-summary-answer');
    const edit = page.locator('#onboarding-edit-answers');
    const editor = dialog(page);
    const confirmations = () => run.writes.filter(command => command.path.endsWith('/answers') && command.body.confirm);

    await expect(summary).toHaveText(Object.values(previous));
    await edit.click();
    await editor.locator('#onboarding-edit-1').fill(localAnswer);
    await page.route('**/users/8/acquaintance/answers', async (route) => {
      expect(route.request().postDataJSON()).toEqual({ answers: { answer_2: localAnswer },
        confirm: false, expected_answers_revision: oldRevision });
      run.model.state.answers_json.answer_3 = concurrentAnswer;
      run.model.state.answers_revision = newRevision;
      await json(route, { detail: 'W02_ANSWERS_STALE: Ответы изменились.' }, 409);
    }, { times: 1 });
    await editor.getByRole('button', { name: 'Сохранить', exact: true }).click();
    await expect(editor.getByRole('alert')).toContainText('Ответы изменились');
    await expect(editor.locator('#onboarding-edit-1')).toHaveValue(localAnswer);
    await expect(editor.locator('#onboarding-edit-2')).toHaveValue(concurrentAnswer);
    await close(page);
    await expect(editor).toBeHidden();
    await expect(edit).toBeFocused();
    const updated = { ...previous, answer_3: concurrentAnswer };
    await expect(summary).toHaveText(Object.values(updated));
    expect(confirmations()).toEqual([]);
    await next(page).click();
    await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
    expect(confirmations().map(command => command.body)).toEqual([
      { answers: updated, confirm: true, expected_answers_revision: newRevision },
    ]);
  });
}

test('W02 native paste keeps overflow visible in the question and the shared editor', async ({ context, page }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: base });
  const run = await fixture(page);
  const title = page.locator('#onboarding-title');
  const answer = page.locator('.onboarding-answer');
  const overflow = 'я'.repeat(3990) + '😀\r\nКОНЕЦ123';
  const normalized = overflow.replace(/\r\n/g, '\n');
  const accepted = normalized.slice(1);
  const edited = 'Б' + accepted.slice(1);
  expect(normalized.length).toBe(4001);
  expect(accepted.length).toBe(4000);
  expect(edited.length).toBe(4000);

  const paste = async (input, value) => {
    const expected = value.replace(/\r\n?/g, '\n');
    // Validation focuses the error. Return to the editable field as a user would.
    await expect(input).toBeEditable();
    await input.click();
    await input.selectText();
    await expect(input).toBeFocused();
    await test.step('Clipboard contains the complete synthetic answer', async () => {
      const clipboard = await page.evaluate(async text => {
        await navigator.clipboard.writeText(text);
        return navigator.clipboard.readText();
      }, value);
      expect(clipboard.replace(/\r\n?/g, '\n')).toBe(expected);
    });
    await test.step('Chromium pastes the complete answer into the active textarea', async () => {
      await input.press('ControlOrMeta+v');
      await expect(input).toHaveValue(expected);
    });
  };
  const answerWrites = () => run.writes.filter(command => command.path.endsWith('/answers'));

  await page.goto(base);
  await expect(title).toHaveText('Рады знакомству!');
  await next(page).click();
  await expect(page.locator('#onboarding-panel')).toContainText('Действующий серверный текст согласия');
  await next(page).click();
  await expect(title).toHaveText(schema.questions[0].text);
  await paste(answer, overflow);
  await next(page).click();
  await expect(page.locator('#onboarding-error')).toContainText('Сократите ответ');
  await expect(title).toHaveText(schema.questions[0].text);
  await expect(answer).toHaveValue(normalized);
  expect(answerWrites()).toHaveLength(0);

  await paste(answer, accepted);
  await next(page).click();
  await expect(title).toHaveText(schema.questions[1].text);
  expect(answerWrites()[0].body.answers.answer_1).toBe(accepted);
  for (const index of [1, 2]) {
    await expect(title).toHaveText(schema.questions[index].text);
    await answer.fill('Синтетический ответ');
    await next(page).click();
  }
  await expect(title).toHaveText('Всё верно?');
  await page.locator('#onboarding-edit-answers').click();
  const editor = dialog(page);
  const first = editor.getByLabel('Задачи и рабочие ситуации');
  const save = editor.getByRole('button', { name: 'Сохранить', exact: true });
  const previous = answerWrites().length;
  await paste(first, overflow);
  await save.click();
  await expect(editor.getByRole('alert')).toContainText('Сократите ответ');
  await expect(first).toHaveValue(normalized);
  expect(answerWrites()).toHaveLength(previous);
  expect(run.model.state.answers_json.answer_1).toBe(accepted);

  await paste(first, edited);
  await save.click();
  await expect(editor).not.toBeVisible();
  expect(answerWrites().at(-1).body.answers.answer_1).toBe(edited);
});

for (const withLocalDraft of [false, true]) {
  const suffix = withLocalDraft ? ' and keeps the local draft' : '';
  test('W02 refreshes untouched answers on successful repeated submission of one field' + suffix, async ({ page }) => {
    const run = await specialistFixture(page);
    const previous = 'a'.repeat(64);
    const current = 'b'.repeat(64);
    const initial = { ...run.model.state.answers_json };
    const remote = { ...initial, answer_1: 'Окончательное решение принимает руководитель.' };
    const draft = { answer_2: 'Локальное уточнение о порядке согласования.' };
    const expected = withLocalDraft ? { ...remote, ...draft } : remote;
    const title = page.locator('#onboarding-title');
    const summary = page.locator('#feature-list .onboarding-summary-answer');
    run.model.state.answers_revision = previous;
    // Вкладка Б открывает вопрос до того, как во вкладке А принят тот же третий ответ.
    delete run.model.state.answers_json.answer_3;
    if (withLocalDraft) {
      await page.evaluate(value => {
        sessionStorage.setItem('agent4k.onboardingDraft:8:10:specialist-pilot:41:91', JSON.stringify(value));
      }, draft);
    }
    await page.reload();
    const question = page.locator('#onboarding-panel .onboarding-answer');
    await expect(question).toBeEnabled();
    await question.fill(initial.answer_3);

    // Вкладка А сохранила первый ответ. Вкладка Б повторяет только третий.
    // Имитируем полный актуальный state, который вернёт сервер при точном повторе.
    run.model.state.answers_json = { ...remote };
    run.model.state.answers_revision = current;
    await next(page).click();
    await expect(title).toHaveText('Всё верно?');
    const requests = () => run.writes.filter(w => w.path.endsWith('/answers')).map(w => w.body);
    expect(requests().at(-1)).toEqual({ answers: { answer_3: initial.answer_3 },
      confirm: false, expected_answers_revision: previous });
    expect.soft(await summary.allTextContents()).toEqual(Object.values(expected));
    expect(run.model.state.answers_json).toEqual(remote);

    await expect(page.locator('#onboarding-panel input[type="checkbox"]')).toHaveCount(0);
    await next(page).click();
    await expect.poll(() => requests().filter(body => body.confirm).length).toBe(1);
    const confirmation = requests().find(body => body.confirm);
    expect(confirmation.expected_answers_revision).toBe(current);
    expect(confirmation.answers).toEqual(expected);
    expect(run.model.state.answers_json).toEqual(expected);
  });
}
