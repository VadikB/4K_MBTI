import { browserStand, privateStandPath } from './fixtures/run-evidence.mjs';
import { test, expect } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { persistReceipt, isTerminalPreparationReceipt } from './fixtures/receipt-file.mjs';
import { verifyPreparation, verifyFirstCase, verifyPublishedProgram } from './fixtures/preparation-receipt.mjs';
import { capturePathViewports } from './fixtures/path-viewports.mjs';
import { preparePathBrowser } from './fixtures/path-action-budget.mjs';
import { waitForPasswordCreationForm } from './fixtures/auth-password-form.mjs';
import { captureFailurePage } from './fixtures/failure-page.mjs';
import { completeStartedAssessment, readExecutionExport, terminalExecutionKnown, destroyOwnedStandIfAdmitted } from './fixtures/assessment-completion-profile.mjs';

function canonical(value) {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value !== null && typeof value === 'object') return '{' + Object.keys(value).sort()
    .map((key) => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
  return JSON.stringify(value);
}
// Participant payload/snapshot refs use m5_case_runtime's JSON + LF contract.
const checksum = (value) => createHash('sha256').update(canonical(value) + '\n').digest('hex');

test('PATH29 owned backend: invitation → scoped chat → durable preparation → explicit first case', async ({ browser }) => {
  test.setTimeout(process.env.P4K_REAL_PROVIDER === '1' || process.env.P4K_CONTROLLED_PROVIDER === '1'
    ? 900000 : 240000);
  if (!process.env.STAND_ADMIN_URL) throw new Error('Explicit isolated STAND_ADMIN_URL required');
  const root = process.cwd(), python = process.env.BROWSER_PYTHON || path.join(root, '.venv/bin/python');
  const reservedRun = process.env.P4K_PLATFORM_CHECK_RUN_ID;
  if (reservedRun && !/^[a-f0-9]{32}$/.test(reservedRun)) throw new Error('ISOLATED_RUN_ID_REQUIRED');
  const requested = process.env.P4K_EVIDENCE_DIRECTORY;
  const dir = requested
    ? privateStandPath(test.info(), `${requested}/${reservedRun || randomUUID()}`)
    : browserStand(test.info(), 'path29');
  if (requested) {
    fs.mkdirSync(path.dirname(dir), { recursive: true });
    fs.mkdirSync(dir);
  }
  const port = process.env.P4K_PORT || '18859';
  const statePath = path.join(dir, 'state.json'), base = 'http://127.0.0.1:' + port;
  const fullPath = process.env.P4K_FULL_PATH === '1';
  const realProvider = process.env.P4K_REAL_PROVIDER === '1';
  const controlledProvider = process.env.P4K_CONTROLLED_PROVIDER === '1';
  const compositeProfile = process.env.P4K_COMPLETION_PROFILE === '1';
  const guardedBrowser = preparePathBrowser(browser, process.env);
  const boundedPath = guardedBrowser.bounded;
  const pathBudget = guardedBrowser.budget;
  const pathBrowser = guardedBrowser.browser;
  const viewportOptions = boundedPath ? { widths: [1440] } : undefined;
  const requestedRelease = process.env.P4K_PUBLISHED_RELEASE_REF
    ? JSON.parse(process.env.P4K_PUBLISHED_RELEASE_REF) : undefined;
  if (fullPath && !realProvider && !controlledProvider) throw new Error('FULL_PATH_REQUIRES_EXPLICIT_PROVIDER');
  if (boundedPath && !fullPath) throw new Error('BOUNDED_PATH_REQUIRES_FULL_PATH');
  if (boundedPath && compositeProfile) throw new Error('BOUNDED_FIRST_CASE_EXCLUDES_COMPLETION_PROFILE');
  if (controlledProvider && !boundedPath) throw new Error('CONTROLLED_PROVIDER_REQUIRES_BOUNDED_PATH');
  if (controlledProvider && (!fullPath || realProvider || process.env.P4K_PROGRAM_SOURCE !== 'published-pilot')) {
    throw new Error('CONTROLLED_PROVIDER_REQUIRES_PUBLISHED_OWNED_PATH');
  }
  if (realProvider) test.info().annotations.push({ type: 'llm', description: 'Explicit real DeepSeek synthetic diagnostic' });
  if (controlledProvider) test.info().annotations.push({ type: 'synthetic_provider',
    description: 'Scripted PM-03 transport; published source and product admission unchanged; no external LLM' });
  const run = (script, args, timeout = 180000) => {
    const result = spawnSync(python, [script, ...args], { encoding: 'utf8', timeout });
    if (result.status !== 0) throw new Error(script + ': ' + result.stderr + result.stdout);
  };
  const cli = (action) => run('scripts/test_stand.py', [action, '--state', statePath, '--port', port,
    '--gateway', realProvider ? '0' : '1', '--provider', realProvider ? 'real' : 'disabled',
    ...(action === 'create' && reservedRun ? ['--run-id', reservedRun] : [])],
    action === 'destroy' ? 30000 : 180000);
  const superContext = await pathBrowser.newContext(), adminContext = await pathBrowser.newContext(), participantContext = await pathBrowser.newContext();
  const extraContexts = [];
  const superPage = await superContext.newPage(), admin = await adminContext.newPage(), page = await participantContext.newPage();
  let activePage = superPage;
  let activeActor = 'superadmin';
  let server;
  let finalReceipt;
  let terminalReceiptFile = 'first-case-receipt.json';
  let runId;
  let scenarioCompleted = false;
  let step = 'create_owned_database';
  let preparationReceiptRequired = false;
  let terminalPreparationReceiptSaved = false;
  let executionStarted = false;
  let executionCycleId;
  let scenarioError;
  const save = (name, value) => persistReceipt(path.join(dir, name + '.json'), value);
  try {
    cli('create');
    const initialState = JSON.parse(fs.readFileSync(statePath, 'utf8'));
    runId = initialState.run_id;
    save('run', { run_id: initialState.run_id, database: initialState.database, port,
      started_at: new Date().toISOString(),
      provider_mode: initialState.provider_mode,
      provider_transport: controlledProvider ? 'controlled_fixture' : realProvider ? 'deepseek' : 'disabled',
      profile: compositeProfile ? 'assessment-execution-contour/2' : 'assessment-first-case/1.1',
      bounded_path: boundedPath,
      program_source: fullPath ? process.env.P4K_PROGRAM_SOURCE : undefined,
      published_release_ref: fullPath ? requestedRelease : undefined,
      code: process.env.P4K_CODE_IDENTITY ? JSON.parse(process.env.P4K_CODE_IDENTITY) : null });
    initialState.browser_case = 'specialist';
    if (controlledProvider) initialState.path29_controlled_provider = true;
    if (controlledProvider && process.env.P4K_F09_LONG_NEXT === '1') initialState.path29_hold_next = true;
    if (!fullPath && !realProvider) {
      initialState.component_plan_fixture = 'browser-component-plan-boundary/1';
      if (process.env.P4K_F06_A_B_A === '1') initialState.f06_second_org = true;
      test.info().annotations.push({type:'synthetic_upstream',description:
        'Static component only: upstream plan policy substituted, NOT human/pilot admission or full PATH; AS/start/time checks remain real'});
      save('component-boundary', {fixture:initialState.component_plan_fixture,
        product_admission_evidence:false, full_path:false, provider_mode:'disabled'});
    }
    fs.writeFileSync(statePath, JSON.stringify(initialState));
    cli('bootstrap');
    run('tests/path29_browser_inputs.py', ['--state', statePath]);
    const state = JSON.parse(fs.readFileSync(statePath, 'utf8'));
    const selectedRelease = state.path29.published_release_ref;
    if (fullPath && state.path29.input_mode === 'published-pilot') {
      expect(selectedRelease).toBeTruthy();
      if (requestedRelease) {
        expect(selectedRelease.sha256).toBe(requestedRelease.sha256);
        expect(selectedRelease.program).toEqual(requestedRelease.program);
      }
      save('run', { ...JSON.parse(fs.readFileSync(path.join(dir, 'run.json'), 'utf8')),
        program_source: 'published-pilot', published_release_ref: selectedRelease });
    }
    step = 'superadmin_create_organization';
    const fd = fs.openSync(path.join(dir, 'server.log'), 'a');
    server = spawn(python, ['tests/path29_browser_server.py', '--state', statePath], { stdio: ['ignore', fd, fd] });
    fs.closeSync(fd);
    await expect.poll(async () => { try { return (await fetch(base + '/health/ready')).status; } catch { return 0; } }, { timeout: 30000 }).toBe(200);
    const snapshot = async () => (await page.request.get(base + '/__pytest__/participant-state')).json();
    expect(await snapshot()).toEqual({ profiles: 0, cycles: 0, started: 0, operations: 0 });
    if (fullPath) {
      await superPage.goto(base);
      await superPage.locator('#email-input').fill('superadmin@example.test');
      await superPage.locator('#request-magic-link-button').click();
      await superPage.locator('#magic-token-input').fill(state.password);
      await superPage.locator('#verify-magic-link-button').click();
      await expect(superPage.locator('#admin-organizations-panel')).toBeVisible();
      await superPage.getByRole('link', { name: 'Создать организацию', exact: true }).click();
      await superPage.locator('#admin-organization-name-input').fill('Сквозная организация PATH29');
      await superPage.locator('#admin-organization-code-input').fill('path29_full_' + state.run_id.slice(0, 8));
      const created = superPage.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith('/users/admin/organizations'));
      await superPage.locator('#admin-organization-create-button').click();
      expect((await created).status()).toBe(200);
      const organizations = await (await superPage.request.get(base + '/users/admin/organizations')).json();
      const target = organizations.items.find((item) => item.code === 'path29_full_' + state.run_id.slice(0, 8));
      expect(target).toBeTruthy(); state.path29.organization_id = target.id;
      const superCard = superPage.locator(`[data-organization-id="${target.id}"]`);
      await expect(superCard).toBeVisible();
      await superCard.locator('select[name="program_definition_id"]').selectOption(String(state.path29.program_id));
      if (!boundedPath) await capturePathViewports(superPage, dir, 'superadmin-program', [
        { name: 'program', locator: superCard.locator('select[name="program_definition_id"]') },
        { name: 'connect', locator: superCard.locator('form[data-action="connect-assessment-program"]').getByRole('button', { name: 'Подключить' }) },
      ], viewportOptions);
      await superCard.locator('form[data-action="connect-assessment-program"]').getByRole('button', { name: 'Подключить' }).click();
      await expect(superCard.locator('form[data-action="connect-assessment-program"]')).toContainText('Подключено:');
      await superCard.getByRole('link', { name: 'Администраторы', exact: true }).click();
      const addAdmin = superCard.locator('form[data-action="add-admin"]');
      await addAdmin.locator('input[type="email"]').fill(state.path29.admin_email);
      await addAdmin.getByRole('button', { name: 'Добавить' }).click();
      await expect(superCard).toContainText(state.path29.admin_email);
    }
    step = 'admin_login_questionnaire_and_assignment';
    activePage = admin;
    activeActor = 'administrator';
    await admin.goto(base);
    await admin.locator('#email-input').fill(state.path29.admin_email);
    await admin.locator('#request-magic-link-button').click();
    if (fullPath) {
      await expect.poll(async () => (await (await superPage.request.get(base + '/__pytest__/mailbox', {
        params: { email: state.path29.admin_email, purpose: 'email_verification' },
      })).json()).item !== null).toBe(true);
      const adminMail = await (await superPage.request.get(base + '/__pytest__/mailbox', {
        params: { email: state.path29.admin_email, purpose: 'email_verification' },
      })).json();
      const login = new URL(adminMail.item.action_url);
      await admin.goto(base + '/' + login.search);
      await waitForPasswordCreationForm(admin, state.path29.admin_email);
      await admin.locator('#magic-token-input').fill(state.password);
      await admin.locator('#verify-magic-link-button').click();
      await expect(admin.locator('#auth-credential-step-indicator')).toHaveText('Шаг 2 из 2');
      await admin.locator('#magic-token-input').fill(state.password);
      await admin.locator('#verify-magic-link-button').click();
    } else {
      await admin.locator('#magic-token-input').fill(state.password);
      await admin.locator('#verify-magic-link-button').click();
    }
    await expect(admin.locator('#admin-organizations-panel')).toBeVisible();
    const card = admin.locator(`[data-organization-id="${state.path29.organization_id}"]`);
    await card.getByRole('button', { name: 'Данные организации', exact: true }).click();
    const form = card.locator('[data-action="preview-early-data"]');
    await expect(form.locator('[name="assignment_ref"]')).toHaveAttribute('type', 'hidden');
    await expect(form.locator('[name="assignment_ref"]')).toHaveValue(state.path29.assignment_ref || 'PATH29 browser');
    const values = { source_author: 'Синтетический заказчик',
      organization_name: 'Синтетическая организация PATH29', organization_type: 'Компания', industry: 'ИТ',
      activity_description: 'Синтетическая проверка пути участника', purpose: 'Синтетическая цель развития',
      results_usage: 'Для синтетического плана развития', organizer: 'Синтетический HR',
      case_reality_level: 'Близко к реальной работе', organization_name_usage_rules: 'Можно использовать настоящее название' };
    for (const [name, value] of Object.entries(values)) {
      if (!['source_author', 'organizer'].includes(name)) {
        const field = form.locator(`[name="${name}"]`);
        if (['case_reality_level', 'organization_name_usage_rules'].includes(name)) await field.selectOption(value);
        else await field.fill(value);
      }
    }
    if (!boundedPath) await capturePathViewports(admin, dir, 'admin-questionnaire', [
      { name: 'organization-name', locator: form.locator('[name="organization_name"]') },
      { name: 'purpose', locator: form.locator('[name="purpose"]') },
      { name: 'preview', locator: form.getByRole('button', { name: 'Подтвердить сведения' }) },
    ], viewportOptions);
    await form.getByRole('button', { name: 'Подтвердить сведения' }).click();
    await card.locator('.admin-questionnaire-preview').getByRole('button', { name: 'Подтвердить сведения' }).click();
    await expect(card.locator('[data-organization-confirmed]')).toBeVisible();
    let confirmedQuestionnaireReadiness = 'подтверждена';
    if (!fullPath || controlledProvider) {
      const questionnaireUrl = `${base}/users/admin/organizations/${state.path29.organization_id}/questionnaire`;
      const beforeDraft = await (await admin.request.get(questionnaireUrl)).json();
      const assignmentRef = state.path29.assignment_ref || 'PATH29 browser';
      const confirmedRevision = beforeDraft.items.find((item) => item.assignment_ref === assignmentRef);
      expect(confirmedRevision.status).toBe('confirmed');
      await form.locator('[name="organization_name"]').fill(values.organization_name + ' — черновик');
      const draftResponse = admin.waitForResponse((response) => response.request().method() === 'POST'
        && response.url().endsWith(`/users/admin/organizations/${state.path29.organization_id}/questionnaire/preview`));
      await form.getByRole('button', { name: 'Подтвердить сведения' }).click();
      expect((await draftResponse).status()).toBe(201);
      await expect(card.locator('.admin-questionnaire-preview').getByRole('button', { name: 'Подтвердить сведения', exact: true })).toBeEnabled();
      const afterDraft = await (await admin.request.get(questionnaireUrl)).json();
      const draft = afterDraft.items.find((item) => item.assignment_ref === assignmentRef);
      expect(draft.status).not.toBe('confirmed');
      expect(draft.effective_confirmed.id).toBe(confirmedRevision.id);
      confirmedQuestionnaireReadiness = `действует подтверждённая редакция #${confirmedRevision.id}; новый черновик ещё не подтверждён`;
      await admin.reload();
      await expect(card).toBeVisible();
      await card.getByRole('button', { name: 'Данные организации', exact: true }).click();
      await expect(card.locator('.admin-data-readiness')).toContainText(
        `действует подтверждённая редакция #${confirmedRevision.id}; новый черновик ещё не подтверждён`);
      const freshAdminContext = await pathBrowser.newContext();
      extraContexts.push(freshAdminContext);
      const freshAdmin = await freshAdminContext.newPage();
      await freshAdmin.goto(base);
      await freshAdmin.locator('#email-input').fill(state.path29.admin_email);
      await freshAdmin.locator('#request-magic-link-button').click();
      await freshAdmin.locator('#magic-token-input').fill(state.password);
      await freshAdmin.locator('#verify-magic-link-button').click();
      const freshCard = freshAdmin.locator(`[data-organization-id="${state.path29.organization_id}"]`);
      await expect(freshCard).toBeVisible();
      await freshCard.getByRole('button', { name: 'Данные организации', exact: true }).click();
      await expect(freshCard.locator('.admin-data-readiness')).toContainText(
        `действует подтверждённая редакция #${confirmedRevision.id}; новый черновик ещё не подтверждён`);
      await expect(freshCard.locator('[data-action="preview-early-data"] [name="organization_name"]'))
        .toHaveValue(values.organization_name + ' — черновик');
      save('f05-confirmed-draft-assignment', { confirmed_revision_id: confirmedRevision.id,
        draft_revision_id: draft.id, effective_confirmed_revision_id: draft.effective_confirmed.id,
        assignment_ref: assignmentRef, fresh_admin_session_verified: true });
    }
    if (state.path29.input_mode === 'published-pilot') {
      // A failed GET is not evidence that the already committed questionnaire
      // became unconfirmed. Exercise the actual built entry before any LLM cost.
      step = 'ps02_confirmed_questionnaire_read_error';
      const questionnaireUrl = `**/users/admin/organizations/${state.path29.organization_id}/questionnaire`;
      await admin.route(questionnaireUrl, (route) => route.fulfill({ status: 503,
        contentType: 'application/json', body: JSON.stringify({ detail: 'Synthetic readback temporarily unavailable' }) }));
      await admin.reload();
      await expect(card).toBeVisible();
      await card.getByRole('button', { name: 'Участники оценки', exact: true }).click();
      await expect(card.locator('form[data-action="assign-member-assessment"]')).toHaveCount(0);
      await card.getByRole('button', { name: 'Данные организации', exact: true }).click();
      await expect(card.locator('.admin-questionnaire-load-state.error').first()).toBeVisible();
      const readiness = card.locator('.admin-data-readiness dt:text-is("Анкета") + dd');
      save('ps02-read-error', { organization_id: state.path29.organization_id,
        assignment_ref: state.path29.assignment_ref, confirmed_before_reload: true,
        injected_failure: 'GET questionnaire HTTP 503; no write',
        actual_readiness: await readiness.textContent() });
      await admin.screenshot({ path: path.join(dir, 'ps02-read-error.png'), fullPage: true });
      await expect(readiness).toContainText('актуальность не проверена');
      await admin.unroute(questionnaireUrl);
      await card.getByRole('button', { name: 'Данные организации', exact: true }).click();
      await card.getByRole('button', { name: 'Повторить', exact: true }).filter({ visible: true }).click();
      await expect(readiness).toHaveText(confirmedQuestionnaireReadiness);
    }
    await card.getByRole('button', { name: 'Участники оценки', exact: true }).click();
    const add = card.locator('[data-action="add-member"]');
    const fullName = 'Синтетический Участник С Очень Длинным Именем Для Проверки Переноса Строк';
    const position = 'Синтетический специалист по согласованию неоднозначных задач нескольких подразделений';
    await add.locator('[name="email"]').fill(state.path29.participant_email);
    await add.locator('[name="full_name"]').fill(fullName);
    await add.locator('[name="role_description"]').fill(position);
    await add.getByRole('button', { name: 'Добавить', exact: true }).click();
    await expect(add.locator('[data-operation-status]')).toContainText('Участник привязан');
    const checkbox = card.locator(`input[name="invitation_email"][value="${state.path29.participant_email}"]`);
    await checkbox.check();
    if (!boundedPath) await capturePathViewports(admin, dir, 'admin-assignment', [
      { name: 'long-participant-selection', locator: checkbox },
      { name: 'assign', locator: card.locator('form[data-action="assign-member-assessment"]').getByRole('button', { name: 'Назначить оценку', exact: true }) },
    ]);
    await card.locator('form[data-action="assign-member-assessment"]').getByRole('button', { name: 'Назначить оценку', exact: true }).click();
    await expect(card.locator('[data-assignment-sources]')).toHaveCount(0);
    await expect(card.locator('[data-operation-status]').first()).toContainText(`${fullName}: оценка назначена.`);
    await checkbox.check();
    await card.getByRole('button', { name: 'Отправить приглашения', exact: true }).click();
    await expect.poll(async () => (await (await admin.request.get(base + '/__pytest__/mailbox', {
      params: { email: state.path29.participant_email, purpose: 'organization_invitation' },
    })).json()).item !== null).toBe(true);
    const mail = await (await admin.request.get(base + '/__pytest__/mailbox', {
      params: { email: state.path29.participant_email, purpose: 'organization_invitation' },
    })).json();
    expect(mail.item).toBeTruthy();
    const invitation = new URL(mail.item.action_url);
    expect(invitation.origin).toBe('https://test.example.com');
    step = 'participant_login_and_acquaintance';
    activePage = page;
    activeActor = 'participant';
    await page.goto(base + '/' + invitation.search);
    await waitForPasswordCreationForm(page, state.path29.participant_email);
    await page.locator('#magic-token-input').fill(state.password);
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#auth-credential-step-indicator')).toHaveText('Шаг 2 из 2');
    await page.locator('#magic-token-input').fill(state.password);
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#onboarding-panel')).toBeVisible();
    const participantId = (await (await page.request.get(base + '/users/session/restore')).json()).user.id;
    const savedAcquaintance = async () => (await page.request.get(`${base}/users/${participantId}/acquaintance`)).json();
    const next = page.locator('#onboarding-next');
    await next.click();
    await expect(page.locator('#feature-list')).toContainText(fullName);
    await expect(page.locator('#feature-list')).toContainText(position);
    await expect(page.locator('#feature-list select')).toHaveCount(0);
    await expect(page.locator('#onboarding-skip')).toBeHidden();
    await next.click();
    const answer = page.locator('.onboarding-answer');
    const saveAnswer = async (value) => {
      const previousQuestion = await page.locator('#onboarding-title').innerText();
      await answer.fill(value);
      const saved = page.waitForResponse((response) => response.request().method() === 'PUT' && response.url().endsWith('/acquaintance/answers'));
      await next.click(); expect((await saved).status()).toBe(200);
      await expect(page.locator('#onboarding-title')).not.toHaveText(previousQuestion);
      await expect(next).toBeEnabled();
    };
    await expect(answer).toBeVisible();
    await next.click();
    await expect(page.locator('#onboarding-error')).toContainText('Напишите ответ');
    const text = ['Синтетические регулярные задачи и рабочие ситуации', 'Не знаю', 'Синтетические ограничения и взаимодействия'];
    await answer.fill(text[0]);
    await page.locator('#onboarding-home').click();
    await expect(page.locator('#onboarding-notice')).toContainText('Сейчас доступно продолжение знакомства');
    await expect(answer).toHaveValue(text[0]);
    await answer.fill(text[0]); // The persisted dirty draft remains editable after the management return.
    const geometry = [];
    for (const width of boundedPath ? [1440] : [1440, 1280, 768, 390, 360, 320]) {
      await page.setViewportSize({ width, height: 936 });
      pathBudget?.reserve('visuals', 'scrollIntoView');
      await page.locator('.onboarding-copy').evaluate((element) => element.scrollIntoView({ block: 'start' }));
      const metrics = await page.locator('#onboarding-panel').evaluate((panel) => {
        const back = panel.querySelector('#onboarding-step-back').getBoundingClientRect();
        const input = panel.querySelector('textarea').getBoundingClientRect();
        const composer = panel.querySelector('.onboarding-composer').getBoundingClientRect();
        const send = panel.querySelector('#onboarding-next').getBoundingClientRect();
        return { overflow: document.documentElement.scrollWidth > innerWidth + 1,
          font: getComputedStyle(panel).fontFamily, background: getComputedStyle(panel).backgroundColor,
          back: [back.width, back.height], stacked: innerWidth <= 600,
          gap: innerWidth <= 600 ? send.top - input.bottom : send.left - input.right,
          sendHeight: send.height, sendWidth: send.width, inputWidth: input.width, inputBottom: input.bottom, sendBottom: send.bottom,
          composerBottom: composer.bottom, viewportHeight: innerHeight };
      });
      expect(metrics.overflow).toBe(false); expect(metrics.font).toContain('Onest');
      expect(metrics.background).toBe('rgb(247, 247, 247)');
      expect(metrics.back).toEqual([0, 0]);
      expect(metrics.gap).toBeCloseTo(metrics.stacked ? 12 : 16, 0); expect(metrics.sendHeight).toBe(48);
      if (metrics.stacked) expect(metrics.sendWidth).toBeCloseTo(metrics.inputWidth, 0);
      else { expect(metrics.sendWidth).toBe(200); expect(metrics.inputBottom).toBeCloseTo(metrics.sendBottom, 0); }
      expect(metrics.composerBottom).toBeLessThanOrEqual(metrics.viewportHeight + 1);
      geometry.push({ width, ...metrics });
      await page.screenshot({ path: path.join(dir, `question-${width}.png`), fullPage: true });
    }
    if (!boundedPath) {
      await page.setViewportSize({ width: 640, height: 360 });
      await page.evaluate(() => { document.documentElement.style.zoom = '2'; });
      await next.scrollIntoViewIfNeeded(); await expect(next).toBeInViewport();
      await page.screenshot({ path: path.join(dir, 'question-short-zoom200.png'), fullPage: true });
      await page.evaluate(() => { document.documentElement.style.zoom = ''; });
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    let interrupted = false;
    await page.route('**/acquaintance/answers', async (route) => {
      if (!interrupted) { interrupted = true; await route.abort('failed'); } else await route.continue();
    });
    await next.click();
    await expect(page.locator('#onboarding-error')).toBeVisible(); await expect(answer).toHaveValue(text[0]);
    await saveAnswer(text[0]);
    const secondQuestion = await page.locator('#onboarding-title').innerText();
    await page.reload(); await expect(page.locator('#onboarding-title')).toHaveText(secondQuestion);
    await expect(answer).toHaveValue('');
    await saveAnswer(text[1]);
    const thirdQuestion = await page.locator('#onboarding-title').innerText();
    await page.reload(); await expect(page.locator('#onboarding-title')).toHaveText(thirdQuestion);
    await saveAnswer(text[2]);
    await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
    await page.reload(); await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
    await expect(page.locator('.onboarding-summary-answer')).toHaveText(text);
    await page.getByRole('button', { name: 'Изменить мои ответы', exact: true }).click();
    text[1] = 'Синтетическая правка второго ответа общей формой';
    await page.locator('#onboarding-edit-1').fill(text[1]);
    await page.getByRole('button', { name: 'Сохранить', exact: true }).click();
    await expect(page.locator('.onboarding-summary-answer')).toHaveText(text);
    let lostPreparationReply = false;
    await page.route('**/users/assessment/cycles/prepare', async (route) => {
      const response = await route.fetch(); // The real server commits before the response is lost.
      expect(response.status()).toBe(202); lostPreparationReply = true; await route.abort('failed');
    });
    await next.dblclick();
    await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
    await expect.poll(async () => (await snapshot()).operations).toBe(1);
    expect((await snapshot()).started).toBe(0);
    await expect.poll(() => lostPreparationReply).toBe(true);
    await page.unroute('**/users/assessment/cycles/prepare');
    await expect.poll(async () => (await savedAcquaintance()).onboarding.current_step).toBe(6);
    await page.reload(); await expect(page.locator('#onboarding-title')).toHaveText('Что такое 4К');
    await page.locator('#onboarding-next').click();
    await page.locator('#onboarding-next').click();
    // Entering readiness re-reads the committed server operation, not another prepare POST.
    await expect(page.locator('#onboarding-title')).toHaveText('Готовим вашу оценку');
    const code = (await savedAcquaintance()).preparation_operation.operation_id;
    expect(code).toMatch(/^[a-f0-9]{8}-[a-f0-9-]{27,}$/);
    await page.reload();
    await expect(page.locator('#onboarding-title')).toHaveText('Готовим вашу оценку');
    expect((await savedAcquaintance()).preparation_operation.operation_id).toBe(code);
    const second = await participantContext.newPage(); await second.goto(base);
    await expect(second.locator('#onboarding-title')).toHaveText('Готовим вашу оценку');
    expect((await snapshot()).operations).toBe(1);
    preparationReceiptRequired = fullPath;
    await page.request.post(base + '/__pytest__/release-preparation');
    step = 'real_llm_preparation';
    // The product stops automatic polling after a minute and offers an explicit
    // status check. A real provider can finish later, so exercise that UI path.
    const preparationStatusPath = base + '/users/assessment/cycles/preparation/' + encodeURIComponent(code);
    await expect.poll(async () => {
      const response = await page.request.get(preparationStatusPath);
      expect(response.ok()).toBe(true);
      return (await response.json()).status;
    }, { timeout: realProvider ? 600000 : 45000 }).toBe('completed');
    if (await page.locator('#onboarding-title').innerText() === 'Готовим вашу оценку') {
      await page.getByRole('button', { name: 'Проверить состояние' }).click();
    }
    await expect(page.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
    const preparationReceipt = fullPath
      ? await (await page.request.get(base + '/__pytest__/path-receipt')).json()
      : null;
    if (fullPath) {
      expect(preparationReceipt.run_id).toBe(runId);
      save('source-to-runtime-receipt', preparationReceipt);
      terminalPreparationReceiptSaved = isTerminalPreparationReceipt(preparationReceipt);
      await test.info().attach('superadmin-to-preparation-receipt', {
        path: path.join(dir, 'source-to-runtime-receipt.json'), contentType: 'application/json',
      });
    }
    expect(await page.locator('#onboarding-title').innerText()).toBe('Ваши кейсы подготовлены');
    if (fullPath) {
      if (state.path29.input_mode === 'published-pilot') verifyPublishedProgram(preparationReceipt, selectedRelease);
      verifyPreparation(preparationReceipt, { controlledProvider });
    }
    expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 0, operations: 1 });
    await page.reload(); await expect(page.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
    const freshContext = await pathBrowser.newContext(); extraContexts.push(freshContext);
    const fresh = await freshContext.newPage(); await fresh.goto(base);
    await fresh.locator('#email-input').fill(state.path29.participant_email);
    await fresh.locator('#request-magic-link-button').click();
    await fresh.locator('#magic-token-input').fill(state.password);
    await fresh.locator('#verify-magic-link-button').click();
    await expect(fresh.locator('#onboarding-panel')).toBeVisible();
    await expect(fresh.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
    await fresh.getByRole('button', { name: 'Посмотреть знакомство', exact: true }).click();
    await expect(fresh.locator('#onboarding-title')).toHaveText('Знакомство завершено');
    await expect(fresh.locator('.onboarding-summary-answer')).toHaveText(text);
    await fresh.getByRole('button', { name: 'Вернуться к готовности оценки', exact: true }).click();
    await expect(fresh.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
    expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 0, operations: 1 });
    await page.locator('#onboarding-home').click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    let releaseAcquaintance;
    await page.route('**/users/*/acquaintance', (route) => { releaseAcquaintance = () => route.continue(); });
    await page.locator('#assessment-action-button').click();
    await expect(page.locator('#onboarding-panel')).toBeVisible();
    await expect(page.locator('#prechat-panel')).toBeHidden();
    await expect(page.locator('#onboarding-title')).toHaveText('Загружаем знакомство');
    await expect(next).toBeDisabled();
    await expect.poll(() => typeof releaseAcquaintance).toBe('function');
    await releaseAcquaintance(); await page.unroute('**/users/*/acquaintance');
    await expect(page.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
    expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 0, operations: 1 });
    await page.screenshot({ path: path.join(dir, 'ready.png'), fullPage: true });
    if (!boundedPath) await capturePathViewports(page, dir, 'participant-ready', [
      { name: 'readiness-explanation', locator: page.locator('#onboarding-title') },
      { name: 'explicit-start', locator: next },
    ]);
    if (process.env.P4K_REMAIN01_REASSIGN === '1') {
      step = 'reassign_prepared_cycle_before_first_start';
      const oldCycleId = (await savedAcquaintance()).prepared_plan?.cycle_id;
      expect(oldCycleId).toBeTruthy();
      const organizationId = state.path29.organization_id;
      const assessmentRef = state.path29.assignment_ref || 'PATH29 browser';
      const organization = (await (await admin.request.get(base + '/users/admin/organizations')).json())
        .items.find((item) => item.id === organizationId);
      const member = organization.members.find((item) => item.user_id === participantId);
      const oldAssignmentId = member.assessment_stages[assessmentRef].assignment_id;
      expect(oldAssignmentId).toBeTruthy();
      const cancelled = await admin.request.post(base + `/users/admin/organizations/${organizationId}` +
        `/assessment-assignments/${oldAssignmentId}/cancel`, { data: { operation_id: 'remain01-cancel-' + runId } });
      expect(cancelled.status()).toBe(200);
      const reassigned = await admin.request.post(base + `/users/admin/organizations/${organizationId}/assessment-assignments`, {
        data: { user_ids: [participantId], assignment_ref: assessmentRef, operation_id: 'remain01-reassign-' + runId },
      });
      expect(reassigned.status()).toBe(200);
      const newAssignment = (await reassigned.json()).items[0];
      expect(newAssignment.status).toBe('assigned');
      expect(newAssignment.assignment_id).not.toBe(oldAssignmentId);
      let lostBReply = false;
      await page.route('**/users/assessment/cycles/prepare', async (route) => {
        const response = await route.fetch();
        expect(response.status()).toBe(202);
        lostBReply = true;
        await route.abort('failed');
      });
      await page.reload();
      await expect.poll(() => lostBReply).toBe(true);
      await page.unroute('**/users/assessment/cycles/prepare');
      await expect(page.locator('#onboarding-title')).toHaveText('Не удалось проверить готовность');
      await page.reload();
      await expect(page.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены', { timeout: 45000 });
      const newCycleId = (await savedAcquaintance()).prepared_plan?.cycle_id;
      expect(newCycleId).toBeTruthy();
      expect(newCycleId).not.toBe(oldCycleId);
      await second.reload();
      await expect(second.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
      await fresh.reload();
      await expect(fresh.locator('#onboarding-title')).toHaveText('Ваши кейсы подготовлены');
      const bStart = page.waitForResponse((response) => response.request().method() === 'POST'
        && response.url().endsWith('/users/assessment/cycles/start'));
      await next.dblclick();
      expect((await bStart).status()).toBe(201);
      await expect(page.locator('.interview-message--situation').first()).toBeVisible();
      expect(await snapshot()).toEqual({ profiles: 1, cycles: 2, started: 1, operations: 2 });
      const history = (await (await admin.request.get(base + '/users/admin/organizations')).json())
        .items.find((item) => item.id === organizationId).members.find((item) => item.user_id === participantId)
        .assessment_history;
      expect(history.some((item) => item.assignment_id === oldAssignmentId && item.cycle_id === oldCycleId)).toBe(true);
      expect(history.some((item) => item.assignment_id === newAssignment.assignment_id && item.cycle_id === newCycleId)).toBe(true);
      await admin.reload();
      await card.getByRole('button', { name: 'Участники оценки', exact: true }).click();
      await card.locator('[data-action="open-member-card"]').filter({ hasText: fullName }).click();
      const memberDialog = admin.locator('dialog.admin-member-card-dialog');
      await expect(memberDialog).toBeVisible();
      await expect(memberDialog.locator('[data-card-assignment-history]')).toContainText(oldCycleId);
      await expect(memberDialog.locator('[data-card-assignment-history]')).toContainText(newCycleId);
      await admin.keyboard.press('Escape');
      await expect(memberDialog).toBeHidden();
      const receipt = await (await page.request.get(base + '/__pytest__/path-receipt')).json();
      expect(receipt.cycle.cycle_id).toBe(newCycleId);
      expect(receipt.cycle.assignment_id).toBe(newAssignment.assignment_id);
      expect(receipt.assessment_situation.status).toBe('active');
      expect(receipt.assessment_situation.started_at).toBeTruthy();
      expect(receipt.assessment_answers).toBe(0);
      expect(receipt.sessions).toHaveLength(1);
      save('remain01-reassignment', { old_assignment_id: oldAssignmentId, new_assignment_id: newAssignment.assignment_id,
        old_cycle_id: oldCycleId, new_cycle_id: newCycleId, counts: await snapshot(),
        browser: browser.version(), provider_mode: 'disabled', answers: receipt.assessment_answers,
        assessment_situation_id: receipt.assessment_situation.assessment_situation_id });
      scenarioCompleted = true;
      return;
    }
    step = 'explicit_start_and_first_as';
    const beforeExplicitStart = await savedAcquaintance();
    const stopAtFirstAS = process.env.P4K_STOP_AFTER_FIRST_AS === '1';
    const startPath = '**/users/assessment/cycles/start';
    let acceptedStarts = 0;
    let httpStartStatus;
    if (stopAtFirstAS) {
      const prepared = beforeExplicitStart.prepared_plan;
      const pendingRuntime = await page.request.get(base + '/users/assessment/cycles/' + prepared.cycle_id + '/runtime');
      expect(pendingRuntime.status()).toBe(200);
      const pending = await pendingRuntime.json();
      expect(pending.status.remaining_seconds).toBe(prepared.plan.time_budget_seconds);
      expect(pending.current_situation).toEqual({
        assessment_situation_id: prepared.start_readiness.assessment_situation_id, status: 'admitted',
      });
      await page.route(startPath, async (route) => {
        const result = await route.fetch();
        expect(result.status()).toBe(201);
        httpStartStatus = result.status();
        acceptedStarts += 1;
        await route.abort('failed'); // The server committed; Chromium lost the receipt.
      });
      await next.dblclick();
    } else {
      const startResponse = page.waitForResponse((response) => response.request().method() === 'POST'
        && response.url().endsWith('/users/assessment/cycles/start'));
      await next.dblclick();
      httpStartStatus = (await startResponse).status();
      expect(httpStartStatus).toBe(201);
    }
    await expect(page.locator('#interview-panel')).toBeVisible();
    await expect(page.locator('.interview-message--situation').first()).toBeVisible();
    expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 1, operations: 1 });
    await page.screenshot({ path: path.join(dir, 'first-case.png'), fullPage: true });
    if (boundedPath) await capturePathViewports(page, dir, 'first-as', [
      { name: 'answer-input', locator: page.locator('#interview-textarea') },
    ], viewportOptions);
    await expect(page.locator('#interview-pause-button')).toBeHidden();
    await expect(page.locator('#interview-additional-button')).toBeHidden();
    await expect(page.locator('#interview-finish-button')).toBeHidden();
    if (!boundedPath) await capturePathViewports(page, dir, 'first-as', [
      { name: 'home', locator: page.locator('#interview-profile-button') },
      { name: 'answer-input', locator: page.locator('#interview-textarea') },
      { name: 'answer-submit', locator: page.locator('#interview-submit-button') },
    ]);
    // Resizing/reading must not start another Cycle or create assessment answers.
    expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 1, operations: 1 });
    if (stopAtFirstAS) {
      expect(acceptedStarts).toBe(1);
      await page.reload();
      await expect(page.locator('.interview-message--situation').first()).toBeVisible();
      expect(acceptedStarts).toBe(1);
      const receipt = await (await page.request.get(base + '/__pytest__/path-receipt')).json();
      expect(receipt.assessment_answers).toBe(0);
      expect(receipt.cycle.cycle_id).toBe(beforeExplicitStart.prepared_plan.cycle_id);
      expect(receipt.cycle.assignment_id).toBe(beforeExplicitStart.assignment_id);
      expect(receipt.cycle.personalized_profile_id).toBe(beforeExplicitStart.late_readiness.personalized_profile_id);
      expect(receipt.assessment_situation.assessment_situation_id).toBe(beforeExplicitStart.prepared_plan.start_readiness.assessment_situation_id);
      expect(receipt.sessions).toHaveLength(1);
      expect(receipt.sessions[0].started_at).toBeTruthy();
      save('w02-first-as-stop', { scope: 'SYNTHETIC component plan; actual browser/HTTP/SQL; no real LLM',
        start_receipt_lost: true, accepted_starts: acceptedStarts,
        assessment_answers: receipt.assessment_answers, cycle: receipt.cycle,
        assignment_lineage: receipt.assignment_lineage, plan: receipt.plan, sessions: receipt.sessions,
        assessment_situation: receipt.assessment_situation, participant_state: await snapshot() });
      scenarioCompleted = true;
      return;
    }
    const repeatedAssignment = await admin.request.post(base +
      `/users/admin/organizations/${state.path29.organization_id}/assessment-assignments`, { data: {
        user_ids: [participantId], assignment_ref: state.path29.assignment_ref || 'PATH29 browser',
        operation_id: 'post-start-replay-' + runId,
      } });
    expect(repeatedAssignment.status()).toBe(200);
    const repeatedAssignmentResult = await repeatedAssignment.json();
    expect(repeatedAssignmentResult.items[0].status).toBe('already_assigned');
    expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 1, operations: 1 });
    save('post-start-assignment-replay', { status: repeatedAssignment.status(),
      result: repeatedAssignmentResult, participant_state: await snapshot(),
      scope: fullPath ? 'real-provider PATH' : 'SYNTHETIC component plan boundary; assignment/SQL real' });
    if (!fullPath && process.env.P4K_F06_STALE_ASSIGNMENT === '1') {
      let releaseResponse;
      let committedResponse;
      const releaseGate = new Promise((resolve) => { releaseResponse = resolve; });
      const committedGate = new Promise((resolve) => { committedResponse = resolve; });
      const assignmentPath = `**/users/admin/organizations/${state.path29.organization_id}/assessment-assignments`;
      const staleReply = Number(process.env.P4K_F06_STALE_REPLY || 200);
      expect([200, 409, 500]).toContain(staleReply);
      let delayedPosts = 0;
      await admin.route(assignmentPath, async (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        delayedPosts += 1;
        const committed = await route.fetch();
        expect(committed.status()).toBe(200);
        committedResponse();
        await releaseGate;
        if (staleReply === 200) await route.fulfill({ response: committed });
        else await route.fulfill({ status: staleReply, contentType: 'application/json',
          body: JSON.stringify({ detail: staleReply === 409
            ? 'PROGRAM_ROLE_NOT_AVAILABLE' : 'SYNTHETIC_ASSIGNMENT_READBACK_FAILURE' }) });
      });
      try {
        await checkbox.check();
        await card.locator('form[data-action="assign-member-assessment"]').getByRole('button', { name: 'Назначить оценку', exact: true }).click();
        await committedGate;
        expect(delayedPosts).toBe(1);
        await admin.locator('#admin-organizations-account-name').click();
  await admin.locator('#admin-organizations-logout-button').click();
        await expect(admin.locator('#email-input')).toBeVisible();
        await admin.locator('#email-input').fill(state.path29.admin_email);
        await admin.locator('#request-magic-link-button').click();
        await admin.locator('#magic-token-input').fill(state.password);
        await admin.locator('#verify-magic-link-button').click();
        await expect(admin.locator('#admin-organizations-panel')).toBeVisible();
        await expect(admin.locator('#admin-organizations-status')).toBeHidden();
        releaseResponse();
        await admin.waitForTimeout(500);
        await expect(admin.locator('#admin-organizations-status')).toBeHidden();
        expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 1, operations: 1 });
        save('f06-stale-assignment', { delayed_posts: delayedPosts, delayed_reply_status: staleReply,
          server_effect: 'already_assigned', fresh_session_status_hidden: true,
          participant_state: await snapshot() });
      } finally {
        releaseResponse();
        await admin.unroute(assignmentPath);
      }
    }
    if (!fullPath && process.env.P4K_F06_A_B_A === '1') {
      const secondOrgId = state.path29.second_organization_id;
      expect(secondOrgId).toBeGreaterThan(0);
      const switchContext = await pathBrowser.newContext();
      extraContexts.push(switchContext);
      const switchAdmin = await switchContext.newPage();
      await switchAdmin.goto(base);
      const enterOrganization = async (email, organizationId) => {
        if (await switchAdmin.locator('#admin-organizations-panel').isVisible()) {
          await switchAdmin.locator('#admin-organizations-account-name').click();
          await switchAdmin.locator('#admin-organizations-logout-button').click();
        }
        await switchAdmin.locator('#email-input').fill(email);
        await switchAdmin.locator('#request-magic-link-button').click();
        await switchAdmin.locator('#magic-token-input').fill(state.password);
        await switchAdmin.locator('#verify-magic-link-button').click();
        await expect(switchAdmin.locator('[data-organization-id="' + organizationId + '"]')).toBeVisible();
      };
      await enterOrganization(state.path29.admin_email, state.path29.organization_id);
      const switchCard = switchAdmin.locator(`[data-organization-id="${state.path29.organization_id}"]`);
      await switchCard.getByRole('button', { name: 'Участники оценки', exact: true }).click();
      const navigationEmail = 'path29-f06-navigation@example.test';
      const switchAdd = switchCard.locator('form[data-action="add-member"]');
      await switchAdd.locator('[name="email"]').fill(navigationEmail);
      await switchAdd.locator('[name="full_name"]').fill('Синтетический участник для смены кабинета');
      await switchAdd.locator('[name="role_description"]').fill('Специалист');
      await switchAdd.getByRole('button', { name: 'Добавить', exact: true }).click();
      await expect(switchAdd.locator('[data-operation-status]')).toContainText('Участник привязан');
      const switchCheckbox = switchCard.locator('input[name="invitation_email"][value="' + navigationEmail + '"]');
      let releaseResponse, committedStatus;
      const releaseGate = new Promise((resolve) => { releaseResponse = resolve; });
      const assignmentPath = `**/users/admin/organizations/${state.path29.organization_id}/assessment-assignments`;
      const staleReply = Number(process.env.P4K_F06_A_B_A_REPLY || 200);
      expect([200, 409]).toContain(staleReply);
      let delayedPosts = 0;
      await switchAdmin.route(assignmentPath, async (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        delayedPosts += 1;
        const committed = await route.fetch();
        committedStatus = committed.status();
        await releaseGate;
        if (staleReply === 200) await route.fulfill({ response: committed });
        else await route.fulfill({ status: 409, contentType: 'application/json',
          body: JSON.stringify({ detail: 'PROGRAM_ROLE_NOT_AVAILABLE' }) });
      });
      try {
        await expect(switchCheckbox).toBeEnabled();
        await switchCheckbox.check();
        await switchCard.locator('form[data-action="assign-member-assessment"]').getByRole('button', { name: 'Назначить оценку', exact: true }).click();
        await expect.poll(() => committedStatus).toBe(200);
        await enterOrganization(state.path29.second_admin_email, secondOrgId);
        await enterOrganization(state.path29.admin_email, state.path29.organization_id);
        const statusBefore = await switchAdmin.locator('#admin-organizations-status').textContent();
        const reply = switchAdmin.waitForResponse((response) => response.request().method() === 'POST' &&
          new URL(response.url()).pathname === '/users/admin/organizations/' + state.path29.organization_id + '/assessment-assignments');
        releaseResponse();
        expect((await reply).status()).toBe(staleReply);
        await switchAdmin.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        expect(await switchAdmin.locator('#admin-organizations-status').textContent()).toBe(statusBefore);
        expect(delayedPosts).toBe(1);
        expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 1, operations: 1 });
        save('f06-a-b-a-assignment', { second_organization_id: secondOrgId,
          delayed_reply_status: staleReply, delayed_posts: delayedPosts,
          status_unchanged_after_a_b_a: true, participant_state: await snapshot() });
      } finally {
        releaseResponse();
        await switchAdmin.unroute(assignmentPath);
      }
    }
    if (!fullPath && process.env.P4K_F06_CURRENT_ERROR === '1') {
      const secondEmail = 'path29-f06-second@example.test';
      await add.locator('[name="email"]').fill(secondEmail);
      await add.locator('[name="full_name"]').fill('Второй синтетический участник F06');
      await add.locator('[name="role_description"]').fill('Синтетическая роль для проверки отказа назначения');
      await add.getByRole('button', { name: 'Добавить', exact: true }).click();
      await expect(add.locator('[data-operation-status]')).toContainText('Участник привязан');
      const secondCheckbox = card.locator(`input[name="invitation_email"][value="${secondEmail}"]`);
      await secondCheckbox.check();
      const assignmentPath = `**/users/admin/organizations/${state.path29.organization_id}/assessment-assignments`;
      let refusalPosts = 0, seededPosts = 0;
      await admin.route(assignmentPath, async (route) => {
        if (route.request().method() !== 'POST') return route.continue();
        refusalPosts += 1;
        const attempted = route.request().postDataJSON();
        const seed = await route.fetch({ postData: JSON.stringify({ ...attempted, user_ids: [participantId] }) });
        expect(seed.status()).toBe(200);
        seededPosts += 1;
        return route.continue();
      });
      try {
        await card.locator('form[data-action="assign-member-assessment"]').getByRole('button', { name: 'Назначить оценку', exact: true }).click();
        await expect(card).toContainText('Операция уже относится к другому набору участников');
        expect(refusalPosts).toBe(1);
        expect(seededPosts).toBe(1);
        expect(await snapshot()).toEqual({ profiles: 1, cycles: 1, started: 1, operations: 1 });
        save('f06-current-refusal', { refused_status: 409, refusal_posts: refusalPosts,
          server_generated_refusal: true, seeded_already_assigned_posts: seededPosts,
          feedback_visible: true, second_participant_email: secondEmail,
          participant_state: await snapshot() });
      } finally {
        await admin.unroute(assignmentPath);
      }
    }
    if (fullPath) {
      const receipt = await (await page.request.get(base + '/__pytest__/path-receipt')).json();
      expect(receipt.run_id).toBe(runId);
      const runtimeResponse = await page.request.get(base + '/users/assessment/cycles/' + receipt.cycle.cycle_id + '/runtime');
      expect(runtimeResponse.status()).toBe(200);
      const runtime = await runtimeResponse.json();
      verifyPreparation(receipt, { controlledProvider });
      expect(receipt.cycle.started_at).toBeTruthy();
      expect(receipt.sessions[0].started_at).toBeTruthy();
      expect(receipt.assessment_situation.started_at).toBeTruthy();
      expect(receipt.assessment_answers).toBe(0);
      expect(receipt.assessment_situation.assessment_situation_id)
        .toBe(preparationReceipt.assessment_situation.assessment_situation_id);
      expect(receipt.functional_generation.candidate_checksum)
        .toBe(preparationReceipt.functional_generation.candidate_checksum);
      expect(receipt.assessment_situation.snapshot_checksum)
        .toBe(preparationReceipt.assessment_situation.snapshot_checksum);
      expect(runtime.current_situation.assessment_situation_id)
        .toBe(receipt.assessment_situation.assessment_situation_id);
      expect(checksum(runtime.current_situation.participant_payload))
        .toBe(receipt.saved_checksums.participant_payload);
      const introduction = runtime.current_situation.participant_payload.introduction;
      expect(introduction).toBeTruthy();
      await expect(page.locator('.interview-message--situation').first()).toContainText(introduction);
      finalReceipt = { ...receipt, browser: browser.version(), http_start_status: httpStartStatus,
        participant_state: await snapshot(), presented_as: {
          assessment_situation_id: runtime.current_situation.assessment_situation_id,
          participant_payload_checksum: checksum(runtime.current_situation.participant_payload),
          dom_introduction_matched: true, screenshot: 'first-case.png',
        } };
      const firstHash = save('first-case-receipt', finalReceipt);
      verifyFirstCase(finalReceipt, preparationReceipt, selectedRelease, { controlledProvider });
      expect(['functional-diagnostic', 'published-pilot']).toContain(state.path29.input_mode);
      expect(receipt.program_definition.id).toBe(state.path29.program_id);
      expect(receipt.program_definition.assessment_configuration_id).toBe(state.path29.configuration_id);
      expect(receipt.program_definition.catalog_version_id).toBe(receipt.catalog.id);
      expect(receipt.assessment_configuration.catalog_version_id).toBe(receipt.catalog.id);
      if (state.path29.input_mode === 'published-pilot') {
        expect(receipt.program_definition.code).toBe('specialist_pilot');
        verifyPublishedProgram(receipt, selectedRelease);
        expect(receipt.case_versions.map((item) => item.case_id)).toEqual(
          Array.from({ length: 9 }, (_, i) => 'CASE.SPEC.' + String(i + 1).padStart(2, '0')));
      } else {
        expect(receipt.case_versions).toHaveLength(1);
        expect(receipt.case_versions[0].case_id).toBe('CASE.SPEC.02');
      }
      expect(receipt.functional_generation.present).toBe(true);
      expect(receipt.functional_generation.admitted_for_participant).toBe(true);
      expect(receipt.functional_generation.candidate_checksum).toMatch(/^[a-f0-9]{64}$/);
      const firstLink = { file: 'first-case-receipt.json', sha256: firstHash };
      save('run', { ...JSON.parse(fs.readFileSync(path.join(dir, 'run.json'), 'utf8')),
        first_case_receipt: { ...firstLink, cycle_id: receipt.cycle.cycle_id } });
      await test.info().attach('superadmin-to-first-case-readback', {
        body: JSON.stringify({ browser: browser.version(), organization_id: state.path29.organization_id,
          program_id: state.path29.program_id, participant_state: await snapshot(), assessment_answers: 0,
          source_to_runtime_receipt: finalReceipt }),
        contentType: 'application/json',
      });
      await test.info().attach('superadmin-to-first-case-first-case', {
        path: path.join(dir, 'first-case.png'), contentType: 'image/png',
      });
      if (compositeProfile) {
        step = 'complete_started_assessment_to_report';
        executionStarted = true;
        executionCycleId = receipt.cycle.cycle_id;
        const firstCaseReceipt = finalReceipt;
        let nextPostCount = 0;
        if (state.path29_hold_next) page.on('request', (request) => {
          if (request.method() === 'POST' && new URL(request.url()).pathname.endsWith('/next')) nextPostCount += 1;
        });
        const contourReceipt = await completeStartedAssessment({
          page, base, cycleId: receipt.cycle.cycle_id, runId,
          evidenceDir: dir,
          initialSituationId: receipt.assessment_situation.assessment_situation_id,
          reloadAtBoundary: controlledProvider,
          stopAfterFirstNext: controlledProvider,
          onNextAccepted: state.path29_hold_next ? async ({ operation, cycleId, situationId }) => {
            const operationId = operation.operation_id;
            expect(operationId).toBeTruthy();
            const statusPath = base + '/users/assessment/cycles/preparation/' + encodeURIComponent(operationId);
            await expect.poll(async () => (await (await fresh.request.get(statusPath)).json()).status,
              { timeout: 15000 }).toBe('running');
            await expect(page.locator('#interview-panel')).toContainText(
              'Готовим следующую ситуацию.');
            // Outlive the client's bounded wait while the real worker keeps its
            // durable running operation. No second POST may be sent by polling.
            await expect(page.getByRole('button', { name: 'Проверить состояние', exact: true }))
              .toBeEnabled({ timeout: 75000 });
            expect(nextPostCount).toBeLessThanOrEqual(1);
            expect((await (await fresh.request.get(statusPath)).json()).status).toBe('running');
            await page.locator('#interview-exit-button').click();
            await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
            await expect(page.locator('#email-input')).toBeVisible();
            await page.locator('#email-input').fill(state.path29.admin_email);
            await page.locator('#request-magic-link-button').click();
            await page.locator('#magic-token-input').fill(state.password);
            await page.locator('#verify-magic-link-button').click();
            await expect(page.locator('#interview-panel')).toBeHidden();
            try {
              const released = await fresh.request.post(base + '/__pytest__/release-next-preparation');
              expect(released.status()).toBe(200);
              await expect.poll(async () => (await (await fresh.request.get(statusPath)).json()).status,
                { timeout: 45000 }).toBe('completed');
            } finally {
              await fresh.request.post(base + '/__pytest__/release-next-preparation');
            }
            const nextRuntime = await (await fresh.request.get(base +
              '/users/assessment/cycles/' + encodeURIComponent(cycleId) + '/runtime')).json();
            expect(nextRuntime.current_situation).toBeNull();
            const nextSituationId = nextRuntime.next_presentation?.assessment_situation_id;
            expect(nextSituationId).toBeTruthy();
            expect(nextSituationId).not.toBe(situationId);
            await fresh.goto(base + '/?screen=interview&cycle_id=' + encodeURIComponent(cycleId));
            await fresh.getByRole('button', { name: 'Приступить к следующей ситуации' }).click();
            await expect.poll(async () => (await (await fresh.request.get(base +
              '/users/assessment/cycles/' + encodeURIComponent(cycleId) + '/runtime')).json())
              .current_situation?.assessment_situation_id).toBe(nextSituationId);
            expect(nextPostCount).toBeLessThanOrEqual(1);
            expect((await snapshot()).operations).toBe(2);
            expect((await page.request.get(statusPath)).status()).toBe(404);
            await expect(page.locator('#interview-panel')).toBeHidden();
            await page.screenshot({ path: path.join(dir, 'f09-late-worker-new-owner.png'), fullPage: true });
            save('f09-long-next', { operation_id: operationId, queued_or_running_readback: true,
              bounded_wait: true, next_post_count: nextPostCount,
              old_assessment_situation_id: situationId,
              next_assessment_situation_id: nextSituationId,
              new_owner_operation_status: 404, stale_interview_hidden: true });
            return { ownershipChanged: true, nextSituationId };
          } : async () => null,
          advanceWorkers: controlledProvider ? async () => {
            const drained = await fetch(base + '/__pytest__/drain-controlled-orchestration', {
              method: 'POST', signal: AbortSignal.timeout(15000),
            });
            if (!drained.ok) throw new Error('CONTROLLED_ORCHESTRATION_DRAIN_FAILED: ' + drained.status);
          } : async () => {},
        });
        contourReceipt.first_case_receipt = {
          ...firstLink,
          assessment_answers: firstCaseReceipt.assessment_answers,
        };
        if (controlledProvider) contourReceipt.provider_transport = 'controlled_fixture';
        save('execution-contour-receipt', contourReceipt);
        finalReceipt = contourReceipt;
        terminalReceiptFile = 'execution-contour-receipt.json';
        await test.info().attach('execution-contour-receipt', {
          path: path.join(dir, terminalReceiptFile), contentType: 'application/json',
        });
        if (controlledProvider) {
          expect(contourReceipt.contract).toBe('assessment-first-next/1');
          const cleanup = await page.request.post(base + '/__pytest__/terminalize-controlled-path/' +
            encodeURIComponent(receipt.cycle.cycle_id));
          expect(cleanup.status()).toBe(200);
          save('controlled-terminal-cleanup', await cleanup.json());
        }
      }
      pathBudget?.finish();
      scenarioCompleted = true;
      return;
    }
    const ownAnswer = 'Синтетический первый ответ: уточню условия и согласую следующий шаг.';
    await page.locator('#interview-textarea').fill(ownAnswer);
    const sent = page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith('/turns'));
    await page.locator('#interview-submit-button').click();
    expect((await sent).status()).toBe(200);
    await expect(page.locator('#interview-messages .own')).toContainText([ownAnswer]);
    await page.locator('#interview-profile-button').click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    await page.locator('#dashboard-panel [data-header-user-menu]').focus();
    await page.locator('#dashboard-onboarding-button').click();
    await expect(page.locator('#onboarding-panel')).toBeVisible();
    await expect(page.locator('#onboarding-title')).toHaveText('Знакомство завершено');
    await expect(page.locator('#onboarding-panel')).not.toContainText('Подготовленный план пока недоступен');
    await next.click();
    await expect(page.locator('#interview-panel')).toBeVisible();
    const afterReview = await snapshot();
    expect(afterReview.profiles).toBe(1); expect(afterReview.cycles).toBe(1); expect(afterReview.started).toBe(1);
    await test.info().attach('path29-browser-and-geometry', { body: JSON.stringify({ browser: browser.version(), geometry }), contentType: 'application/json' });
    for (const name of ['question-1440', 'question-1280', 'question-768', 'question-390', 'question-360',
      'question-320', 'question-short-zoom200', 'ready', 'first-case']) {
      if (boundedPath && !['question-1440', 'ready', 'first-case'].includes(name)) continue;
      await test.info().attach(`path29-${name}`, { path: path.join(dir, `${name}.png`), contentType: 'image/png' });
    }
    console.log('PATH29 owned screenshots and server log:', dir);
  } catch (error) {
    scenarioError = error;
    let failureReceipt;
    try {
      if (server && server.exitCode === null) {
        failureReceipt = await (await page.request.get(base + '/__pytest__/path-receipt')).json();
        save('failure-receipt', failureReceipt);
        terminalPreparationReceiptSaved ||= isTerminalPreparationReceipt(failureReceipt);
      }
    } catch { /* Startup failures may have no HTTP endpoint. */ }
    try {
      await captureFailurePage(pathBudget?.unwrap(activePage) || activePage, dir, { step, actor: activeActor });
    } catch { /* Closed or unavailable active tabs must not discard server evidence. */ }
    const preparationError = failureReceipt?.preparation_operation?.error_message;
    save('failure', { step,
      expected: step === 'real_llm_preparation' ? 'Admission конечного кандидата и сохранённая AS' : 'Согласованный шаг завершён штатно',
      actual: preparationError || error.message.replace(/\u001b\[[0-9;]*m/g, ''),
      classification: preparationError ? 'product_preparation_blocker' : 'diagnostic_assertion_or_environment_failure' });
    throw error;
  } finally {
    if (pathBudget) save('path-action-budget', { run_id: runId, ...pathBudget.receipt() });
    let terminalExecutionExportSaved = false;
    if (executionStarted) {
      try {
        if (!server || server.exitCode !== null) throw new Error('EXECUTION_SERVER_UNAVAILABLE');
        const exported = await readExecutionExport(page, base, executionCycleId, runId, dir);
        if (!terminalExecutionKnown(exported.value)) throw new Error('EXECUTION_OUTCOME_UNKNOWN');
        terminalExecutionExportSaved = true;
      } catch (exportError) {
        try {
          save('cleanup-deferred', { run_id: runId, reason: 'TERMINAL_EXECUTION_EXPORT_UNVERIFIED',
            detail: exportError.message, database_preserved: true });
        } catch { /* Preserve the DB even when diagnostic storage is unavailable. */ }
      }
    }
    try {
      if (server && server.exitCode === null) {
        const exited = new Promise((resolve) => server.once('exit', resolve)); server.kill('SIGTERM');
        await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 5000))]);
        if (server.exitCode === null) { server.kill('SIGKILL'); await exited; }
      }
    } finally {
      try {
        if (fs.existsSync(statePath)) destroyOwnedStandIfAdmitted({ executionStarted, terminalExecutionExportSaved,
          preparationReceiptRequired, terminalPreparationReceiptSaved,
          statePath, runId, save, cli });
      } catch (cleanupError) {
        if (!scenarioError) throw cleanupError;
        save('cleanup-error', { run_id: runId, reason: 'CLEANUP_FAILED',
          error_code: cleanupError.code || 'UNKNOWN' });
      }
      finally {
        const closeAll = Promise.allSettled([superContext.close(), adminContext.close(),
          participantContext.close(), ...extraContexts.map((context) => context.close())]);
        let timer;
        try {
          const closed = await Promise.race([closeAll.then((results) => results.every((result) => result.status === 'fulfilled')),
            new Promise((resolve) => { timer = setTimeout(() => resolve(false), 30000); })]);
          if (!closed) save('cleanup-error', { run_id: runId, reason: 'BROWSER_CLOSE_TIMEOUT' });
        }
        finally { clearTimeout(timer); }
      }
      if (fullPath) save('completion', { run_id: runId, status: scenarioCompleted && (!pathBudget || pathBudget.receipt().status === 'completed') ? 'completed' : 'failed',
        exit_code: scenarioCompleted && (!pathBudget || pathBudget.receipt().status === 'completed') ? 0 : 1, receipt_file: terminalReceiptFile,
        receipt_sha256: scenarioCompleted
          ? createHash('sha256').update(fs.readFileSync(path.join(dir, terminalReceiptFile))).digest('hex') : null });
    }
  }
});
