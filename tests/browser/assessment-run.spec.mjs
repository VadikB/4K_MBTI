/** №04: synthetic HTTP projections. PostgreSQL execution is checked separately. */
import { test, expect } from '@playwright/test';
import { accountMenuButton, chooseAccountItem, returnToAssessments } from './helpers/account-menu.mjs';
import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { shortProgramReport } from './fixtures/m8-report.mjs';
let server, base;
test.beforeAll(async () => {
  server = http.createServer(async (request, response) => {
    try {
      const pathname = new URL(request.url, 'http://127.0.0.1').pathname;
      const filename = path.join(process.cwd(), pathname === '/' ? 'web/index.html' : pathname);
      response.setHeader('Content-Type', ({ '.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml' })[path.extname(filename)] || 'application/octet-stream');
      response.end(await fs.readFile(filename));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  base = `http://127.0.0.1:${server.address().port}`;
});
test.afterAll(async () => { await new Promise((resolve) => server.close(resolve)); });
const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
const identity = '349922ba-831b-4b93-91fe-86f7160bbd4e';
const situation = '012e7529-2673-473e-ab0b-0c7d093d3ed4';
const nextSituation = '012e7529-2673-473e-ab0b-0c7d093d3ed5';
const failedTurn = {
  work_id: '012e7529-2673-473e-ab0b-0c7d093d3ed6', situation_id: situation,
  action_id: '012e7529-2673-473e-ab0b-0c7d093d3ed7', failure_version: 3,
};
const failedPreparation = {
  work_id: '012e7529-2673-473e-ab0b-0c7d093d3ed8', situation_id: nextSituation,
  action_id: null, failure_version: 2,
};
const savedTurnMessage = 'Синтетический ответ сохранён и ожидает обработки.';
const backgroundMessage = 'Синтетическая подготовка второй ситуации остановлена.';
const pendingMessage = 'Ответ сохранён. Ожидаем ответ собеседников.';
const ordinaryActions = ['turn', 'submit', 'finish'];
const c1RecipientOptions = {
  turn: { allowed: ['C1', 'participant'], default: ['C1'] },
  submit: { allowed: ['C1', 'participant'], default: ['C1'] },
};
const emptyRecipientOptions = {
  turn: { allowed: [], default: [] }, submit: { allowed: [], default: [] },
};

function expectRetry(command, target, position) {
  expect(command).toMatchObject({
    kind: 'retry', expected_position: position, request_id: expect.any(String), ...target,
  });
  expect(command).not.toHaveProperty('text');
  expect(command).not.toHaveProperty('recipients');
  expect(command).not.toHaveProperty('turn_id');
}

for (const width of [1440,390,320]) test(`Assessment restores same AS/draft and submits partial work at ${width}`, async ({ page }, info) => {
  await page.setViewportSize({width,height:900});
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant' };
  let draft = { version: 1, text: 'Сохранённый черновик', recipients: ['C1'] };
  let revision = 0; let submitted = false; let timer = 6600;
  const commands = [];
  const assigned={assessment_id:identity,assignment_id:1,status:'planned',route:[{id:'CASE.SPEC.03',version:'v0.7'}],timing:{time_budget_seconds:7200,calendar_window_seconds:259200}};
  const acquaintance={readiness:{status:'ready',organization_id:10,assignment_ref:'synthetic',questionnaire_revision_id:1,briefing:{organizer:'Synthetic',purpose:'Synthetic',results_usage:'Synthetic',result_recipients:'Synthetic',questions:['Q1','Q2','Q3'],consent_version:1,consent_text:'Synthetic consent'}},
    state:{answers_json:{answer_1:'A',answer_2:'B',answer_3:'C'},consent_accepted_at:'synthetic',answers_confirmed_at:'synthetic',consent_version:1},mandatory_complete:true,onboarding:{status:'completed',current_step:8},late_readiness:{status:'ready_to_prepare',personalized_profile_id:4},assigned_assessment:assigned};
  const view = () => ({ assessment_id: identity, assignment_id: 1, state: submitted ? 'collection_closed' : 'active', position: 0,
    planned_total: 1, remaining_seconds: timer, calendar_deadline: '2026-12-14T10:00:00Z', waiting_for_result: submitted,
    pending_action: null, allowed_actions: submitted ? [] : ordinaryActions, status_message: null, retry_target: null,
    current_situation: { situation_id: situation, position: 0, case_id: 'CASE.SPEC.03', case_version: 'v0.7', state: submitted ? 'closed' : 'active',
      revision, scene: 'Синтетическая сцена', assignment: 'Рабочее поручение', actors: [{ id: 'C1', name: 'Коллега', active: true }],
      default_recipients: ['C1'], recipient_options: c1RecipientOptions,
      materials: { P00: 'Вводная', M01: 'Исходный материал' }, history: [], draft } });
  await page.route('**/users/**', async (route) => {
    const request = route.request(); const pathname = new URL(request.url()).pathname;
    if (pathname === '/users/session/restore') return json(route, { authenticated: true, user, is_admin: false, dashboard: {} });
    if (pathname === '/users/8/session-bootstrap') return json(route, { user, is_admin: false, dashboard: {} });
    if (pathname === '/users/8/journey-state') return json(route, { next_action: 'show_onboarding', acquaintance, profile: { status: 'complete' }, onboarding: { status: 'completed', current_step: 8 }, assessment: { status: 'not_started' } });
    if (['/users/8/acquaintance','/users/8/acquaintance/resolve-profile'].includes(pathname)) return json(route,acquaintance);
    if (pathname === '/users/assessment/assignments/1/prepare') return json(route,assigned);
    if (pathname === '/users/8/onboarding') return json(route,{status:'completed',current_step:8});
    if (pathname === '/users/version') return json(route, { version: '2.2.1' });
    if (pathname === `/users/assessment/${identity}/runtime` || pathname.endsWith('/runtime/prepare')) return json(route, view());
    if (pathname.endsWith(`/${situation}/draft`)) {
      const { expected_version, expected_revision, ...value } = request.postDataJSON();
      expect(expected_version).toBe(draft.version);
      expect(expected_revision).toBe(revision);
      draft = { ...value, version: draft.version + 1 };
      return json(route, draft);
    }
    if (pathname.endsWith('/runtime/commands')) {
      const value = request.postDataJSON(); commands.push(value);
      expect(value.kind).toBe('submit'); expect(value.text).toBe('Частичный итог'); expect(value.recipients).toEqual(['C1']);
      expect(value.draft_version).toBe(draft.version); expect(value.draft_edit_id).toBe(draft.edit_id);
      expect(value.expected_revision).toBe(revision); revision += 1; submitted = true;
      return json(route, view());
    }
    return json(route, {}, 404);
  });
  if (width===1440) {
    await page.goto(base);
    await page.getByRole('button',{name:'Перейти к оценке',exact:true}).click();
  } else await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);
  const panel = page.locator('#assessment-run-panel');
  await expect(panel).toBeVisible(); await expect(panel.locator('textarea')).toHaveValue('Сохранённый черновик');
  await panel.locator('textarea').fill('Частичный итог');
  timer = 6500;
  await expect.poll(() => draft.text).toBe('Частичный итог');
  await panel.getByRole('button', { name: 'Проверить состояние', exact: true }).click();
  await expect(panel.locator('textarea')).toHaveValue('Частичный итог');
  await page.reload();
  await expect(panel.locator('textarea')).toHaveValue('Частичный итог');
  await page.screenshot({path:info.outputPath(`assessment-${width}.png`),fullPage:true});
  await panel.getByRole('button', { name: 'Сдать итог ситуации', exact: true }).click();
  await expect(panel.getByRole('heading', { name: 'Ответы сохранены' })).toBeVisible();
  expect(commands).toHaveLength(1);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth)).toBe(true);
  expect(await panel.locator('textarea').count()).toBe(0);
  if (width===1440) {
    let release, requested=false;
    const held=new Promise((resolve)=>{release=resolve;});
    await page.route(`**/users/assessment/${identity}/runtime`,async(route)=>{requested=true;await held;return json(route,view());});
    await panel.getByRole('button',{name:'Проверить состояние',exact:true}).click();
    await expect.poll(()=>requested).toBe(true);
    await returnToAssessments(page);
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    const before=await panel.innerHTML();release();
    await expect(panel).toBeHidden();
    expect(await panel.innerHTML()).toBe(before);
  }
});


test('Прежняя отметка research не меняет старт, повтор и завершение', async ({page}) => {
  const user = {id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant'};
  let status = 'planned'; let revision = 0; let position = 0;
  let draft = {version: 0, text: '', recipients: ['C1']};
  const commands = [];
  const view = () => {
    const failed = status === 'active' && revision === 1;
    const allowedActions = {
      planned: ['start', 'finish'], active: failed ? ['retry', 'skip', 'finish'] : ordinaryActions,
      between: ['next', 'finish'], collection_closed: [],
    };
    return { assessment_id: identity, assignment_id: 1, state: status, position,
      research: true, planned_total: 9, remaining_seconds: 7200, waiting_for_result: status === 'collection_closed',
      pending_action: failed ? { id: failedTurn.action_id, state: 'failed' } : null,
      allowed_actions: allowedActions[status], retry_target: failed ? failedTurn : null,
      status_message: failed ? 'Введённые ответы сохранены. Таймер ответов остановлен.' : null,
      current_situation: {situation_id: position ? nextSituation : situation, position, state: status === 'active' ? 'active' : 'ready', revision,
        scene: 'Сцена', assignment: 'Рабочее поручение', actors: [{id:'C1',name:'Коллега',active:true}],
        default_recipients: ['C1'], recipient_options: c1RecipientOptions,
        materials: { M03: 'Показанный абзац' }, history: [], draft} };
  };
  await page.route('**/users/**', async (route) => {
    const request = route.request(); const pathname = new URL(request.url()).pathname;
    if (pathname === '/users/session/restore') return json(route,{authenticated:true,user,is_admin:false,dashboard:{}});
    if (pathname === '/users/8/session-bootstrap') return json(route,{user,is_admin:false,dashboard:{}});
    if (pathname === '/users/8/journey-state') return json(route,{next_action:'show_dashboard',profile:{status:'complete'}});
    if (pathname.endsWith('/runtime') || pathname.endsWith('/runtime/prepare')) return json(route,view());
    if (pathname.endsWith('/draft')) {
      const value = request.postDataJSON();
      expect(value.expected_version).toBe(draft.version);
      const { text, recipients, recipient_choices, edit_id } = value;
      draft = {version:draft.version+1, text, recipients, recipient_choices, edit_id};
      return json(route,draft);
    }
    if (pathname.endsWith('/runtime/commands')) {
      const command = request.postDataJSON();
      const {kind} = command; commands.push(kind);
      if (kind === 'retry') expectRetry(command, failedTurn, 0);
      if (kind === 'start' || kind === 'next') status = 'active';
      if (kind === 'turn' || kind === 'retry') revision += 1;
      if (kind === 'submit') { status = 'between'; position += 1; }
      if (kind === 'finish') status = 'collection_closed';
      return json(route,view());
    }
    return json(route,{},404);
  });
  await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);
  const panel = page.locator('#assessment-run-panel');
  await panel.getByRole('button',{name:'Открыть ситуацию',exact:true}).click();
  await expect(panel.getByText('Показанный абзац')).toBeVisible();
  await panel.locator('textarea').fill('Синтетический черновик');
  await expect.poll(() => draft.text).toBe('Синтетический черновик');
  await page.reload();
  await expect(panel.locator('textarea')).toHaveValue('Синтетический черновик');
  await panel.getByRole('button',{name:'Отправить',exact:true}).click();
  await expect(panel.getByRole('status')).toContainText('Таймер ответов остановлен');
  await expect(panel.getByRole('button',{name:'Пропустить ситуацию и перейти дальше'})).toHaveCount(0);
  await panel.getByRole('button',{name:'Повторить обработку сохранённого шага'}).click();
  await expect(panel.getByRole('button',{name:'Сдать итог ситуации'})).toBeEnabled();
  await panel.getByRole('button',{name:'Сдать итог ситуации'}).click();
  await expect(panel.getByText('Перерыв. Таймер ответов остановлен.')).toBeVisible();
  await panel.getByRole('button',{name:'Открыть ситуацию'}).click();
  await expect(panel.getByRole('heading',{name:'Ситуация 2'})).toBeVisible();
  await panel.getByRole('button',{name:'Завершить оценку с сохранёнными ответами'}).click();
  await panel.locator('[data-confirm-action]').click();
  await expect(panel.getByRole('button',{name:'Перейти к результату'})).toBeVisible();
  await expect(panel.getByRole('link',{name:'Скачать разбор (HTML и JSON)'})).toHaveCount(0);
  expect(commands).toEqual(['start','turn','retry','submit','next','finish']);
});

test('Закрытый research скачивается из истории без запуска Assessment', async ({page}) => {
  const user = {id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant'};
  const dashboard = {current_assessments: [], completed_assessments: [{
    cycle_id: identity, title: 'Specialist 2.3 · исследовательская оценка',
    status: 'closed', status_label: 'Ответы сохранены', closed_at: '2026-12-15T12:00:00Z',
    action: 'download_research_export', button_label: 'Скачать разбор (HTML и JSON)',
  }]};
  const runtimeRequests = [];
  await page.route('**/users/**', async (route) => {
    const request = route.request();
    const pathname = new URL(request.url()).pathname;
    if (pathname === '/users/session/restore') return json(route,{authenticated:true,user,is_admin:false,dashboard});
    if (pathname === '/users/8/session-bootstrap') return json(route,{user,is_admin:false,dashboard});
    if (pathname === '/users/8/journey-state') return json(route,{next_action:'show_dashboard',profile:{status:'complete'}});
    if (pathname === `/users/assessment/${identity}/research-export`) {
      expect(request.method()).toBe('GET');
      return route.fulfill({status:200, headers:{
        'content-type':'application/zip',
        'content-disposition':'attachment; filename="assessment-research.zip"',
      }, body:'synthetic archive'});
    }
    if (pathname.includes('/runtime')) runtimeRequests.push(pathname);
    return json(route,{},404);
  });
  await page.goto(`${base}/?screen=dashboard`);
  const download = page.waitForEvent('download');
  await page.getByRole('button',{name:'Скачать разбор (HTML и JSON)'}).click();
  expect((await download).suggestedFilename()).toBe('assessment-research.zip');
  expect(runtimeRequests).toEqual([]);
});

test('S02 сохраняет запрос участника при тайм-ауте и обновляет состояние после конфликта', async ({ page }) => {
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant' };
  const draft = { version: 1, text: 'Черновик следующего хода', recipients: ['C1'] };
  const pendingPost = Promise.withResolvers();
  const closeFirst = Promise.withResolvers();
  const commands = [];
  const receipts = [];
  let actionState = 'failed';
  let submitted = false;
  let draftWrites = 0;
  const view = () => ({
    assessment_id: identity, assignment_id: 1, state: submitted ? 'collection_closed' : 'active', position: 0,
    planned_total: 1, remaining_seconds: 6600, waiting_for_result: submitted,
    pending_action: actionState ? { id: failedTurn.action_id, state: actionState } : null,
    allowed_actions: submitted ? [] : actionState === 'failed' ? ['retry', 'finish'] : actionState ? ['finish'] : ordinaryActions,
    status_message: actionState === 'failed' ? savedTurnMessage : actionState === 'pending' ? pendingMessage : null,
    retry_target: actionState === 'failed' ? failedTurn : null,
    current_situation: { situation_id: situation, position: 0, state: submitted ? 'closed' : 'active', revision: 1,
      scene: 'Сцена', assignment: 'Рабочее поручение', actors: [{ id: 'C1', name: 'Коллега', active: true }],
      default_recipients: ['C1'], recipient_options: c1RecipientOptions, materials: {}, history: [], draft },
  });
  await page.route('**/users/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const { pathname } = url;
    if (pathname === '/users/session/restore') return json(route, { authenticated: true, user, is_admin: false, dashboard: {} });
    if (pathname === '/users/8/session-bootstrap') return json(route, { user, is_admin: false, dashboard: {} });
    if (pathname === '/users/8/journey-state') return json(route, { next_action: 'show_dashboard', profile: { status: 'complete' } });
    if (pathname.endsWith('/runtime') || pathname.endsWith('/runtime/prepare')) return json(route, view());
    if (pathname.endsWith('/runtime/receipt')) {
      const request_id = url.searchParams.get('request_id');
      receipts.push(request_id);
      return json(route, { request_id, accepted: false });
    }
    if (pathname.endsWith('/draft')) {
      draftWrites += 1;
      return json(route, draft);
    }
    if (pathname.endsWith('/runtime/commands')) {
      const command = request.postDataJSON();
      commands.push(command);
      if (commands.length === 1) {
        pendingPost.resolve();
        await closeFirst.promise;
        await route.abort().catch(() => {});
        return;
      }
      if (commands.length === 2) {
        actionState = 'pending';
        return json(route, { detail: 'ASSESSMENT_NOT_RETRYABLE', runtime: view() }, 409);
      }
      expect(command.kind).toBe('submit');
      submitted = true;
      return json(route, view());
    }
    return json(route, {}, 404);
  });
  await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);
  const panel = page.locator('#assessment-run-panel');
  const retry = panel.getByRole('button', { name: 'Повторить обработку сохранённого шага' });
  const retryDelivery = panel.getByRole('button', { name: 'Повторить предыдущую отправку', exact: true });
  const submit = panel.getByRole('button', { name: 'Сдать итог ситуации' });
  await expect(retry).toBeEnabled();
  await page.clock.install();
  try {
    await retry.click();
    await pendingPost.promise;
    await page.clock.fastForward(30_050);
    await expect.poll(() => receipts).toEqual([commands[0].request_id]);
    await retryDelivery.click();
    await expect(panel.getByRole('status')).toContainText('Условия повтора изменились.');
  } finally {
    closeFirst.resolve();
  }
  await expect(retry).toHaveCount(0);
  await expect(submit).toBeDisabled();
  await expect(panel.getByRole('textbox', { name: 'Ваш ответ' })).toHaveValue(draft.text);
  expect(commands).toHaveLength(2);
  expectRetry(commands[0], failedTurn, 0);
  expect(commands[1]).toEqual(commands[0]);
  expect(receipts).toEqual([commands[0].request_id, commands[0].request_id]);
  expect(draftWrites).toBe(0);
  actionState = null;
  await panel.getByRole('button', { name: 'Проверить состояние' }).click();
  await submit.click();
  await expect(panel.getByRole('heading', { name: 'Ответы сохранены' })).toBeVisible();
  expect(commands[2].request_id).not.toBe(commands[0].request_id);
});

const savedTurnText = 'Синтетический сохранённый ход';
const draftText = 'Несохранённый итог не входит в повтор хода';
const preparingMessage = 'Готовим материалы первой ситуации.';

function participantView({ position = 0, attempt = null, background = false, presented = true,
  state = 'active', situationState = state, closeReason = null, revision = 2,
  actions = ordinaryActions, message = null, target = null, savedTurn = Boolean(attempt),
  draft = { version: 1, text: draftText, recipients: ['C1'] }, history, caseId,
  actors = [{ id: 'C1', name: 'Коллега', active: true }], recipientOptions = c1RecipientOptions } = {}) {
  return {
    assessment_id: identity, assignment_id: 1, position, state, planned_total: 2,
    remaining_seconds: closeReason === 'time_budget' ? 0 : 6600,
    waiting_for_result: state === 'collection_closed', close_reason: closeReason,
    allowed_actions: actions, status_message: message, retry_target: target,
    pending_action: attempt ? { id: failedTurn.action_id, state: attempt } : null,
    problems: background ? [{ stage: 'review', position_number: 2,
      message: backgroundMessage, allowed_actions: ['retry_saved_step'] }] : [],
    current_situation: {
      situation_id: position ? nextSituation : situation, position, state: situationState, revision, case_id: caseId,
      admission_status: presented || situationState === 'ready' ? 'admitted' : null,
      scene: presented ? `Синтетическая сцена ${position + 1}` : null,
      assignment: presented ? 'Рабочее поручение' : null,
      actors: presented ? actors : [],
      default_recipients: presented ? recipientOptions.turn.default : [],
      recipient_options: presented ? recipientOptions : emptyRecipientOptions,
      materials: presented ? { P00: `Синтетический материал ${position + 1}` } : {},
      draft: presented ? draft : {},
      history: history ?? (presented && savedTurn ? [{
        id: 'saved-turn', kind: 'turn', author: 'participant', recipients: ['C1'], text: savedTurnText,
      }] : []),
    },
  };
}

async function openMockRun(page, handleRuntime, {
  dashboard = {}, assignedAssessment = null, userId = 8, runId = identity, retired = false, structured = false,
} = {}) {
  const user = { id: userId, email: 'synthetic@example.test', full_name: 'Synthetic participant' };
  const runtimePath = `/users/assessment/${runId}/runtime`;
  await page.route('**/users/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const { pathname } = url;
    if (pathname === '/users/session/restore') return json(route, { authenticated: true, user, is_admin: false, dashboard });
    if (pathname === '/users/' + userId + '/session-bootstrap') return json(route, { user, is_admin: false, dashboard });
    if (pathname === '/users/' + userId + '/journey-state') return json(route, { next_action: 'show_dashboard', profile: { status: 'complete' } });
    if (pathname === '/users/' + userId + '/acquaintance' && assignedAssessment) return json(route, { assigned_assessment: assignedAssessment });
    if (pathname === runtimePath || pathname.startsWith(`${runtimePath}/`)) {
      return handleRuntime(route, pathname.slice(runtimePath.length), url.searchParams);
    }
    return json(route, {}, 404);
  });
  await page.goto(`${base}/?screen=assessment-run&assessment_id=${runId}`);
  const panel = page.locator('#assessment-run-panel');
  const refresh = panel.getByRole('button', { name: 'Проверить состояние', exact: true });
  if (retired) await expect(panel.getByRole('status')).toContainText('больше недоступна для прохождения');
  else if (structured) await expect(panel).toHaveClass(/assessment-run-written/);
  else await expect(refresh).toBeVisible();
  return { panel, refresh };
}

async function openParticipant(page, initial, onCommand = () => {}) {
  let view = initial;
  let nextRead;
  const commands = [];
  const { panel, refresh } = await openMockRun(page, async (route, suffix) => {
    const request = route.request();
    if (suffix === '/prepare') return json(route, view);
    if (suffix === '' && request.method() === 'GET') {
      if (!nextRead) return json(route, view);
      const { started, release, sent, snapshot } = nextRead;
      nextRead = null;
      started.resolve();
      try {
        await release.promise;
        await json(route, snapshot);
      } finally {
        sent.resolve();
      }
      return;
    }
    if (suffix === '/commands' && request.method() === 'POST') {
      const command = request.postDataJSON();
      commands.push(command);
      view = onCommand(command) ?? view;
      return json(route, { accepted: true, request_id: command.request_id });
    }
    if (suffix.endsWith('/draft') && request.method() === 'PUT') {
      const { text, recipients, recipient_choices, expected_version, edit_id } = request.postDataJSON();
      return json(route, { text, recipients, recipient_choices, version: expected_version + 1, edit_id });
    }
    return json(route, {}, 404);
  });
  return {
    panel, commands, refresh,
    setView(newView) { view = newView; },
    holdNextRead(snapshot) {
      const started = Promise.withResolvers();
      const release = Promise.withResolvers();
      const sent = Promise.withResolvers();
      nextRead = { snapshot, started, release, sent };
      return { started: started.promise, release: release.resolve, sent: sent.promise };
    },
  };
}

test('U01 скрывает материалы первой AS до допуска и предъявления', async ({ page }) => {
  const active = participantView();
  const participant = await openParticipant(page, participantView({
    state: 'preparing', presented: false, actions: ['finish'], message: preparingMessage, revision: 1,
  }), () => active);
  const { panel, commands } = participant;
  await expect(panel.getByRole('status')).toHaveText(preparingMessage);
  await expect(panel.locator('[data-assessment-material]')).toHaveCount(0);
  await expect(panel.getByRole('textbox', { name: 'Ваш ответ' })).toHaveCount(0);

  participant.setView(participantView({ state: 'ready', presented: false, actions: ['start', 'finish'], revision: 1 }));
  await participant.refresh.click();
  const open = panel.getByRole('button', { name: 'Открыть ситуацию', exact: true });
  await expect(open).toBeVisible();
  await expect(panel.locator('[data-assessment-material]')).toHaveCount(0);
  await expect(panel.getByRole('textbox', { name: 'Ваш ответ' })).toHaveCount(0);
  expect(commands).toEqual([]);

  await open.click();
  await expect(panel.getByRole('heading', { name: 'Ситуация 1' })).toBeVisible();
  await expect(panel.getByText('Синтетический материал 1')).toBeVisible();
  await expect(panel.getByRole('button', { name: 'Отправить', exact: true })).toBeEnabled();
  expect(commands.map(({ kind }) => kind)).toEqual(['start']);
});

test('U01 применяет разрешения сервера, а фоновая проблема отсутствует в статусе', async ({ page }) => {
  const pending = participantView({ attempt: 'pending', background: true, actions: ['finish'], message: pendingMessage });
  const participant = await openParticipant(page, participantView({ background: true, actions: ['submit', 'finish'] }),
    () => pending);
  const { panel, commands } = participant;
  const turn = panel.getByRole('button', { name: 'Отправить', exact: true });
  const submit = panel.getByRole('button', { name: 'Сдать итог ситуации', exact: true });
  await expect(turn).toBeDisabled();
  await expect(submit).toBeEnabled();
  await expect(panel.locator('[role=status]')).toBeEmpty();

  participant.setView(participantView({ background: true }));
  await participant.refresh.click();
  await expect(turn).toBeEnabled();
  await expect(panel.locator('[role=status]')).toBeEmpty();
  await expect(panel.locator('[data-command=retry]')).toHaveCount(0);
  await turn.click();
  await expect(panel.getByRole('status')).toHaveText(pendingMessage);
  expect(commands.map(({ kind }) => kind)).toEqual(['turn']);

  await expect(turn).toBeDisabled();
  await expect(submit).toBeDisabled();
  await panel.getByRole('textbox', { name: 'Ваш ответ' }).press('Enter');
  participant.setView({ ...pending, remaining_seconds: 6500 });
  await participant.refresh.click();
  await expect(panel.locator('[data-timer]')).toContainText('109 мин.');
  expect(commands.map(({ kind }) => kind)).toEqual(['turn']);
});

for (const backgroundFirst of [true, false]) {
  test(`U01 адресно восстанавливает две AS, сначала ${backgroundFirst ? 'фоновая' : 'текущая'}`, async ({ page }) => {
    const failed = participantView({ background: true, attempt: 'failed', actions: ['retry', 'finish'],
      message: savedTurnMessage, target: failedTurn });
    const recovered = participantView({ background: !backgroundFirst, savedTurn: true });
    const transitionFailure = participantView({ position: 1, state: 'between', situationState: 'failed', presented: false,
      background: true, actions: ['retry', 'finish'], message: backgroundMessage, target: failedPreparation });
    const second = participantView({ position: 1 });
    const participant = await openParticipant(page, failed, (command) => {
      if (command.kind === 'submit') return transitionFailure;
      return command.work_id === failedTurn.work_id ? recovered : second;
    });
    const { panel, commands } = participant;
    const retry = panel.getByRole('button', { name: 'Повторить обработку сохранённого шага', exact: true });
    const turn = panel.getByRole('button', { name: 'Отправить', exact: true });
    const submit = panel.getByRole('button', { name: 'Сдать итог ситуации', exact: true });
    const editor = panel.getByRole('textbox', { name: 'Ваш ответ' });
    const savedTurn = panel.getByText(savedTurnText, { exact: true });
    await expect(retry).toBeEnabled();
    await expect(turn).toBeDisabled();
    await expect(submit).toBeDisabled();
    await expect(panel.getByRole('status')).toHaveText(savedTurnMessage);
    await expect(savedTurn).toHaveCount(1);
    await expect(editor).toHaveValue(draftText);
    await editor.press('Enter');

    if (backgroundFirst) {
      participant.setView({ ...failed, problems: [], remaining_seconds: 6500 });
      await participant.refresh.click();
      await expect(panel.locator('[data-timer]')).toContainText('109 мин.');
      await expect(panel.getByRole('heading', { name: 'Ситуация 1' })).toBeVisible();
      await expect(panel.getByRole('status')).toHaveText(savedTurnMessage);
      await expect(turn).toBeDisabled();
      await expect(submit).toBeDisabled();
    }
    expect(commands).toEqual([]);

    await retry.click();
    await expect(turn).toBeEnabled();
    await expect(submit).toBeEnabled();
    await expect(retry).toHaveCount(0);
    await expect(panel.locator('[role=status]')).toBeEmpty();
    await expect(savedTurn).toHaveCount(1);
    expect(commands).toHaveLength(1);
    expectRetry(commands[0], failedTurn, 0);

    if (!backgroundFirst) {
      await submit.click();
      await expect(panel.getByRole('status')).toHaveText(backgroundMessage);
      await expect(panel.locator('[data-assessment-material]')).toHaveCount(0);
      await expect(turn).toHaveCount(0);
      await retry.click();
      await expect(panel.getByRole('heading', { name: 'Ситуация 2' })).toBeVisible();
      await expect(panel.getByText('Синтетический материал 2')).toBeVisible();
      expect(commands.map(({ kind }) => kind)).toEqual(['retry', 'submit', 'retry']);
      expectRetry(commands[2], failedPreparation, 1);
    }
  });
}

test('U01 не возвращает предыдущую AS после запоздалого GET', async ({ page }) => {
  const old = participantView();
  const participant = await openParticipant(page, old);
  const { panel, commands } = participant;
  const held = participant.holdNextRead(old);
  try {
    await participant.refresh.click();
    await held.started;
    participant.setView(participantView({ position: 1 }));
    await participant.refresh.click();
    await expect(panel.getByRole('heading', { name: 'Ситуация 2' })).toBeVisible();
  } finally {
    held.release();
  }
  await held.sent;
  // Give the browser a rendering cycle after receiving the stale response.
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(panel.getByRole('heading', { name: 'Ситуация 2' })).toBeVisible();
  await expect(panel.getByText('Синтетический материал 2')).toBeVisible();
  await expect(panel.getByRole('heading', { name: 'Ситуация 1' })).toHaveCount(0);
  expect(commands).toEqual([]);
});

for (const closeReason of ['time_budget', 'calendar_deadline', 'assignment_revoked']) {
  test(`U01 закрывает действия при завершении ${closeReason}`, async ({ page }) => {
    const { panel, commands } = await openParticipant(page, participantView({
      state: 'collection_closed', situationState: 'closed', closeReason, actions: [],
    }));
    await expect(panel.getByRole('heading', { name: 'Ответы сохранены' })).toBeVisible();
    await expect(panel.locator('[data-command]')).toHaveCount(0);
    expect(commands).toEqual([]);
  });
}

const firstAnswer = 'Уточните допустимый срок исполнения.';
const newerAnswer = 'Добавлю оценку срока после проверки.';
const deadline = '2027-01-03T10:00:00Z';
const emptyDraft = { version: 0 };

function controlsRuntime(initial = participantView({ revision: 0, draft: emptyDraft })) {
  const receipts = new Map();
  const requests = { commands: [], receipts: [], drafts: [], reads: [] };
  const backend = {
    view: structuredClone({ ...initial, calendar_deadline: deadline }),
    requests,
    accept(command) {
      const current = backend.view.current_situation;
      const draft = current.draft;
      const savedAudience = draft.recipient_choices?.[command.kind] ?? draft.recipients;
      const matchesDraft = (draft.edit_id ? draft.edit_id === command.draft_edit_id : draft.version === command.draft_version)
        && draft.text === command.text && JSON.stringify(savedAudience) === JSON.stringify(command.recipients);
      const history = [...current.history, {
        id: command.turn_id, kind: 'turn', author: 'participant', text: command.text, recipients: command.recipients,
      }];
      receipts.set(command.request_id, { request_id: command.request_id, accepted: true, kind: command.kind });
      backend.view = { ...backend.view, pending_action: { id: failedTurn.action_id, state: 'pending' },
        allowed_actions: ['finish'], status_message: pendingMessage,
        current_situation: { ...current, revision: current.revision + 1, history,
          draft: { ...(matchesDraft ? emptyDraft : draft), version: draft.version + 1 } } };
      return { accepted: true, action_id: failedTurn.action_id, state: 'pending' };
    },
    saveDraft(value) {
      const current = backend.view.current_situation;
      if (value.expected_revision !== current.revision || value.expected_version !== current.draft.version) return null;
      const { text, recipients, recipient_choices, edit_id } = value;
      current.draft = { text, recipients, recipient_choices, edit_id, version: current.draft.version + 1 };
      return current.draft;
    },
    read: (route) => json(route, backend.view),
    receipt: (route, requestId) => json(route, receipts.get(requestId) ?? { request_id: requestId, accepted: false }),
    submit: (route, command) => json(route, backend.accept(command)),
    draft: (route, value) => {
      const saved = backend.saveDraft(value);
      return saved ? json(route, saved) : json(route, { detail: 'DRAFT_VERSION_CONFLICT' }, 409);
    },
    handle(route, suffix, query) {
      const request = route.request();
      if (suffix === '/prepare' && request.method() === 'POST') return json(route, backend.view);
      if (suffix === '' && request.method() === 'GET') {
        requests.reads.push(null);
        return backend.read(route);
      }
      if (suffix === '/receipt' && request.method() === 'GET') {
        const request_id = query.get('request_id');
        requests.receipts.push(request_id);
        return backend.receipt(route, request_id);
      }
      if (suffix === '/commands' && request.method() === 'POST') {
        const command = request.postDataJSON();
        requests.commands.push({ command, body: request.postData() });
        return backend.submit(route, command);
      }
      if (suffix.endsWith('/draft') && request.method() === 'PUT') {
        const value = request.postDataJSON();
        requests.drafts.push(value);
        return backend.draft(route, value);
      }
      return json(route, {}, 404);
    },
  };
  return backend;
}

async function openControls(page, backend, session) {
  const { panel, refresh } = await openMockRun(page, backend.handle, session);
  return {
    panel, refresh, button: (kind) => panel.locator(`[data-command="${kind}"]`),
    audience: (kind) => panel.locator(`[data-audience="${kind}"]`),
    editor: panel.getByRole('textbox', { name: 'Ваш ответ' }),
    history: panel.locator('[data-assessment-role="own"] p'),
    verify: panel.getByRole('button', {
      name: session?.structured ? 'Проверить статус' : 'Проверить отправку', exact: true,
    }),
    retryDelivery: panel.getByRole('button', { name: 'Повторить предыдущую отправку', exact: true }),
  };
}

function expectDraftScope(command, draft, revision) {
  expect(command).toMatchObject({ situation_id: situation, expected_position: 0, expected_revision: revision,
    draft_version: draft.version, draft_edit_id: draft.edit_id, text: draft.text });
}

for (const kind of ['turn', 'submit']) {
  for (const committed of [false, true]) {
    test(`U02 обрыв ${kind} ${committed ? 'после' : 'до'} commit проверяет исходную квитанцию`, async ({ page }) => {
      const backend = controlsRuntime();
      const entered = Promise.withResolvers();
      const release = Promise.withResolvers();
      backend.submit = async (route, command) => {
        if (backend.requests.commands.length > 1) return json(route, backend.accept(command));
        if (committed) backend.accept(command);
        entered.resolve();
        await release.promise;
        return route.abort('connectionreset');
      };
      const ui = await openControls(page, backend);
      await ui.editor.fill(firstAnswer);
      await expect.poll(() => backend.view.current_situation.draft.text).toBe(firstAnswer);
      const sentDraft = structuredClone(backend.view.current_situation.draft);
      try {
        await ui.button(kind).click();
        await entered.promise;
        await ui.editor.fill(newerAnswer);
      } finally {
        release.resolve();
      }
      const [first] = backend.requests.commands;
      expectDraftScope(first.command, sentDraft, 0);
      await expect.poll(() => backend.requests.receipts).toEqual([first.command.request_id]);

      if (committed) {
        await expect(ui.history).toHaveText([firstAnswer]);
        await expect(ui.verify).toHaveCount(0);
        expect(backend.requests.commands).toHaveLength(1);
      } else {
        await expect(ui.verify).toBeEnabled();
        expect(backend.requests.commands).toHaveLength(1);
        await ui.retryDelivery.click();
        await expect(ui.history).toHaveText([firstAnswer]);
        expect(backend.requests.receipts).toEqual([first.command.request_id, first.command.request_id]);
        expect(backend.requests.commands).toEqual([first, first]);
      }
      await expect(ui.editor).toHaveValue(newerAnswer);
      await expect.poll(() => backend.view.current_situation.draft.text).toBe(newerAnswer);
      await expect(ui.button('turn')).toBeDisabled();
      await expect(ui.button('submit')).toBeDisabled();
      await expect(ui.panel.getByRole('status')).toContainText(pendingMessage);
    });
  }

  test(`U02 финальный 409 ${kind} перечитывает состояние и разрешает точный retry`, async ({ page }) => {
    // Exclude the periodic poll as the reason the blocked state appears after the conflict.
    await page.addInitScript(() => {
      const interval = window.setInterval;
      window.setInterval = (callback, delay, ...args) => interval(callback, delay === 3000 ? 60000 : delay, ...args);
    });
    const backend = controlsRuntime();
    backend.submit = (route, command) => {
      const current = backend.view.current_situation;
      if (command.kind === kind) {
        backend.view = { ...backend.view, allowed_actions: ['retry', 'finish'], retry_target: failedTurn,
          status_message: savedTurnMessage, pending_action: { id: failedTurn.action_id, state: 'failed' },
          current_situation: { ...current, revision: 1, history: [{
            id: 'existing-turn', kind: 'turn', author: 'participant', text: firstAnswer, recipients: ['C1'],
          }] } };
        return json(route, { detail: 'ASSESSMENT_ACTION_PENDING' }, 409);
      }
      backend.view = { ...backend.view, allowed_actions: ordinaryActions, retry_target: null,
        status_message: null, pending_action: null };
      return json(route, { recovery_receipt: { request_id: command.request_id, ...failedTurn, status: 'queued' } });
    };
    const ui = await openControls(page, backend);
    await ui.editor.fill(newerAnswer);
    await ui.button(kind).click();
    await expect(ui.button('retry')).toBeEnabled();
    await expect(ui.editor).toHaveValue(newerAnswer);
    await expect(ui.history).toHaveText([firstAnswer]);
    expect(backend.requests.reads.length).toBeGreaterThan(0);
    expect(backend.requests.receipts).toEqual([]);
    expect(backend.requests.commands.map(({ command }) => command.kind)).toEqual([kind]);

    await ui.button('retry').click();
    await expect(ui.button('turn')).toBeEnabled();
    await expect(ui.button('retry')).toHaveCount(0);
    await expect(ui.editor).toHaveValue(newerAnswer);
    await expect(ui.history).toHaveText([firstAnswer]);
    const [{ command: rejected }, { command: retry }] = backend.requests.commands;
    expectRetry(retry, failedTurn, 0);
    expect(retry.expected_revision).toBe(1);
    expect(retry.request_id).not.toBe(rejected.request_id);
    expect(backend.requests.commands).toHaveLength(2);
  });
}

test('U02 двойной клик принимает один ответ и очищает только его текст', async ({ page }) => {
  const backend = controlsRuntime();
  const release = Promise.withResolvers();
  backend.submit = async (route, command) => {
    await release.promise;
    return json(route, backend.accept(command));
  };
  const ui = await openControls(page, backend);
  await ui.editor.fill(firstAnswer);
  try {
    await ui.button('turn').dblclick();
    await expect.poll(() => backend.requests.commands).toHaveLength(1);
  } finally {
    release.resolve();
  }
  await expect(ui.history).toHaveText([firstAnswer]);
  await expect(ui.editor).toHaveValue('');
  await expect(ui.button('submit')).toBeDisabled();
  await expect(ui.panel.getByRole('status')).toContainText(pendingMessage);
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.receipts).toEqual([]);
});

test('U02 после отказа PUT читает состояние, сохраняет новую правку и отправляет retry', async ({ page }) => {
  const initial = participantView({ revision: 1, draft: emptyDraft, attempt: 'failed', target: failedTurn,
    actions: ['retry', 'finish'], message: savedTurnMessage });
  const backend = controlsRuntime(initial);
  const save = backend.draft;
  backend.draft = (route, value) => backend.requests.drafts.length === 1
    ? json(route, { detail: 'SYNTHETIC_DRAFT_FAILURE' }, 503) : save(route, value);
  backend.submit = (route, command) => {
    backend.view = { ...backend.view, allowed_actions: ordinaryActions, retry_target: null,
      status_message: null, pending_action: null };
    return json(route, { recovery_receipt: { request_id: command.request_id, ...failedTurn, status: 'queued' } });
  };
  const ui = await openControls(page, backend);
  const putFailed = page.waitForResponse(response => response.request().method() === 'PUT' && response.status() === 503);
  await ui.editor.fill(firstAnswer);
  await putFailed;
  backend.view.remaining_seconds = 6400;
  await ui.refresh.click();
  await expect(ui.panel.locator('[data-timer]')).toContainText('107 мин.');
  await expect(ui.editor).toHaveValue(firstAnswer);
  await ui.button('retry').click();
  await expect(ui.button('turn')).toBeEnabled();
  await expect(ui.editor).toHaveValue(firstAnswer);

  await ui.editor.fill(newerAnswer);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(newerAnswer);
  const [failedDraft, savedDraft] = backend.requests.drafts;
  expect(failedDraft).toMatchObject({ text: firstAnswer, expected_revision: 1, expected_version: 0, edit_id: expect.any(String) });
  expect(savedDraft).toMatchObject({ text: newerAnswer, expected_revision: 1, expected_version: 0, edit_id: expect.any(String) });
  expect(savedDraft.edit_id).not.toBe(failedDraft.edit_id);
  await expect(ui.editor).toHaveValue(newerAnswer);
  await expect(ui.history).toHaveText([savedTurnText]);
  expect(backend.requests.commands).toHaveLength(1);
  expectRetry(backend.requests.commands[0].command, failedTurn, 0);
});

test('U02 запоздалый GET не возвращает принятый текст и не стирает позднюю правку', async ({ page }) => {
  const backend = controlsRuntime();
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  const sent = Promise.withResolvers();
  let holdNextRead = false;
  backend.read = async (route) => {
    if (!holdNextRead) return json(route, backend.view);
    holdNextRead = false;
    const old = structuredClone(backend.view);
    entered.resolve();
    try {
      await release.promise;
      await json(route, old);
    } finally {
      sent.resolve();
    }
  };
  const ui = await openControls(page, backend);
  await ui.editor.fill(firstAnswer);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(firstAnswer);
  try {
    holdNextRead = true;
    await ui.refresh.click();
    await entered.promise;
    await ui.button('turn').click();
    await expect(ui.history).toHaveText([firstAnswer]);
    await expect(ui.editor).toHaveValue('');
    await ui.editor.fill(newerAnswer);
  } finally {
    release.resolve();
  }
  await sent.promise;
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(ui.history).toHaveText([firstAnswer]);
  await expect(ui.editor).toHaveValue(newerAnswer);
  await expect(ui.button('submit')).toBeDisabled();
  expect(backend.requests.commands).toHaveLength(1);
});

test('U02 запоздалый PUT сохраняет новую правку с её собственным edit_id', async ({ page }) => {
  const backend = controlsRuntime();
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  const put = backend.draft;
  backend.draft = async (route, value) => {
    if (backend.requests.drafts.length > 1) return put(route, value);
    const saved = backend.saveDraft(value);
    entered.resolve();
    await release.promise;
    return json(route, saved);
  };
  const ui = await openControls(page, backend);
  try {
    await ui.editor.fill(firstAnswer);
    await entered.promise;
    await ui.editor.fill(newerAnswer);
    await expect(ui.editor).toHaveValue(newerAnswer);
  } finally {
    release.resolve();
  }
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(newerAnswer);
  await expect(ui.editor).toHaveValue(newerAnswer);
  const [old, latest] = backend.requests.drafts;
  expect(old).toMatchObject({ expected_revision: 0, expected_version: 0, text: firstAnswer, edit_id: expect.any(String) });
  expect(latest).toMatchObject({ expected_revision: 0, expected_version: 1, text: newerAnswer, edit_id: expect.any(String) });
  expect(latest.edit_id).not.toBe(old.edit_id);
});

test('U02 новый отказ получает новый ключ повтора без нового хода', async ({ page }) => {
  const initial = participantView({ revision: 1, draft: emptyDraft, attempt: 'failed',
    target: failedTurn, actions: ['retry', 'finish'], message: savedTurnMessage });
  const newFailure = { ...failedTurn, failure_version: failedTurn.failure_version + 1 };
  const backend = controlsRuntime(initial);
  backend.submit = (route, command) => {
    if (backend.requests.commands.length === 1) {
      backend.view = { ...backend.view, retry_target: newFailure, remaining_seconds: 6400 };
      return json(route, { detail: 'ASSESSMENT_RECOVERY_SCOPE_CONFLICT', runtime: backend.view }, 409);
    }
    backend.view = { ...backend.view, allowed_actions: ordinaryActions, retry_target: null,
      status_message: null, pending_action: null };
    return json(route, { recovery_receipt: { request_id: command.request_id, ...newFailure, status: 'queued' } });
  };
  const ui = await openControls(page, backend);
  const timer = ui.panel.locator('[data-timer]');
  const visibleDeadline = (await timer.innerText()).split('Срок: ')[1];
  expect(visibleDeadline).toBeTruthy();
  await ui.button('retry').click();
  await expect(timer).toContainText('107 мин.');
  await ui.button('retry').click();
  await expect(ui.button('turn')).toBeEnabled();
  await expect(ui.history).toHaveText([savedTurnText]);
  const [{ command: rejected }, { command: next }] = backend.requests.commands;
  expectRetry(rejected, failedTurn, 0);
  expectRetry(next, newFailure, 0);
  expect(next.request_id).not.toBe(rejected.request_id);
  await expect(timer).toContainText(`Срок: ${visibleDeadline}`);
  expect(backend.requests.commands).toHaveLength(2);
  expect(backend.requests.receipts).toEqual([]);
});

test('U02 две вкладки сохраняют отклонённую правку и одну принятую реплику', async ({ page, context }) => {
  const backend = controlsRuntime();
  const old = structuredClone(backend.view);
  const otherPage = await context.newPage();
  const releaseDraft = Promise.withResolvers();
  const put = backend.draft;
  backend.draft = async (route, value) => {
    // Let this scenario exercise the command rejection while the PUT outcome is unknown.
    if (route.request().frame().page() === otherPage) await releaseDraft.promise;
    return put(route, value);
  };
  backend.read = (route) => json(route, route.request().frame().page() === otherPage
    && backend.requests.commands.length < 2 ? old : backend.view);
  backend.submit = (route, command) => backend.requests.commands.length === 1
    ? json(route, backend.accept(command)) : json(route, { detail: 'ASSESSMENT_ACTION_PENDING' }, 409);
  const first = await openControls(page, backend);
  const second = await openControls(otherPage, backend);
  await first.editor.fill(firstAnswer);
  await first.button('turn').click();
  await expect(first.history).toHaveText([firstAnswer]);

  try {
    await second.editor.fill(newerAnswer);
    await second.button('submit').click();
    await expect(second.history).toHaveText([firstAnswer]);
  } finally {
    releaseDraft.resolve();
  }
  await expect(second.editor).toHaveValue(newerAnswer);
  await expect(second.button('submit')).toBeDisabled();
  expect(backend.requests.commands).toHaveLength(2);
  const [{ command: accepted }, { command: rejected }] = backend.requests.commands;
  expect(rejected.expected_revision).toBe(accepted.expected_revision);
  expect(rejected.request_id).not.toBe(accepted.request_id);
  expect(backend.requests.receipts).toEqual([]);
});

test('U02 штатный опрос отражает внешнее восстановление и истечение времени', async ({ page }) => {
  const initial = participantView({ revision: 1, draft: emptyDraft, attempt: 'failed',
    target: failedTurn, actions: ['retry', 'finish'], message: savedTurnMessage });
  const backend = controlsRuntime(initial);
  const ui = await openControls(page, backend);
  await expect(ui.button('retry')).toBeEnabled();
  backend.view = { ...backend.view, remaining_seconds: 6358, allowed_actions: ordinaryActions,
    retry_target: null, pending_action: null, status_message: null };
  await expect(ui.panel.locator('[data-timer]')).toContainText('106 мин.', { timeout: 8000 });
  await expect(ui.history).toHaveText([savedTurnText]);
  await expect(ui.button('retry')).toHaveCount(0);
  backend.view = { ...backend.view, state: 'collection_closed', close_reason: 'time_budget',
    remaining_seconds: 0, allowed_actions: [], waiting_for_result: true };
  await expect(ui.panel.getByRole('heading', { name: 'Ответы сохранены' })).toBeVisible({ timeout: 8000 });
  await expect(ui.editor).toHaveCount(0);
  expect(backend.requests.commands).toEqual([]);
  expect(backend.requests.receipts).toEqual([]);
});

const specialistCustomer = { id: 'customer', name: 'Заказчик', active: true };
const passiveAuthor = { id: 'draft_author', name: 'Автор черновика', active: true };
const specialistRecipients = {
  turn: { allowed: ['customer', 'participant'], default: ['customer'] },
  submit: { allowed: ['customer', 'participant'], default: ['participant'] },
};

function specialistView({ draft = emptyDraft, ...values } = {}) {
  return participantView({ caseId: 'CASE.SPEC.01', revision: 0, actors: [specialistCustomer, passiveAuthor],
    recipientOptions: specialistRecipients, draft, ...values });
}

async function expectAudience(ui, kind, allowed, checked) {
  const fieldset = ui.audience(kind);
  await expect(fieldset.getByText(kind === 'turn' ? 'Адресаты хода' : 'Получатели итога', { exact: true })).toBeVisible();
  const values = (selector) => fieldset.locator(selector).evaluateAll(inputs => inputs.map(input => input.value).sort());
  await expect.poll(() => values('input[type=checkbox]')).toEqual([...allowed].sort());
  await expect.poll(() => values('input[type=checkbox]:checked')).toEqual([...checked].sort());
}

for (const kind of ['turn', 'submit']) {
  test(`U03 SPEC.01 сохраняет разные адреса после reload и отправляет точный ${kind}`, async ({ page }) => {
    const backend = controlsRuntime(specialistView());
    const ui = await openControls(page, backend);
    await expectAudience(ui, 'turn', ['customer', 'participant'], ['customer']);
    await expectAudience(ui, 'submit', ['customer', 'participant'], ['participant']);
    await expect(ui.audience('turn').getByRole('checkbox', { name: 'Себе', exact: true })).toBeEnabled();
    await expect(ui.audience('submit').getByRole('checkbox', { name: 'Письменный итог', exact: true })).toBeChecked();
    await expect(ui.panel.locator('input[value="draft_author"]')).toHaveCount(0);

    const written = ui.audience('submit').getByRole('checkbox', { name: 'Письменный итог', exact: true });
    await written.uncheck();
    await written.check();
    await ui.editor.fill(firstAnswer);
    await expect.poll(() => backend.view.current_situation.draft).toMatchObject({
      text: firstAnswer, recipient_choices: { turn: ['customer'], submit: ['participant'] },
    });
    await page.reload();
    await expect(ui.editor).toHaveValue(firstAnswer);
    await expectAudience(ui, 'turn', ['customer', 'participant'], ['customer']);
    await expectAudience(ui, 'submit', ['customer', 'participant'], ['participant']);

    await ui.button(kind).click();
    await expect(ui.history).toHaveText([firstAnswer]);
    expect(backend.requests.commands).toHaveLength(1);
    expect(backend.requests.commands[0].command).toMatchObject({ kind, situation_id: situation, text: firstAnswer,
      recipients: kind === 'turn' ? ['customer'] : ['participant'] });
  });
}

for (const recipients of [['draft_author'], ['customer', 'draft_author'], ['outsider']]) {
  test(`U03 требует явного выбора для прежнего черновика ${recipients.join('+')}`, async ({ page }) => {
    const selection = recipients.length > 1
      ? { recipient_choices: { turn: recipients, submit: ['participant'] } }
      : { recipients };
    const backend = controlsRuntime(specialistView({ draft: { version: 4, text: firstAnswer, ...selection } }));
    const ui = await openControls(page, backend);
    const customer = ui.audience('turn').getByRole('checkbox', { name: 'Заказчик', exact: true });
    await expect(ui.editor).toHaveValue(firstAnswer);
    await expect(ui.button('turn')).toBeDisabled();
    await expect(ui.audience('turn').getByText('Прежний список недоступен. Выберите получателей заново.')).toBeVisible();
    await expect(ui.panel.locator('input[value="draft_author"], input[value="outsider"]')).toHaveCount(0);
    if (recipients.length === 1) await expect(customer).not.toBeChecked();
    expect(backend.requests.drafts).toEqual([]);
    expect(backend.requests.commands).toEqual([]);

    if (recipients.includes('outsider')) {
      await ui.audience('turn').getByRole('button', { name: 'Очистить прежний выбор', exact: true }).click();
      await expect(customer).not.toBeChecked();
      await expect(ui.editor).toHaveValue(firstAnswer);
      expect(backend.requests.commands).toEqual([]);
    }
    if (await customer.isChecked()) await customer.uncheck();
    await customer.check();
    await expect(ui.button('turn')).toBeEnabled();
    await ui.button('turn').click();
    await expect(ui.history).toHaveText([firstAnswer]);
    expect(backend.requests.commands).toHaveLength(1);
    expect(backend.requests.commands[0].command).toMatchObject({ kind: 'turn', text: firstAnswer, recipients: ['customer'] });
  });
}

const groupActors = [
  { id: 'C1', name: 'Первый собеседник', active: true },
  { id: 'C2', name: 'Второй собеседник', active: true },
  { id: 'C3', name: 'Третий собеседник', active: true },
];
const groupOptions = {
  turn: { allowed: ['C1', 'C2', 'C3'], default: ['C1'] },
  submit: { allowed: ['participant', 'C3'], default: ['participant'] },
};

test('U03 смена AS восстанавливает только права и умолчания новой ситуации', async ({ page }) => {
  const previous = participantView({ revision: 0, caseId: 'CASE.SPEC.03', draft: emptyDraft,
    actors: groupActors, recipientOptions: groupOptions });
  const backend = controlsRuntime(previous);
  const ui = await openControls(page, backend);
  await ui.audience('turn').getByRole('checkbox', { name: 'Первый собеседник', exact: true }).uncheck();
  await ui.audience('turn').getByRole('checkbox', { name: 'Второй собеседник', exact: true }).check();
  await ui.audience('submit').getByRole('checkbox', { name: 'Третий собеседник', exact: true }).check();
  await ui.editor.fill(firstAnswer);
  await expectAudience(ui, 'turn', ['C1', 'C2', 'C3'], ['C2']);
  await expectAudience(ui, 'submit', ['C3', 'participant'], ['C3', 'participant']);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(firstAnswer);

  backend.view = participantView({ position: 1, revision: 0, caseId: 'CASE.SPEC.06', draft: emptyDraft,
    actors: groupActors, recipientOptions: {
      turn: { allowed: ['C2', 'C3'], default: ['C3'] }, submit: { allowed: ['C3', 'participant'], default: ['participant'] },
    } });
  await ui.refresh.click();
  await expect(ui.panel.getByRole('heading', { name: 'Ситуация 2' })).toBeVisible();
  await expect(ui.editor).toHaveValue('');
  await expectAudience(ui, 'turn', ['C2', 'C3'], ['C3']);
  await expectAudience(ui, 'submit', ['C3', 'participant'], ['participant']);
  expect(backend.requests.commands).toEqual([]);
});

for (const [caseId, rowId] of [['CASE.SPEC.02', 'facilitator'], ['CASE.SPEC.07', 'facilitator'], ['CASE.STUD.02', 'FACILITATOR']]) {
  test(`U03 ${caseId} сохраняет точный идентификатор ведущего`, async ({ page }) => {
    const backend = controlsRuntime(participantView({ revision: 0, caseId, draft: emptyDraft,
      actors: [{ id: rowId, name: 'Ведущий', active: true }], recipientOptions: {
        turn: { allowed: [rowId], default: [rowId] }, submit: { allowed: ['participant'], default: ['participant'] },
      } }));
    const ui = await openControls(page, backend);
    await expectAudience(ui, 'turn', [rowId], [rowId]);
    await expectAudience(ui, 'submit', ['participant'], ['participant']);
    await ui.editor.fill(firstAnswer);
    await ui.button('turn').click();
    await expect(ui.history).toHaveText([firstAnswer]);
    expect(backend.requests.commands).toHaveLength(1);
    expect(backend.requests.commands[0].command.recipients).toEqual([rowId]);
  });
}

test('U03 индивидуальный и групповой ход отправляют только выбранных собеседников', async ({ page }) => {
  const backend = controlsRuntime(participantView({ revision: 0, caseId: 'CASE.SPEC.03', draft: emptyDraft,
    actors: groupActors, recipientOptions: groupOptions }));
  const ui = await openControls(page, backend);
  await expectAudience(ui, 'turn', ['C1', 'C2', 'C3'], ['C1']);
  await ui.editor.fill(firstAnswer);
  await ui.button('turn').click();
  await expect(ui.history).toHaveText([firstAnswer]);
  backend.view = { ...backend.view, allowed_actions: ordinaryActions, status_message: null, pending_action: null };
  await ui.refresh.click();
  await expect(ui.button('turn')).toBeEnabled();

  await ui.audience('turn').getByRole('checkbox', { name: 'Первый собеседник', exact: true }).uncheck();
  await ui.audience('turn').getByRole('checkbox', { name: 'Второй собеседник', exact: true }).check();
  await ui.audience('turn').getByRole('checkbox', { name: 'Третий собеседник', exact: true }).check();
  await ui.editor.fill(newerAnswer);
  await ui.button('turn').click();
  await expect(ui.history).toHaveText([firstAnswer, newerAnswer]);
  expect(backend.requests.commands.map(({ command }) => [...command.recipients].sort())).toEqual([['C1'], ['C2', 'C3']]);
});

test('U03 серверный отказ оставляет текст и требует выбора после смены прав на той же AS', async ({ page }) => {
  const backend = controlsRuntime(specialistView());
  backend.submit = (route, command) => {
    if (backend.requests.commands.length > 1) return json(route, backend.accept(command));
    backend.view.current_situation.recipient_options = {
      ...specialistRecipients, turn: { allowed: ['participant'], default: ['participant'] },
    };
    return json(route, { detail: 'ASSESSMENT_AUDIENCE_INVALID' }, 409);
  };
  const ui = await openControls(page, backend);
  await ui.editor.fill(firstAnswer);
  await ui.button('turn').click();
  const self = ui.audience('turn').getByRole('checkbox', { name: 'Себе', exact: true });
  await expect(ui.audience('turn').getByRole('checkbox', { name: 'Заказчик', exact: true })).toHaveCount(0);
  await expect(self).not.toBeChecked();
  await expect(ui.editor).toHaveValue(firstAnswer);
  await expect(ui.button('turn')).toBeDisabled();
  await expect(ui.panel.getByRole('status')).toContainText(/адресат|выберите|получател/i);
  expect(backend.requests.commands).toHaveLength(1);

  await self.check();
  await ui.button('turn').click();
  await expect(ui.history).toHaveText([firstAnswer]);
  const [{ command: rejected }, { command: accepted }] = backend.requests.commands;
  expect(rejected.recipients).toEqual(['customer']);
  expect(accepted.recipients).toEqual(['participant']);
  expect(accepted.request_id).not.toBe(rejected.request_id);
});

for (const accepted of [true, false]) {
  test(`U03 после смены AS чтение квитанции ${accepted ? 'принятой' : 'недоставленной'} команды сохраняет исходную адресацию`, async ({ page }) => {
    const backend = controlsRuntime(specialistView());
    backend.submit = (route, command) => {
      if (backend.requests.commands.length > 1) return json(route, { detail: 'ASSESSMENT_POSITION_CONFLICT' }, 409);
      if (accepted) backend.accept(command);
      backend.view = participantView({ position: 1, revision: 0, caseId: 'CASE.SPEC.03', draft: emptyDraft,
        actors: groupActors, recipientOptions: groupOptions });
      return route.abort('connectionreset');
    };
    const ui = await openControls(page, backend);
    await ui.editor.fill(firstAnswer);
    await ui.button('turn').click();
    await expect(ui.panel.getByRole('heading', { name: 'Ситуация 2' })).toBeVisible();
    await expectAudience(ui, 'turn', ['C1', 'C2', 'C3'], ['C1']);
    const [original] = backend.requests.commands;
    expect(original.command).toMatchObject({ expected_position: 0, expected_revision: 0, situation_id: situation,
      recipients: ['customer'], text: firstAnswer });
    await expect(ui.verify).toHaveCount(0);
    expect(backend.requests.receipts).toEqual(Array(accepted ? 1 : 2).fill(original.command.request_id));
    expect(backend.requests.commands).toEqual([original]);
    await expect(ui.editor).toHaveValue('');
    await expect(ui.history).toHaveCount(0);
  });
}

const localConflictAnswer = 'Проверю сроки вместе с коллегами.';
const editedConflictAnswer = 'Проверю сроки и предложу два варианта.';
const latestSavedAnswer = 'Сроки изменились после разговора с заказчиком.';
const assignedSession = {
  dashboard: { current_assessments: [{ title: 'Синтетическое назначение участника', status: 'active',
    action: 'start', button_label: 'Продолжить оценку' }] },
  assignedAssessment: { assessment_id: identity, assignment_id: 1, status: 'active' },
};

async function openDraftTabs(page, context) {
  // The tabs must both open version zero before either observes a new server version.
  await context.addInitScript(() => {
    const interval = window.setInterval;
    window.setInterval = (callback, delay, ...args) => interval(callback, delay === 3000 ? 60000 : delay, ...args);
  });
  const backend = controlsRuntime(specialistView());
  const otherPage = await context.newPage();
  const first = await openControls(page, backend);
  const second = await openControls(otherPage, backend, assignedSession);
  await expect(first.editor).toHaveValue('');
  await expect(second.editor).toHaveValue('');
  await first.editor.fill(firstAnswer);
  await expect.poll(() => backend.view.current_situation.draft).toMatchObject({ version: 1, text: firstAnswer });
  const saved = structuredClone(backend.view.current_situation.draft);
  const localVariant = second.panel.locator('[data-draft-variant="local"]');
  const savedVariant = second.panel.locator('[data-draft-variant="saved"]');
  const keep = second.panel.getByRole('button', { name: 'Оставить мой вариант', exact: true });
  const adopt = second.panel.getByRole('button', { name: 'Использовать сохранённый вариант', exact: true });
  return { backend, first, second, otherPage, saved, localVariant, savedVariant, keep, adopt };
}

async function rejectStaleDraft(ui, page) {
  const rejected = page.waitForResponse(response => response.request().method() === 'PUT' && response.status() === 409);
  await ui.editor.fill(localConflictAnswer);
  await rejected;
}

test('ADM-PATH-02 две вкладки блокируют отправку при 409 и сохраняют текст до явного CAS', async ({ page, context }) => {
  const { backend, first, second, otherPage, saved, localVariant, savedVariant, keep } = await openDraftTabs(page, context);
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  const read = backend.read;
  backend.read = async (route) => {
    if (route.request().frame().page() === otherPage) {
      entered.resolve();
      await release.promise;
    }
    return read(route);
  };
  backend.view.remaining_seconds = 6400;
  backend.view.status_message = 'Синтетическое уведомление состояния оценки.';
  try {
    await rejectStaleDraft(second, otherPage);
    await entered.promise;
    await expect.soft(second.button('turn'), 'Новый ход запрещён уже после 409, пока GET ещё не вернулся').toBeDisabled({ timeout: 800 });
    await expect.soft(second.button('submit'), 'Сдача итога запрещена уже после 409, пока GET ещё не вернулся').toBeDisabled({ timeout: 800 });
    await expect(second.refresh).toBeEnabled();
    expect(backend.requests.commands).toEqual([]);
  } finally {
    release.resolve();
  }
  await expect(second.panel.locator('[data-timer]')).toContainText('107 мин.');
  expect(backend.requests.drafts[1]).toMatchObject({ expected_version: 0, expected_revision: 0, text: localConflictAnswer });

  const unexpectedSave = otherPage.waitForResponse(response => response.request().method() === 'PUT' && response.ok())
    .then(() => structuredClone(backend.view.current_situation.draft));
  await second.editor.fill(editedConflictAnswer);
  const overwritten = await Promise.race([
    unexpectedSave,
    expect(localVariant).toContainText(editedConflictAnswer).then(() => null),
  ]);
  expect(overwritten, 'Дополнительный ввод не должен молча перезаписывать сохранённый в другой вкладке вариант').toBeNull();
  await expect(localVariant.getByText('Ваш вариант', { exact: true })).toBeVisible();
  await expect(savedVariant.getByText('Сохранённый вариант', { exact: true })).toBeVisible();
  await expect(savedVariant).toContainText(firstAnswer);
  await expect(second.panel.getByText(backend.view.status_message, { exact: false })).toBeVisible();
  await second.audience('turn').getByRole('checkbox', { name: 'Себе', exact: true }).check();
  await second.audience('submit').getByRole('checkbox', { name: 'Заказчик', exact: true }).check();
  await expect(localVariant).toContainText('Себе');
  await expect(savedVariant).toContainText('Письменный итог');
  expect(backend.view.current_situation.draft).toEqual(saved);
  expect(backend.requests.drafts).toHaveLength(2);

  await first.editor.fill(latestSavedAnswer);
  await expect.poll(() => backend.view.current_situation.draft).toMatchObject({ version: 2, text: latestSavedAnswer });
  const enteredAgain = Promise.withResolvers();
  const releaseAgain = Promise.withResolvers();
  backend.read = async (route) => {
    if (route.request().frame().page() === otherPage) {
      enteredAgain.resolve();
      await releaseAgain.promise;
    }
    return read(route);
  };
  try {
    await keep.click();
    await enteredAgain.promise;
    await expect(localVariant).toBeVisible();
    await expect(savedVariant).toBeVisible();
    await expect(savedVariant).toContainText(firstAnswer);
    await expect(keep).toBeDisabled();
  } finally {
    releaseAgain.resolve();
  }
  await expect(savedVariant).toContainText(latestSavedAnswer);
  await expect(second.editor).toHaveValue(editedConflictAnswer);
  expect(backend.requests.drafts).toHaveLength(4);
  expect(backend.requests.drafts[3]).toMatchObject({ expected_version: 1, expected_revision: 0, text: editedConflictAnswer });
  expect(backend.view.current_situation.draft).toMatchObject({ version: 2, text: latestSavedAnswer });
  await expect(second.button('submit')).toBeDisabled();

  await keep.click();
  await expect(keep).toHaveCount(0);
  expect(backend.requests.drafts).toHaveLength(5);
  expect(backend.requests.drafts[4]).toMatchObject({ expected_version: 2, expected_revision: 0, text: editedConflictAnswer });
  expect(backend.view.current_situation.draft).toMatchObject({ version: 3, text: editedConflictAnswer,
    recipient_choices: { turn: ['customer', 'participant'], submit: ['customer', 'participant'] } });
  await expect(second.button('submit')).toBeEnabled();
  expect(backend.requests.commands).toEqual([]);
});

test('ADM-PATH-02 две вкладки восстанавливают оба варианта после reload и проверяют сохранённую редакцию', async ({ page, context }) => {
  const { backend, first, second, otherPage, localVariant, savedVariant, adopt } = await openDraftTabs(page, context);
  backend.view.remaining_seconds = 6400;
  await rejectStaleDraft(second, otherPage);
  await expect(second.panel.locator('[data-timer]')).toContainText('107 мин.');
  await otherPage.reload();
  await expect(second.editor, 'Перезагрузка должна вернуть несохранённый текст этой вкладки').toHaveValue(localConflictAnswer);
  await expect(localVariant).toContainText(localConflictAnswer);
  await expect(savedVariant).toContainText(firstAnswer);
  await expect(second.button('turn')).toBeDisabled();
  expect(backend.requests.drafts).toHaveLength(2);

  await returnToAssessments(otherPage);
  const dashboard = otherPage.locator('#dashboard-panel');
  await dashboard.getByRole('button', { name: 'Продолжить оценку', exact: true }).click();
  await expect(second.editor).toHaveValue(localConflictAnswer);
  await expect(localVariant).toContainText(localConflictAnswer);
  await expect(savedVariant).toContainText(firstAnswer);
  expect(backend.requests.drafts).toHaveLength(2);

  await first.audience('submit').getByRole('checkbox', { name: 'Заказчик', exact: true }).check();
  const savedWithLeadingNewline = '\n' + latestSavedAnswer;
  await first.editor.fill(savedWithLeadingNewline);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(savedWithLeadingNewline);
  const writes = backend.requests.drafts.length;
  await adopt.click();
  await expect(savedVariant).toContainText(latestSavedAnswer);
  await expect(localVariant).toContainText(localConflictAnswer);
  await expect(second.editor).toHaveValue(localConflictAnswer);
  await expect(second.button('turn')).toBeDisabled();

  await adopt.click();
  await expect(adopt).toHaveCount(0);
  await expect(second.editor).toHaveValue(savedWithLeadingNewline);
  await expectAudience(second, 'turn', ['customer', 'participant'], ['customer']);
  await expectAudience(second, 'submit', ['customer', 'participant'], ['customer', 'participant']);
  await expect(second.button('turn')).toBeEnabled();
  expect(backend.requests.drafts).toHaveLength(writes);
  expect(backend.requests.commands).toEqual([]);
});

test('ADM-PATH-02 GET обнаруживает конфликт с несохранённым вводом до ответа PUT', async ({ page, context }) => {
  const { backend, second, otherPage, saved, localVariant, savedVariant, adopt } = await openDraftTabs(page, context);
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  const put = backend.draft;
  backend.draft = async (route, value) => {
    entered.resolve();
    await release.promise;
    return put(route, value);
  };
  const stalePut = otherPage.waitForResponse(response => response.request().method() === 'PUT' && response.status() === 409);
  try {
    await second.editor.fill(localConflictAnswer);
    await entered.promise;
    await second.editor.fill(editedConflictAnswer);
    await second.refresh.click();
    await expect(localVariant).toContainText(editedConflictAnswer);
    await expect(savedVariant).toContainText(firstAnswer);
    await expect(second.button('turn')).toBeDisabled();
  } finally {
    release.resolve();
  }
  await stalePut;
  await adopt.click();
  await expect(second.editor).toHaveValue(firstAnswer);
  expect(backend.view.current_situation.draft).toEqual(saved);
  expect(backend.requests.drafts).toHaveLength(2);
});

test('ADM-PATH-02 при конфликте сохраняет исходную квитанцию через reload и повторяет запрос только после выбора', async ({ page, context }) => {
  const { backend, second, otherPage, localVariant, savedVariant, keep } = await openDraftTabs(page, context);
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  const put = backend.draft;
  backend.draft = async (route, value) => {
    entered.resolve();
    await release.promise;
    return put(route, value);
  };
  const submit = backend.submit;
  backend.submit = (route, command) => backend.requests.commands.length === 1
    ? route.abort('connectionreset') : submit(route, command);
  const stalePut = otherPage.waitForResponse(response => response.request().method() === 'PUT' && response.status() === 409);
  try {
    await second.editor.fill(localConflictAnswer);
    await entered.promise;
    await second.button('turn').click();
    await expect(localVariant).toContainText(localConflictAnswer);
    await expect(savedVariant).toContainText(firstAnswer);
    const [original] = backend.requests.commands;
    expect(original.command).toMatchObject({ kind: 'turn', text: localConflictAnswer, request_id: expect.any(String) });
    expect(backend.requests.receipts).toEqual([original.command.request_id]);
    await expect(second.button('turn')).toBeDisabled();
    await second.verify.click();
    await expect.poll(() => backend.requests.receipts).toEqual([original.command.request_id, original.command.request_id]);
    await expect(second.verify).toBeEnabled();
    expect(backend.requests.commands).toEqual([original]);
  } finally {
    release.resolve();
  }
  await stalePut;
  await otherPage.reload();
  await expect(second.verify).toBeEnabled();
  await expect(second.editor).toHaveValue(localConflictAnswer);
  await expect(savedVariant).toContainText(firstAnswer);
  await expect(second.button('turn')).toBeDisabled();
  await keep.click();
  await expect(keep).toHaveCount(0);
  const [original] = backend.requests.commands;
  expect(backend.requests.commands).toEqual([original]);
  await second.retryDelivery.click();
  await expect(second.history).toHaveText([localConflictAnswer]);
  expect(backend.requests.commands).toEqual([original, original]);
  expect(backend.requests.receipts).toEqual(Array(3).fill(original.command.request_id));
});

test('ADM-PATH-02 при отказе в доступе скрывает черновики даже после запоздалого успешного GET', async ({ page, context }) => {
  const { backend, second, otherPage, localVariant, savedVariant } = await openDraftTabs(page, context);
  await rejectStaleDraft(second, otherPage);
  await expect(localVariant).toBeVisible();
  await expect(savedVariant).toBeVisible();
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  let revoked = false;
  backend.read = async (route) => {
    if (revoked) return json(route, { detail: 'ASSESSMENT_NOT_FOUND' }, 403);
    const snapshot = structuredClone(backend.view);
    entered.resolve();
    await release.promise;
    return json(route, snapshot);
  };
  const staleRead = otherPage.waitForResponse(response => response.url().endsWith('/runtime') && response.ok());
  try {
    await second.refresh.click();
    await entered.promise;
    revoked = true;
    await second.refresh.click();
    await expect(second.panel.getByRole('status')).toContainText('Оценка недоступна.');
    await expect(second.editor).toHaveCount(0);
  } finally {
    release.resolve();
  }
  await staleRead;
  await otherPage.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(second.panel.getByRole('status')).toContainText('Оценка недоступна.');
  await expect(second.editor).toHaveCount(0);
  await expect(second.panel).not.toContainText(localConflictAnswer);
  await expect(second.panel).not.toContainText(firstAnswer);
  expect(backend.requests.drafts).toHaveLength(2);
  expect(backend.requests.commands).toEqual([]);
});

for (const choice of ['saved', 'local']) {
  for (const committed of [false, true]) {
    test(`ADM-PATH-02 AC-R1 ${choice} сохраняет выбор при потере POST ${committed ? 'после' : 'до'} commit`, async ({ page, context }) => {
      const { backend, second, otherPage, localVariant, savedVariant, keep, adopt } = await openDraftTabs(page, context);
      const draftStarted = Promise.withResolvers();
      const releaseDraft = Promise.withResolvers();
      const postStarted = Promise.withResolvers();
      const releasePost = Promise.withResolvers();
      const put = backend.draft;
      backend.draft = async (route, value) => {
        draftStarted.resolve();
        await releaseDraft.promise;
        return put(route, value);
      };
      const submit = backend.submit;
      backend.submit = async (route, command) => {
        if (backend.requests.commands.length > 1) return submit(route, command);
        if (committed) backend.accept(command);
        postStarted.resolve();
        await releasePost.promise;
        return route.abort('connectionreset');
      };
      const receipt = backend.receipt;
      backend.receipt = (route, id) => committed && backend.requests.receipts.length === 1
        ? route.abort('connectionreset') : receipt(route, id);
      const customer = second.audience('turn').getByRole('checkbox', { name: 'Заказчик', exact: true });
      const self = second.audience('turn').getByRole('checkbox', { name: 'Себе', exact: true });
      const stalePut = otherPage.waitForResponse(response => response.request().method() === 'PUT' && response.status() === 409);
      try {
        await self.check();
        await draftStarted.promise;
        await customer.uncheck();
        await second.editor.fill(localConflictAnswer);
        await second.button('turn').click();
        await postStarted.promise;
        await customer.check();
        await second.editor.fill(editedConflictAnswer);
      } finally {
        releasePost.resolve();
      }
      try {
        await expect.poll(() => backend.requests.receipts.length).toBe(1);
        await expect(second.verify).toBeEnabled();
        await second.refresh.click();
        await expect(localVariant).toContainText(editedConflictAnswer);
        await expect(savedVariant).toContainText(firstAnswer);
        await expect(second.button('turn')).toBeDisabled();
      } finally {
        releaseDraft.resolve();
      }
      await stalePut;
      const resolution = choice === 'saved' ? adopt : keep;
      await resolution.click();
      await expect(resolution).toHaveCount(0);
      const selectedText = choice === 'saved' ? firstAnswer : editedConflictAnswer;
      const selectedRecipients = choice === 'saved' ? ['customer'] : ['customer', 'participant'];
      await expect(second.editor).toHaveValue(selectedText);
      await expectAudience(second, 'turn', ['customer', 'participant'], selectedRecipients);
      const [original] = backend.requests.commands;
      expect(original.command).toMatchObject({ kind: 'turn', text: localConflictAnswer, recipients: ['participant'], request_id: expect.any(String) });
      expect(backend.requests.commands).toEqual([original]);

      if (!committed) {
        const replayedBySend = otherPage.waitForRequest(request => request.method() === 'POST' && request.url().endsWith('/runtime/commands'))
          .then(request => request.postDataJSON());
        await second.button('turn').dispatchEvent('click');
        const implicitReply = await Promise.race([replayedBySend, expect(second.verify).toBeEnabled().then(() => null)]);
        expect(implicitReply, 'Обычная отправка не должна повторить исходный текст и адресатов после выбора черновика').toBeNull();
        await expect(second.button('turn')).toBeDisabled();
      }

      await second.verify.click();
      await expect.poll(() => backend.requests.receipts.length).toBe(2);
      if (committed) {
        await expect(second.history).toHaveText([localConflictAnswer]);
        await expect(second.verify).toHaveCount(0);
        expect(backend.requests.commands).toEqual([original]);
      } else {
        await expect(second.verify).toBeEnabled();
        expect(backend.requests.commands).toEqual([original]);
        await expect(second.history).toHaveCount(0);
        const preview = second.panel.locator('[data-pending-command]');
        await expect(preview.locator('[data-pending-text]')).toHaveText(localConflictAnswer);
        await expect(preview.locator('[data-pending-recipients]')).toHaveText('Себе');
        await second.retryDelivery.click();
        await expect(second.history).toHaveText([localConflictAnswer]);
        expect(backend.requests.commands).toEqual([original, original]);
      }
      expect(backend.requests.receipts.every(id => id === original.command.request_id)).toBe(true);
      await expect(second.editor).toHaveValue(selectedText);
      await expectAudience(second, 'turn', ['customer', 'participant'], selectedRecipients);
      await expect(second.panel.locator('[data-assessment-role="own"]')).toContainText('participant');
    });
  }
}

for (const status of [409, 422, 401, 403, 404, 'network', 200]) {
  test(`ADM-PATH-02 AC-R2 поздний POST ${status} не меняет редактор после повторного открытия`, async ({ page }) => {
    const backend = controlsRuntime(specialistView());
    const postStarted = Promise.withResolvers();
    const releasePost = Promise.withResolvers();
    backend.draft = (route) => json(route, { detail: 'SYNTHETIC_DRAFT_UNAVAILABLE' }, 503);
    backend.submit = async (route, command) => {
      postStarted.resolve();
      await releasePost.promise;
      if (status === 'network') return route.abort('connectionreset');
      if (status === 200) return json(route, backend.accept(command));
      return json(route, { detail: 'SYNTHETIC_OLD_COMMAND_REJECTED' }, status);
    };
    const ui = await openControls(page, backend, assignedSession);
    const commandRequest = request => request.method() === 'POST' && request.url().endsWith('/runtime/commands');
    const latePost = status === 'network' ? page.waitForEvent('requestfailed', commandRequest)
      : page.waitForResponse(response => commandRequest(response.request()) && response.status() === status);
    try {
      await ui.editor.fill(localConflictAnswer);
      await ui.button('turn').click();
      await postStarted.promise;
      await returnToAssessments(page);
      await page.locator('#dashboard-panel').getByRole('button', { name: 'Продолжить оценку', exact: true }).click();
      await expect(ui.editor).toHaveValue(localConflictAnswer);
      await ui.audience('turn').getByRole('checkbox', { name: 'Себе', exact: true }).check();
      const currentDraftFailed = page.waitForResponse(response => response.status() === 503 &&
        response.request().method() === 'PUT' && response.request().postDataJSON().text === editedConflictAnswer);
      await ui.editor.fill(editedConflictAnswer);
      await currentDraftFailed;
      await expect(ui.editor).toHaveValue(editedConflictAnswer);
      await expect(ui.verify).toBeEnabled();
    } finally {
      releasePost.resolve();
    }
    const outcome = await latePost;
    if (status !== 'network') await outcome.finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await expect(ui.editor).toHaveValue(editedConflictAnswer);
    await expect(ui.verify).toBeEnabled();
    expect(backend.requests.receipts).toEqual([]);
    expect(backend.requests.commands).toHaveLength(1);
    await page.reload();
    await expect(ui.editor, 'Запоздалая команда из предыдущего открытия экрана не должна переписать восстановленную правку').toHaveValue(editedConflictAnswer);
    await expectAudience(ui, 'turn', ['customer', 'participant'], ['customer', 'participant']);
    await expect(ui.verify).toBeEnabled();
    expect(backend.requests.commands).toHaveLength(1);
  });
}

test('ADM-PATH-02 AC-R1 повторно сверяет квитанцию после обнаружения принятого хода', async ({ page }) => {
  const backend = controlsRuntime(specialistView());
  let original;
  backend.submit = (route, command) => {
    original = command;
    return route.abort('connectionreset');
  };
  const read = backend.read;
  backend.read = (route) => {
    if (original && backend.requests.receipts.length === 1 && backend.view.current_situation.revision === 0) {
      backend.accept(original);
    }
    return read(route);
  };
  const ui = await openControls(page, backend);
  await ui.editor.fill(localConflictAnswer);
  await ui.button('turn').click();
  await expect(ui.history).toHaveText([localConflictAnswer]);
  await expect(ui.verify).toHaveCount(0);
  expect(backend.requests.receipts).toEqual([original.request_id, original.request_id]);
  expect(backend.requests.commands).toHaveLength(1);
});

test('ADM-PATH-02 AC-R2 поздний POST после выхода не восстанавливает локальные данные', async ({ page }) => {
  const backend = controlsRuntime(specialistView());
  const entered = Promise.withResolvers();
  const release = Promise.withResolvers();
  backend.draft = (route) => json(route, { detail: 'SYNTHETIC_DRAFT_UNAVAILABLE' }, 503);
  backend.submit = async (route) => {
    entered.resolve();
    await release.promise;
    return json(route, { detail: 'SYNTHETIC_OLD_COMMAND_REJECTED' }, 409);
  };
  const ui = await openControls(page, backend, assignedSession);
  await page.route('**/users/session/logout', route => json(route, { authenticated: false }));
  const latePost = page.waitForResponse(response => response.request().method() === 'POST' &&
    response.url().endsWith('/runtime/commands') && response.status() === 409);
  try {
    await ui.editor.fill(localConflictAnswer);
    await ui.button('turn').click();
    await entered.promise;
    await returnToAssessments(page);
    await chooseAccountItem(page, 'Выйти');
    await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти', exact: true }).click();
    await expect(page.locator('#auth-panel')).toBeVisible();
    await expect(ui.panel).toBeHidden();
  } finally {
    release.resolve();
  }
  await (await latePost).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(page.locator('#auth-panel')).toBeVisible();
  await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);
  await expect(ui.editor).toHaveValue('');
  await expect(ui.verify).toHaveCount(0);
  await expect(ui.history).toHaveCount(0);
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.receipts).toEqual([]);
});

test('ADM-PATH-02 AC-R1 сохраняет прежний текст редактора после двух отрицательных квитанций и смены ревизии', async ({ page }) => {
  const oldDraft = { version: 1, text: firstAnswer, edit_id: crypto.randomUUID(),
    recipient_choices: { turn: ['participant'], submit: ['participant'] } };
  const changedDraft = { version: 2, text: latestSavedAnswer, edit_id: crypto.randomUUID(),
    recipient_choices: { turn: ['customer'], submit: ['participant'] } };
  const backend = controlsRuntime(specialistView({ draft: oldDraft }));
  backend.submit = (route) => route.abort('connectionreset');
  const read = backend.read;
  backend.read = (route) => {
    if (backend.requests.receipts.length === 1 && backend.view.current_situation.revision === 0) {
      backend.view = specialistView({ revision: 1, draft: changedDraft, history: [{
        id: 'outside-answer', kind: 'turn', author: 'participant', text: savedTurnText, recipients: ['customer'],
      }] });
    }
    return read(route);
  };
  const ui = await openControls(page, backend);
  const local = ui.panel.locator('[data-draft-variant="local"]');
  const saved = ui.panel.locator('[data-draft-variant="saved"]');
  await expect(ui.editor).toHaveValue(firstAnswer);
  await ui.button('turn').click();
  await expect(ui.history).toHaveText([savedTurnText]);
  await expect(ui.verify).toHaveCount(0);
  await expect(ui.button('turn')).toBeDisabled();
  await expect(local.locator('[data-draft-text]')).toHaveText(firstAnswer);
  await expect(local.locator('[data-draft-recipients="turn"]')).toHaveText('Себе');
  await expect(saved.locator('[data-draft-text]')).toHaveText(latestSavedAnswer);
  await expect(saved.locator('[data-draft-recipients="turn"]')).toHaveText('Заказчик');
  const [{ command }] = backend.requests.commands;
  expect(command).toMatchObject({ text: firstAnswer, recipients: ['participant'], expected_revision: 0 });
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.receipts).toEqual([command.request_id, command.request_id]);
  expect(backend.requests.drafts).toEqual([]);
  await page.reload();
  await expect(ui.editor).toHaveValue(firstAnswer);
  await expect(local).toBeVisible();
  await expect(saved).toBeVisible();
  await expect(ui.verify).toHaveCount(0);
});

async function writtenView(position = 0) {
  const pkg = 'assessment_definitions/cases/competencies_4k/specialist-passports/1.1.0/';
  const manifest = JSON.parse(await fs.readFile(pkg + 'manifest.json', 'utf8'));
  const entry = manifest.cases[position];
  const values = JSON.parse(await fs.readFile('tests/fixtures/one-reply/values.json', 'utf8'))[position];
  const source = JSON.parse(await fs.readFile(pkg + entry.name, 'utf8')).Сценарий;
  const materials = source.Старт['Последовательность предъявления'].map((id) => {
    const card = source.Материалы.find((item) => item.ID === id);
    return { title: card.Название, text: card.Содержание.replace(/\[([^\]]+)\]/g, (_, key) => values[key]),
      question: id === entry.reply.material_id };
  });
  const replyTo = entry.reply.label.text ?? values[entry.reply.label.slot];
  return { assessment_id: identity, assignment_id: 1, position, state: 'active', planned_total: manifest.cases.length,
    remaining_seconds: 6371, calendar_deadline: deadline, waiting_for_result: false, allowed_actions: ['finish', 'submit'],
    execution_contract: manifest.execution.contract, timing: manifest.program_timing,
    current_situation: { situation_id: position === 7 ? nextSituation : situation, position, state: 'active',
      case_id: entry.case_id, revision: 0, materials, reply_to: replyTo, draft: emptyDraft } };
}

for (const width of [1440, 360]) test('OR-05 порядок, адресат и фокус при ширине ' + width, async ({ page }, info) => {
  await page.setViewportSize({ width, height: 900 });
  const written = await writtenView();
  const backend = controlsRuntime({ ...written, current_situation: null, state: 'ready', allowed_actions: ['start', 'finish'] });
  Object.assign(backend.view, { calendar_deadline: null, remaining_seconds: 7200 });
  backend.submit = (route) => { backend.view = written; return json(route, written); };
  const ui = await openControls(page, backend);
  await expect(ui.panel).toContainText('120 мин.');
  await expect(ui.panel).toContainText('Ответов от собеседника не будет');
  await expect(ui.panel.locator('article')).toHaveCount(0);
  await ui.button('start').click();
  for (const position of [0, 1, 2, 3, 5]) {
    backend.view = await writtenView(position);
    if (position) await ui.refresh.click();
    await expect(ui.panel.getByRole('heading', { name: 'Ситуация ' + (position + 1) + ' из 8' })).toBeVisible();
    const current = backend.view.current_situation;
    const cards = ui.panel.locator('article[data-assessment-material]');
    expect(await cards.locator('h3').allTextContents()).toEqual(current.materials.map((item) => item.title));
    expect(await cards.locator('p').allTextContents()).toEqual(current.materials.map((item) => item.text));
    await expect(cards.last()).toHaveClass(/assessment-question/);
    await expect(ui.panel.getByText(current.materials.at(-1).text, { exact: true })).toHaveCount(1);
    await expect(ui.panel.locator('.assessment-reply-to strong')).toHaveText(current.reply_to);
    expect(await ui.panel.innerText()).not.toMatch(/P00|C1|C3|M0\d|undefined|Адресаты хода|Отправить/);
    await expect(ui.panel.locator('fieldset,ol,details,[data-command=turn]')).toHaveCount(0);
    await ui.editor.focus();
    await page.keyboard.press('Tab');
    await expect(ui.button('submit')).toBeFocused();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath('or-' + (position + 1) + '-' + width + '.png'), fullPage: true });
  }
});

test('OR-05 две вкладки, задержанный PUT, конфликт, потеря сети и точный повтор', async ({ page, context }) => {
  const backend = controlsRuntime(await writtenView(2));
  backend.view.current_situation.materials[0].text = '<b>Запрос</b> & "разъяснение"';
  const ui = await openControls(page, backend);
  await expect(ui.panel.locator('article b')).toHaveCount(0);
  await expect(ui.panel.getByText('<b>Запрос</b> & "разъяснение"')).toBeVisible();
  const other = await openControls(await context.newPage(), backend);
  await other.editor.fill(firstAnswer);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(firstAnswer);
  const local = 'Можно уточнить срок?\n  Я отправлю…  ';
  await ui.editor.fill(local);
  await expect(ui.panel.locator('[data-draft-conflict]')).toBeVisible();
  await expect(ui.button('submit')).toBeDisabled();
  await expect(ui.panel.locator('[data-draft-recipients]')).toHaveCount(0);
  await page.reload();
  await expect(ui.editor).toHaveValue(local);
  await ui.panel.locator('[data-draft-choice=local]').click();
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(local);
  await page.reload();
  await expect(ui.editor).toHaveValue(local);
  const hold = Promise.withResolvers();
  const original = backend.draft;
  backend.draft = async (route, value) => { await hold.promise; return original(route, value); };
  backend.submit = (route) => backend.requests.commands.length === 1 ? route.abort('connectionreset') : json(route, {});
  const last = local + '\n  Ещё вопрос?  ';
  await ui.editor.fill(last);
  await expect.poll(() => backend.requests.drafts.at(-1).text).toBe(last);
  try {
    await ui.button('submit').click();
    await expect(ui.retryDelivery).toBeEnabled();
    await expect(ui.editor).toHaveValue(last);
    await expect(ui.panel.locator('[data-pending-text]')).toHaveText(last);
    const [sent] = backend.requests.commands;
    expect(sent.command).toMatchObject({ kind: 'submit', text: last });
    expect(sent.command).not.toHaveProperty('recipients');
    for (const draft of backend.requests.drafts) {
      expect(draft).not.toHaveProperty('recipient_choices');
      expect(draft).not.toHaveProperty('recipients');
    }
    await ui.retryDelivery.click();
    await expect.poll(() => backend.requests.commands).toEqual([sent, sent]);
  } finally { hold.resolve(); }
});

test('OR-05 предупреждения, переход 7 → 8 и открытие своего отчёта', async ({ page }, info) => {
  const seventh = await writtenView(6), eighth = await writtenView(7);
  expect(eighth.current_situation.case_id).toBe('CASE.SPEC.09');
  const backend = controlsRuntime(seventh);
  const ui = await openControls(page, backend);
  const closed = { ...eighth, position: 8, state: 'collection_closed', close_reason: 'route_completed',
    waiting_for_result: true, allowed_actions: [], current_situation: null };
  backend.submit = (route, command) => {
    backend.view = command.kind === 'next' ? eighth : command.expected_position === 7 ? closed
      : { ...eighth, current_situation: null, state: 'between', allowed_actions: ['finish', 'next'] };
    return json(route, backend.view);
  };
  await expect(ui.panel).toContainText('Ситуация 7 из 8');
  await page.screenshot({ path: info.outputPath('or-7.png'), fullPage: true });
  await ui.button('finish').click();
  await expect(ui.panel.locator('[data-action-confirmation]')).toContainText('Черновик');
  await ui.panel.locator('[data-cancel-action]').click();
  await ui.editor.fill('  ');
  await ui.button('submit').click();
  await expect(ui.panel.locator('[data-action-confirmation]')).toContainText('без текста');
  await ui.panel.locator('[data-cancel-action]').click();
  expect(backend.requests.commands).toHaveLength(0);
  await ui.button('submit').click();
  await ui.panel.locator('[data-confirm-action]').click();
  await expect(ui.panel).toContainText('Ситуация сдана без текста');
  await ui.button('next').click();
  await expect(ui.panel).toContainText('Ситуация 8 из 8');
  await ui.editor.fill(firstAnswer);
  await page.screenshot({ path: info.outputPath('or-8.png'), fullPage: true });
  await ui.button('submit').click();
  await expect(ui.panel).toContainText('Сдано ситуаций — 8 из 8');
  expect(backend.requests.commands.map(({ command }) => command.kind)).toEqual(['submit', 'next', 'submit']);
  await expect(ui.button('next')).toHaveCount(0);
  const report = structuredClone(shortProgramReport);
  Object.assign(report, { assessment_id: identity, owner_user_id: 8, program_name: 'Специалист · 8 письменных ситуаций' });
  report.c67.partial_result.progress = { planned: 8, completed: 8 };
  await page.route('**/users/assessment/m8/assessments/' + identity + '/status', (route) => json(route, {
    assessment_id: identity, collection_status: 'calculated', results_status: 'ready',
    report_status: 'ready', report_id: report.id, processing: { status: 'completed' },
    route_progress: { completed: 8, total: 8 },
  }));
  await page.route('**/users/assessment/m8/reports/' + report.id, (route) => json(route, report));
  await page.route('**/users/assessment/m8/assessments/' + identity + '/reports/latest', (route) => json(route, report));
  await ui.panel.locator('[data-result]').click();
  const open = page.getByRole('button', { name: 'Посмотреть результат' });
  await expect(open).toBeVisible();
  await page.screenshot({ path: info.outputPath('or-processing.png'), fullPage: true });
  await open.click();
  await expect(page.locator('#m8-report-metadata')).toContainText(report.program_name);
  await expect(page.locator('#m8-report-state')).toHaveText('Результат готов');
  await page.screenshot({ path: info.outputPath('or-report.png'), fullPage: true });
});

test('OR-05 Student сохраняет диалог, Специалист открывает письменный режим', async ({ browser, page }) => {
  const prior = await browser.newPage();
  const priorId = '349922ba-831b-4b93-91fe-86f7160bbd4f';
  const dialogue = controlsRuntime({ ...participantView({ caseId: 'CASE.STUD.02', position: 1 }), assessment_id: priorId, planned_total: 5 });
  const a = await openControls(prior, dialogue, { userId: 7, runId: priorId });
  const b = await openControls(page, controlsRuntime(await writtenView(3)));
  await Promise.all([page.reload(), prior.reload()]);
  await expect(a.editor).toHaveValue(draftText);
  await expect(a.button('turn')).toBeEnabled();
  await expect(a.panel).toContainText('Ситуаций в плане: 5');
  await expect(b.panel).toContainText('Ситуация 4 из 8');
  await expect(b.button('turn')).toHaveCount(0);
  await expect(b.editor).toHaveValue('');
  await prior.close();
});

test('OR-05 прежняя ссылка не запускает оценку, отчёт в истории открывается', async ({ page }, info) => {
  const report = structuredClone(shortProgramReport);
  const priorId = '349922ba-831b-4b93-91fe-86f7160bbd4f';
  Object.assign(report, { assessment_id: priorId, owner_user_id: 8, program_name: 'Сохранённая оценка' });
  const old = { program_code: 'specialist_pilot', program_version: '2.3', runtime_kind: 'assessment' };
  const dashboard = {
    current_assessments: [{ ...old, assessment_id: identity, title: 'Устаревший запуск', status: 'active',
      action: 'resume_assessment', button_label: 'Продолжить прежнюю оценку' }],
    completed_assessments: [{ ...old, assessment_id: priorId, report_id: report.id, title: report.program_name,
      status: 'closed', status_label: 'Результаты готовы', action: 'open_report', button_label: 'Открыть отчёт' }],
  };
  const calls = [];
  const { panel } = await openMockRun(page, (route, suffix) => {
    calls.push([route.request().method(), suffix]);
    return json(route, { detail: 'SPECIALIST_DIALOGUE_RETIRED' }, 409);
  }, { dashboard, retired: true });
  await page.reload();
  await expect(panel.getByRole('status')).toContainText('сохранённые отчёты и новые назначения');
  await expect(panel.locator('textarea, [data-command], [data-audience], [data-refresh]')).toHaveCount(0);
  await expect(panel).not.toContainText(/2\.3|SPECIALIST|Ситуаций в плане/);
  await page.screenshot({ path: info.outputPath('or12-retired.png'), fullPage: true });
  await panel.getByRole('button', { name: 'Мои оценки' }).click();
  const cabinet = page.locator('#dashboard-panel');
  await expect(cabinet).toBeVisible();
  await expect(cabinet).not.toContainText('Устаревший запуск');
  await page.route('**/users/assessment/m8/reports/' + report.id, (route) => json(route, report));
  await page.route('**/users/assessment/m8/assessments/' + priorId + '/reports/latest', (route) => json(route, report));
  await cabinet.getByRole('button', { name: 'Открыть отчёт' }).click();
  await expect(page.locator('#m8-report-metadata')).toContainText(report.program_name);
  await expect(page.locator('#m8-report-state')).toHaveText('Результат готов');
  expect(calls).toEqual([['GET', ''], ['GET', '']]);
});

for (const stage of ['read', 'draft', 'submit']) {
  test('OR-05 открытая вкладка скрывает прежний диалог после отказа ' + stage, async ({ page }) => {
    const backend = controlsRuntime(participantView());
    const ui = await openControls(page, backend);
    await expect(ui.editor).toHaveValue(draftText);
    backend[stage] = (route) => json(route, { detail: { code: 'SPECIALIST_DIALOGUE_RETIRED' } }, 409);
    if (stage === 'read') await ui.refresh.click();
    else if (stage === 'draft') await ui.editor.fill('Устаревший черновик');
    else await ui.button('turn').click();
    await expect(ui.panel.getByRole('status')).toContainText('больше недоступна для прохождения');
    await expect(ui.panel).not.toContainText(draftText);
    await expect(ui.panel.locator('textarea, [data-command], [data-audience], [data-pending-command], [data-refresh]')).toHaveCount(0);
    await expect(ui.panel.getByRole('button')).toHaveCount(1);
    expect(backend.requests.commands.length).toBe(stage === 'submit' ? 1 : 0);
    expect(backend.requests.receipts).toHaveLength(0);
  });
}

test('OR-05 знакомство с назначенной программой и уточнение полномочий', async ({ page }) => {
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Участник' };
  const assigned = { assessment_id: identity, assignment_id: 1, status: 'awaiting_profile',
    timing: { time_budget_seconds: 7200, calendar_window_seconds: 259200 }, execution_contract: 'one_reply_v1', planned_total: 8 };
  const acquaintance = { readiness: { status: 'ready', organization_id: 10, assignment_ref: 'synthetic', questionnaire_revision_id: 1,
    briefing: { organizer: 'Учебная организация', questions: ['Q1', 'Q2', 'Q3'], consent_version: 1, consent_text: 'Согласие' } },
    state: { answers_json: { answer_1: 'A', answer_2: 'B', answer_3: 'C' }, consent_accepted_at: 'synthetic',
      answers_confirmed_at: 'synthetic', consent_version: 1 }, mandatory_complete: true,
    onboarding: { status: 'in_progress', current_step: 7 }, late_readiness: { status: 'ready_to_prepare' },
    assigned_assessment: assigned };
  await page.route('**/users/**', async (route) => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/users/session/restore' || p === '/users/8/session-bootstrap') {
      return json(route, { user, authenticated: true, is_admin: false, dashboard: {} });
    }
    if (p === '/users/8/journey-state') return json(route, { next_action: 'show_onboarding', acquaintance,
      profile: { status: 'complete' }, onboarding: acquaintance.onboarding, assessment: { status: 'not_started' } });
    if (p === '/users/8/acquaintance') return json(route, acquaintance);
    if (p === '/users/8/acquaintance/resolve-profile') return json(route, { detail: { code: 'ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED' } }, 409);
    if (p === '/users/8/onboarding') return json(route, acquaintance.onboarding);
    return json(route, {}, 404);
  });
  await page.goto(base);
  const panel = page.locator('#onboarding-panel');
  await expect(panel).toContainText('Ситуаций в плане — 8. На ответы отведено 120 мин.');
  await expect(panel).toContainText('Ответов от собеседника не будет');
  await expect(panel).not.toContainText('виртуальный собеседник');
  acquaintance.onboarding = { status: 'completed', current_step: 8 };
  await page.reload();
  await expect(panel).toContainText('роль и полномочия для всех ситуаций');
  await expect(panel.getByRole('button', { name: 'Проверить ещё раз' })).toBeVisible();
  // Cached acquaintance from before retirement must not re-open the old instructions or request a new plan.
  const writes = [];
  page.on('request', (request) => { if (request.method() === 'POST') writes.push(new URL(request.url()).pathname); });
  acquaintance.assigned_assessment = { assessment_id: identity, assignment_id: 1, status: 'awaiting_profile',
    program: { code: 'specialist_pilot', version: '2.3' } };
  await page.reload();
  await expect(page.locator('#assessment-run-panel [role=status]')).toContainText('больше недоступна для прохождения');
  await expect(panel).not.toBeVisible();
  expect(writes.filter((path) => /resolve-profile|prepare/.test(path))).toEqual([]);
});

test('P4K-S24-02 preserves unsaved text for reading after another tab advances the Assessment', async ({ page }) => {
  const view = await writtenView();
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1',
    accepted_answers: 0, allowed_actions: ['submit', 'skip', 'finish'] });
  const heldSave = Promise.withResolvers();
  backend.draft = async (route) => { await heldSave.promise; await route.abort('connectionreset').catch(() => {}); };
  const ui = await openControls(page, backend);
  const text = 'Несохранённая правка этой вкладки.\nВторая строка ответа.';
  const summary = ui.panel.getByText('Несохранённый текст закрытой ситуации', { exact: true });
  const fragment = ui.panel.locator('details > p').filter({ hasText: 'Несохранённая правка этой вкладки.' });
  try {
    await ui.editor.fill(text);
    await expect.poll(() => backend.requests.drafts.length).toBe(1);
    await ui.button('finish').click();
    const confirmation = ui.panel.locator('[data-action-confirmation]');
    await expect(confirmation).toBeVisible();

    backend.view = { ...backend.view, state: 'between', position: 1, current_situation: null,
      allowed_actions: ['next', 'finish'], accepted_answers: 1 };
    await ui.panel.locator('[data-refresh]').click();
    await expect(confirmation).toBeHidden();
    await expect(ui.editor).toHaveCount(0);
    await summary.click();
    await expect(fragment).toBeVisible();
    expect(await fragment.textContent()).toBe(text);

    const next = await writtenView(1);
    backend.view = { ...backend.view, state: 'active', allowed_actions: ['submit', 'skip', 'finish'],
      current_situation: { ...next.current_situation, situation_id: nextSituation,
        draft: { ...next.current_situation.draft, text: 'Текст новой ситуации' } } };
    await ui.panel.locator('[data-refresh]').click();
    await expect(ui.editor).toHaveCount(1);
    await expect(ui.editor).toHaveValue('Текст новой ситуации');
    await page.reload();
    await expect(ui.editor).toHaveValue('Текст новой ситуации');
    await summary.click();
    await expect(fragment).toBeVisible();
    expect(await fragment.textContent()).toBe(text);
    expect(backend.requests.commands).toEqual([]);
    expect(backend.requests.drafts).toHaveLength(1);
  } finally { heldSave.resolve(); }
});

async function structuredWrittenView(position = 2) {
  const view = await writtenView(position);
  const intro = 'Проверьте материалы перед отправкой ответа.\n';
  const assignment = 'Напишите одно сообщение коллеге.';
  const document = 'Уточните входные данные и срок согласования.\n'.repeat(48);
  const messageLabel = 'Коллега\n';
  const message = 'Сможете сверить условия до встречи?';
  view.current_situation.materials = [
    { title: 'Вводная', text: intro + assignment },
    { title: 'Условия работы', text: document },
    { title: 'Сообщение коллеги', text: messageLabel + message, question: true },
  ];
  view.current_situation.presentation = { version: '1.2.0', fragments: [
    { id: 'P00.1', kind: 'intro', material_index: 0, range: [0, intro.length] },
    { id: 'P00.2', kind: 'assignment', material_index: 0, range: [intro.length, intro.length + assignment.length] },
    { id: 'M01.1', kind: 'document', material_index: 1, range: [0, document.length] },
    { id: 'M02.1', kind: 'message', material_index: 2, author: 'Коллега', first_reply: true,
      range: [0, messageLabel.length + message.length], body_range: [messageLabel.length, messageLabel.length + message.length] },
  ] };
  return view;
}

for (const { width, height, structured } of [
  { width: 390, height: 660, structured: false },
  { width: 360, height: 800, structured: true },
  { width: 1440, height: 900, structured: true },
]) test('P4K-S24-02 sends text with one action after cancelled confirmation and during autosave' +
    (structured ? ` with presentation 1.2.0 at ${width} × ${height}` : ''), async ({ page }, info) => {
  await page.setViewportSize({ width, height });
  const view = await (structured ? structuredWrittenView() : writtenView());
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1',
    accepted_answers: 2, allowed_actions: ['submit', 'skip', 'finish'] });
  const hold = Promise.withResolvers();
  const originalDraft = backend.draft;
  backend.draft = async (route, value) => { await hold.promise; return originalDraft(route, value); };
  backend.submit = (route) => route.abort('connectionreset');
  const ui = await openControls(page, backend, { structured });
  const review = ui.panel.locator('[data-action-confirmation]');
  const cancelFinish = review.getByRole('button', { name: 'Продолжить оценку', exact: true });
  const document = ui.panel.locator('details[data-written-kind="document"]');
  const assignment = ui.panel.locator('[data-written-kind="assignment"]');
  if (structured) {
    await expect(ui.panel.locator('[data-timer]')).toHaveText('106:11');
    await expect(assignment).toHaveCount(1);
    await expect(ui.refresh).toBeHidden();
    await document.locator('summary').click();
    await expect(document).toHaveAttribute('open', '');
  }
  const before = 'Последний текст ответа\n'.repeat(180);
  expect(before.length).toBeGreaterThan(4000);
  try {
    await ui.editor.fill(before);
    await expect.poll(() => backend.requests.drafts.at(0)?.text).toBe(before);
    await ui.editor.press('Enter');
    await expect(review).toBeHidden();
    expect(backend.requests.commands).toEqual([]);
    const latest = before + ' \u2800Последняя редакция после начала автосохранения.\u2800\n';
    await ui.editor.fill(latest);
    await ui.editor.evaluate(element => { element.dataset.reviewEditor = 'original'; });
    await ui.editor.evaluate(element => {
      element.setSelectionRange(4, 17, 'backward');
      element.scrollTop = 90;
    });
    const selection = await ui.editor.evaluate(element => [
      element.selectionStart, element.selectionEnd, element.selectionDirection, element.scrollTop,
    ]);
    const history = ui.panel.getByRole('region', { name: 'Материалы и история ситуации' });
    await history.evaluate(element => { element.scrollTop = 40; });
    const materialScroll = await history.evaluate(element => element.scrollTop);

    await ui.button('finish').click();
    await expect(review).toContainText('Ответов с текстом принято: 2 из 8');
    await expect(cancelFinish).toBeFocused();
    await expect(ui.panel.locator('textarea')).toHaveCount(1);
    await expect(ui.editor).toBeHidden();
    if (structured) await expect(document).toHaveAttribute('open', '');
    await page.screenshot({ path: info.outputPath(`p4k-s24-02-confirmation-${width}.png`), fullPage: true });
    expect(backend.requests.commands).toEqual([]);
    await cancelFinish.click();
    await expect(ui.editor).toHaveAttribute('data-review-editor', 'original');
    await expect(ui.editor).toHaveValue(latest);
    await expect(ui.editor).toBeFocused();
    expect(await ui.editor.evaluate(element => [
      element.selectionStart, element.selectionEnd, element.selectionDirection, element.scrollTop,
    ])).toEqual(selection);
    await expect.poll(() => history.evaluate(element => element.scrollTop)).toBe(materialScroll);
    if (structured) {
      expect(materialScroll).toBeGreaterThan(0);
      await expect(document).toHaveAttribute('open', '');
      await expect(assignment).toHaveCount(1);
      await expect(ui.panel.locator('textarea')).toHaveCount(1);
    }

    await ui.button('skip').click();
    await expect(review).toContainText('Пропустить ситуацию?');
    await review.getByRole('button', { name: 'Отмена', exact: true }).click();
    expect(backend.requests.commands).toHaveLength(0);
    await ui.button('submit').click();
    await expect.poll(() => backend.requests.commands.length).toBe(1);
    await expect(review).toBeHidden();
    const sent = backend.requests.commands[0].command;
    expect(sent).toMatchObject({ kind: 'submit', text: latest, confirmation: 'answer', draft_version: 0,
      draft_predecessor_id: backend.requests.drafts[0].edit_id, expected_state: 'active' });
    await expect(ui.verify).toBeEnabled();
    if (structured) await expect(ui.editor).toBeHidden();
    else await expect(ui.editor).not.toBeEditable();
    await ui.verify.click();
    await expect.poll(() => backend.requests.receipts).toEqual([sent.request_id, sent.request_id]);
    expect(backend.requests.commands).toHaveLength(1);
    expect(backend.requests.drafts).toHaveLength(1);
  } finally { hold.resolve(); }
});

async function openStructuredSubmission(page, position, state = {}) {
  const view = await structuredWrittenView(position);
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1',
    accepted_answers: 0, allowed_actions: ['submit', 'skip', 'finish'], ...state });
  const ui = await openControls(page, backend, { structured: true });
  return { backend, ui };
}

const openingContract = { participant_opening: 'explicit-ready/1', submission_contract: 'written-submission/1' };
const explicitSession = {
  structured: true,
  dashboard: { current_assessments: [{ title: 'Синтетическое назначение участника', status: 'active',
    runtime_kind: 'assessment', assessment_id: identity, assignment_id: 1,
    action: 'resume_assessment', button_label: 'Продолжить оценку' }] },
};

async function explicitOpeningViews() {
  const first = await structuredWrittenView(0);
  const second = await structuredWrittenView(1);
  second.current_situation.situation_id = nextSituation;
  second.current_situation.materials[0].text = second.current_situation.materials[0].text.replace(
    'Проверьте материалы', 'Сопоставь документы',
  );
  const base = { ...first, ...openingContract, closed_situations: 0, accepted_answers: 0 };
  const hiddenCase = (view, state) => ({
    ...view.current_situation, state, materials: [], presentation: undefined, draft: {},
  });
  const { draft, revision, ...presented } = first.current_situation;
  const previous = { ...presented, state: 'closed', close_reason: 'explicit_submission', accepted_reply: firstAnswer };
  const paused = { ...base, position: 1, state: 'between', closed_situations: 1, accepted_answers: 1,
    remaining_seconds: 6370, previous_situation: previous };
  const waiting = (state) => ({ ...base, state: state === 'ready' ? 'ready' : 'preparing', remaining_seconds: 7200,
    calendar_deadline: null, current_situation: hiddenCase(first, state),
    allowed_actions: state === 'ready' ? ['start', 'finish'] : ['finish'] });
  const between = (state) => ({ ...paused, previous_situation: { ...previous }, current_situation: hiddenCase(second, state),
    allowed_actions: state === 'ready' ? ['next', 'finish'] : ['finish'] });
  const activated = (view, rest = {}) => ({ ...view, ...openingContract, allowed_actions: ['submit', 'skip', 'finish'],
    closed_situations: view.position, accepted_answers: view.position, ...rest });
  return { waiting, between, activeFirst: activated(first, { remaining_seconds: 7200 }),
    activeSecond: activated(second, { remaining_seconds: paused.remaining_seconds }) };
}

async function captureOpeningScreen(page, info, scene) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize().width);
  await page.screenshot({ path: info.outputPath(`${scene}-${page.viewportSize().width}.png`), animations: 'disabled' });
}

for (const { width, height } of [{ width: 1440, height: 900 }, { width: 360, height: 800 }]) {
  test(`UI-06 06.1, 06.5 явный старт и одна индикация ${width}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height });
    await pauseDraftClock(page);
    const views = await explicitOpeningViews();
    const backend = controlsRuntime(views.waiting('preparing'));
    backend.view.calendar_deadline = null;
    const ui = await openControls(page, backend, { structured: true });
    const timer = ui.panel.getByRole('timer');
    await expect(ui.panel).toContainText('Скоро можно будет начать');
    await expect(ui.button('start')).toHaveCount(0);
    await expect(timer).toHaveCount(0);
    await expect(ui.editor).toHaveCount(0);
    await captureOpeningScreen(page, info, '02');

    backend.view = views.waiting('failed');
    await page.clock.runFor(3000);
    await expect(ui.panel).toContainText('Первая ситуация пока недоступна');
    await captureOpeningScreen(page, info, '03');
    const checksBefore = backend.requests.reads.length;
    await ui.panel.getByRole('button', { name: 'Проверить готовность' }).click();
    await expect.poll(() => backend.requests.reads.length).toBe(checksBefore + 1);
    expect(backend.requests.commands).toEqual([]);

    backend.view = views.waiting('ready');
    await expect.poll(async () => {
      await page.clock.runFor(3000);
      return ui.button('start').count();
    }).toBe(1);
    await expect(ui.panel).toContainText('Можно начинать оценку');
    await expect(ui.button('start')).toHaveText('Открыть ситуацию 1');
    expect(backend.requests.commands).toEqual([]);
    await expect(ui.panel.locator('[data-written-kind]')).toHaveCount(0);
    await captureOpeningScreen(page, info, '01');

    const release = Promise.withResolvers();
    backend.submit = async (route) => {
      await release.promise;
      backend.view = views.activeFirst;
      return json(route, backend.view);
    };
    try {
      await ui.button('start').evaluate(button => { button.click(); button.click(); });
      await expect.poll(() => backend.requests.commands.length).toBe(1);
      await expect(timer).toHaveCount(0);
      await expect(ui.editor).toHaveCount(0);
      expect(backend.requests.commands[0].command).toMatchObject({ kind: 'start', expected_position: 0,
        expected_revision: 0, situation_id: situation });
    } finally { release.resolve(); }
    await expect(timer).toHaveText('120:00');
    await expect(ui.editor).toHaveCount(1);
    const initialReads = backend.requests.reads.length;
    await page.clock.runFor(2000);
    await expect(timer).toHaveText('119:58');
    expect(backend.requests.reads).toHaveLength(initialReads);
    await expect(ui.panel.getByRole('progressbar')).toHaveCount(1);
    expect(backend.requests.commands).toHaveLength(1);
  });

  test(`UI-06 06.2, 06.3 перерыв после reload, повтор и открытие ${width}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height });
    await pauseDraftClock(page);
    const views = await explicitOpeningViews();
    const backend = controlsRuntime(views.between('preparing'));
    const ui = await openControls(page, backend, explicitSession);
    const timer = ui.panel.getByRole('timer');
    const previous = ui.panel.locator('[data-written-closed-context]');
    const outgoing = previous.locator('[data-written-outgoing]');
    await expect(previous.locator('[data-written-kind="assignment"]')).toBeVisible();
    await expect(outgoing).toContainText(firstAnswer);
    await expect(timer).toHaveText('106:10');
    await expect(ui.editor).toHaveCount(0);
    await expect(ui.button('next')).toHaveCount(0);
    await captureOpeningScreen(page, info, '19');

    Object.assign(backend.view, views.between('failed'), { allowed_actions: ['retry', 'finish'],
      retry_target: failedPreparation });
    await page.reload();
    await expect(outgoing).toContainText(firstAnswer);
    await expect(ui.button('retry')).toBeVisible();
    await expect(ui.button('next')).toHaveCount(0);
    await expect(timer).toHaveText('106:10');
    await captureOpeningScreen(page, info, '22');
    backend.submit = (route, command) => {
      backend.view = command.kind === 'retry' ? views.between('preparing') : views.activeSecond;
      return json(route, backend.view);
    };
    await ui.button('retry').click();
    await expect.poll(() => backend.requests.commands.length).toBe(1);
    expectRetry(backend.requests.commands[0].command, failedPreparation, 1);
    await expect(timer).toHaveText('106:10');
    await expect(ui.button('next')).toHaveCount(0);

    backend.view = views.between('ready');
    await page.clock.runFor(3000);
    await expect(ui.button('next')).toHaveText('Открыть ситуацию 2');
    await expect(timer).toHaveText('106:10');
    await expect(outgoing).toBeInViewport({ ratio: 0.9 });
    await expect(ui.panel.getByText('Сопоставь документы', { exact: false })).toHaveCount(0);
    await captureOpeningScreen(page, info, '20');
    await ui.button('finish').click();
    const confirmation = ui.panel.locator('[data-action-confirmation]');
    await expect(confirmation).toContainText('Ответов с текстом принято: 1 из 8');
    await expect(outgoing).toContainText(firstAnswer);
    await captureOpeningScreen(page, info, '23');
    await confirmation.getByRole('button', { name: 'Продолжить оценку' }).click();
    expect(backend.requests.commands).toHaveLength(1);

    backend.view = views.between('ready');
    Object.assign(backend.view, { position: 3, closed_situations: 3, accepted_answers: 2 });
    backend.view.current_situation.position = 3;
    Object.assign(backend.view.previous_situation, { position: 2, close_reason: 'empty_submission', accepted_reply: null });
    await page.reload();
    await expect(ui.panel).toContainText('Ситуация завершена без ответа');
    await expect(outgoing).toHaveCount(0);
    await expect(ui.button('next')).toHaveText('Открыть ситуацию 4');
    await expect(ui.panel.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '3');
    await captureOpeningScreen(page, info, '21');

    backend.view = views.between('ready');
    await page.reload();
    await expect(ui.button('next')).toHaveText('Открыть ситуацию 2');
    await ui.button('next').click();
    await expect(ui.editor).toBeVisible();
    await expect(ui.panel.getByText('Сопоставь документы', { exact: false })).toBeVisible();
    expect(backend.requests.commands.map(({ command }) => command.kind)).toEqual(['retry', 'next']);
  });

  test(`UI-06 06.2, 06.4, 06.5 возврат, таймер и причины закрытия ${width}`, async ({ page }, info) => {
    await page.setViewportSize({ width, height });
    await pauseDraftClock(page);
    const views = await explicitOpeningViews();
    const savedText = 'Сверю исходные данные и вернусь к ответу.';
    const backend = controlsRuntime({ ...views.activeFirst, remaining_seconds: 301 });
    backend.view.current_situation.draft = { ...emptyDraft, text: savedText, version: 1 };
    const ui = await openControls(page, backend, explicitSession);
    const timer = ui.panel.getByRole('timer');
    await expect(timer).toHaveText('05:01');
    await expect(ui.editor).toHaveValue(savedText);
    const details = ui.panel.locator('details[data-written-kind="document"]');
    await details.locator('summary').click();
    await ui.editor.focus();
    await ui.editor.evaluate(element => element.setSelectionRange(3, 10));
    const initialReads = backend.requests.reads.length;
    await page.clock.runFor(2000);
    await expect(timer).toHaveText('04:59');
    await expect(ui.panel.locator('[data-written-low-time]')).toHaveCount(1);
    expect(backend.requests.reads).toHaveLength(initialReads);

    backend.view.remaining_seconds = 292;
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await expect(timer).toHaveText('04:52');
    expect(backend.requests.reads).toHaveLength(initialReads + 1);
    await expect(ui.editor).toHaveValue(savedText);
    await expect(ui.editor).toBeFocused();
    await expect(details).toHaveAttribute('open', '');
    expect(await ui.editor.evaluate(element => [element.selectionStart, element.selectionEnd])).toEqual([3, 10]);

    await returnToAssessments(page);
    const cabinet = page.locator('#dashboard-panel');
    await expect(cabinet).toBeVisible();
    const readsOnExit = backend.requests.reads.length;
    await page.clock.fastForward(10000);
    expect(backend.requests.reads).toHaveLength(readsOnExit);
    backend.view.remaining_seconds = 282;
    await cabinet.getByRole('button', { name: 'Продолжить оценку', exact: true }).click();
    await expect(timer).toHaveText('04:42');
    await expect(ui.editor).toHaveValue(savedText);
    await captureOpeningScreen(page, info, '18');

    backend.view = { ...backend.view, state: 'collection_closed', close_reason: 'time_budget',
      waiting_for_result: true, allowed_actions: [], remaining_seconds: 0, current_situation: null };
    await page.clock.runFor(3000);
    await expect(ui.panel.locator('[data-written-expiry="time_budget"]')).toContainText('Время вышло');
    await expect(timer).toHaveCount(0);
    await expect(ui.panel.getByRole('progressbar')).toHaveCount(0);
    await expect(ui.panel.locator('[data-result]')).toHaveText('Далее');
    await captureOpeningScreen(page, info, '26');
    const readsOnClosed = backend.requests.reads.length;
    await page.clock.runFor(10000);
    expect(backend.requests.reads).toHaveLength(readsOnClosed);

    backend.view = { ...backend.view, close_reason: 'calendar_deadline', remaining_seconds: 6400 };
    await page.reload();
    await expect(ui.panel.locator('[data-written-expiry="calendar_deadline"]').getByRole('heading', { name: 'Срок оценки истёк' })).toBeVisible();
    await expect(timer).toHaveCount(0);
    await expect(ui.panel.getByRole('progressbar')).toHaveCount(0);
    await expect(ui.editor).toHaveCount(0);
    expect(backend.requests.commands).toEqual([]);
    expect(backend.requests.drafts).toEqual([]);
    await captureOpeningScreen(page, info, '27');
  });
}

test('UI-06 06.4 неизвестная сдача сохраняет индикацию и читает исходную квитанцию', async ({ page }) => {
  await pauseDraftClock(page);
  const views = await explicitOpeningViews();
  const backend = controlsRuntime(views.activeFirst);
  let accepted = false;
  backend.submit = (route) => route.abort('connectionreset');
  backend.receipt = (route, requestId) => json(route, { request_id: requestId, accepted,
    ...(accepted ? { kind: 'submit' } : {}) });
  const ui = await openControls(page, backend, { structured: true });
  await ui.editor.fill(firstAnswer);
  await ui.button('submit').click();
  await expect(ui.verify).toBeEnabled();
  const timer = ui.panel.getByRole('timer');
  await expect(timer).toHaveText('120:00');
  await expect(ui.panel).not.toHaveAttribute('data-written-paused', '');
  const [{ command }] = backend.requests.commands;
  expect(backend.requests.receipts).toEqual([command.request_id]);
  const reads = backend.requests.reads.length;
  await page.clock.runFor(6500);
  expect(backend.requests.reads).toHaveLength(reads);
  expect(backend.requests.receipts).toEqual([command.request_id]);
  await expect(timer).toHaveText('120:00');

  accepted = true;
  backend.view = views.between('ready');
  await ui.verify.click();
  await expect(ui.panel.locator('[data-written-closed-context] [data-written-outgoing] p')).toHaveText(firstAnswer);
  await expect(ui.panel).toHaveAttribute('data-written-paused', '');
  expect(backend.requests.receipts).toEqual([command.request_id, command.request_id]);
  expect(backend.requests.commands).toHaveLength(1);
});

async function pauseDraftClock(page) {
  const start = Date.parse('2026-12-19T10:00:00Z');
  await page.clock.install({ time: new Date(start) });
  await page.clock.pauseAt(new Date(start + 1000));
}

test('UI-05 05.1 объединяет ввод, сохраняет при уходе из поля и повторяет только черновик', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await pauseDraftClock(page);
  const { backend, ui } = await openStructuredSubmission(page);
  const warning = ui.panel.locator('[data-written-save-warning]');
  const retry = warning.locator('[data-save-retry]');
  const originalDraft = backend.draft;

  await ui.editor.fill('Первый вариант');
  await page.clock.runFor(200);
  const latest = '  Последний вариант.\nУточню дату.  ';
  await ui.editor.fill(latest);
  await page.clock.runFor(440);
  expect(backend.requests.drafts).toEqual([]);
  await expect(ui.panel).not.toContainText(/Сохраняем|Сохранено/);
  await page.clock.runFor(20);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(latest);
  expect(backend.requests.drafts).toHaveLength(1);
  await expect(retry).toBeHidden();

  backend.draft = (route) => json(route, { detail: 'SYNTHETIC_DRAFT_UNAVAILABLE' }, 503);
  const unsaved = latest + '\nФинальная оговорка.';
  await ui.editor.fill(unsaved);
  await page.clock.runFor(50);
  await ui.editor.press('Tab');
  await expect(retry).toHaveAccessibleName('Сохранить снова');
  await expect(retry).toBeVisible();
  expect(backend.requests.drafts.map(({ text }) => text)).toEqual([latest, unsaved]);
  await expect(warning).toContainText('Черновик сохранён только в этой вкладке');

  backend.draft = originalDraft;
  await retry.click();
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(unsaved);
  await expect(retry).toBeHidden();
  await expect(ui.editor).toHaveValue(unsaved);
  await expect(warning).toBeHidden();
  await expect(ui.panel).not.toContainText(/Сохраняем|Сохранено/);
  await ui.editor.evaluate(element => element.dispatchEvent(new Event('input', { bubbles: true })));
  await ui.editor.fill(unsaved + ' Временная правка.');
  await ui.editor.fill(unsaved);
  await page.clock.runFor(460);
  expect(backend.requests.drafts.map(({ text }) => text)).toEqual([latest, unsaved, unsaved]);
  expect(backend.requests.commands).toEqual([]);
});

test('UI-05 05.2 оставляет свой фрагмент при конфликте и обновляет ответ одним чтением', async ({ page, context }) => {
  await pauseDraftClock(page);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async value => { window.copiedDraft = value; } },
    });
  });
  const { backend, ui } = await openStructuredSubmission(page);
  const another = await context.newPage();
  const other = await openControls(another, backend, { structured: true });
  const local = '  Моя несохранённая правка.\nОставлю эту оговорку.  ';
  const saved = 'Правка, которую сохранила другая вкладка.';

  await other.editor.fill(saved);
  await other.editor.press('Tab');
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(saved);
  await ui.editor.fill(local);
  await ui.editor.press('Tab');

  const conflict = ui.panel.locator('[data-draft-conflict]');
  await expect(conflict).toBeVisible();
  await expect(conflict).toContainText('Ответ изменён в другой вкладке');
  const fragment = conflict.locator('[data-draft-text]');
  await expect(fragment).toHaveCount(1);
  await expect(fragment).toBeVisible();
  expect(await fragment.textContent()).toBe(local);
  await expect(conflict.locator('[data-draft-choice="local"]')).toHaveCount(0);
  await expect(ui.panel.locator('textarea:visible:not([readonly]):not([disabled])')).toHaveCount(0);
  await expect(ui.button('submit')).toBeDisabled();
  await expect(ui.button('finish')).toBeDisabled();
  const copy = conflict.locator('[data-copy-draft]');
  await expect(copy).toHaveAccessibleName('Скопировать текст');
  await copy.click();
  expect(await page.evaluate(() => window.copiedDraft)).toBe(local);

  const update = conflict.locator('[data-draft-choice="saved"]');
  await expect(update).toHaveAccessibleName('Обновить ответ');
  const draftsBefore = backend.requests.drafts.length;
  const originalRead = backend.read;
  const stateResponse = response => new URL(response.url()).pathname === `/users/assessment/${identity}/runtime`
    && response.request().method() === 'GET';
  backend.read = (route) => json(route, { detail: 'SYNTHETIC_RUNTIME_UNAVAILABLE' }, 503);
  const [failed] = await Promise.all([page.waitForResponse(stateResponse), update.click()]);
  expect(failed.status()).toBe(503);
  await expect(update).toBeEnabled();
  await expect(fragment).toBeVisible();
  expect(await fragment.textContent()).toBe(local);
  expect(backend.requests.drafts).toHaveLength(draftsBefore);

  backend.read = originalRead;
  const [updated] = await Promise.all([page.waitForResponse(stateResponse), update.click()]);
  expect(updated.status()).toBe(200);
  await expect(conflict).toBeHidden();
  await expect(ui.panel.locator('textarea')).toHaveCount(1);
  await expect(ui.editor).toBeEditable();
  await expect(ui.editor).toHaveValue(saved);
  expect(backend.requests.drafts).toHaveLength(draftsBefore);
  expect(backend.requests.commands).toEqual([]);
  await another.close();
});

test('UI-05 05.3 завершает последнюю ситуацию без текста только по явному подтверждению', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const { backend, ui } = await openStructuredSubmission(page, 7);
  backend.submit = (route) => {
    backend.view = { ...backend.view, state: 'collection_closed', position: 8, close_reason: 'route_completed',
      current_situation: null, waiting_for_result: true, allowed_actions: [] };
    return json(route, backend.view);
  };
  const confirmation = ui.panel.locator('[data-action-confirmation]');
  const cancel = confirmation.getByRole('button', { name: 'Вернуться к ответу', exact: true });
  const confirm = confirmation.getByRole('button', { name: 'Завершить без ответа', exact: true });
  const invisible = '\u200b\u2800';
  await ui.editor.fill(invisible);
  await ui.button('submit').click();
  await expect(confirmation).toContainText('Завершить ситуацию без ответа?');
  await expect(confirmation).toContainText('Это последняя ситуация. Сбор ответов закончится.');
  await expect(cancel).toBeFocused();
  await expect(ui.panel.locator('[data-written-kind="assignment"]')).toHaveCount(1);
  expect(backend.requests.commands).toEqual([]);
  await page.keyboard.press('Enter');
  await expect(ui.editor).toBeFocused();
  await expect(ui.editor).toHaveValue(invisible);

  await ui.button('submit').click();
  await confirm.click();
  await expect(ui.panel.getByRole('heading', { name: 'Оценка завершена' })).toBeVisible();
  await expect(ui.panel.locator('textarea')).toHaveCount(0);
  await expect(ui.panel.locator('[data-written-outgoing]')).toBeHidden();
  expect(backend.requests.commands.map(({ command }) => command)).toEqual([
    expect.objectContaining({ kind: 'submit', confirmation: 'empty', text: invisible }),
  ]);
});

test('UI-05 05.4 обновляет неизвестный счётчик без преждевременного завершения', async ({ page }) => {
  const { backend, ui } = await openStructuredSubmission(page, 2, { accepted_answers: undefined });
  const review = ui.panel.locator('[data-action-confirmation]');
  const cancel = review.getByRole('button', { name: 'Продолжить оценку', exact: true });
  const finish = review.getByRole('button', { name: 'Завершить досрочно', exact: true });
  const update = review.getByRole('button', { name: 'Обновить сведения', exact: true });
  await ui.button('finish').click();
  await expect(review).toContainText('Число принятых ответов пока недоступно.');
  await expect(review).not.toContainText('Баллов не будет');
  await expect(cancel).toBeFocused();
  await expect(finish).toBeDisabled();
  await expect(update).toBeEnabled();
  expect(backend.requests.commands).toEqual([]);

  const reads = backend.requests.reads.length;
  backend.view.accepted_answers = 2;
  await update.click();
  await expect.poll(() => backend.requests.reads.length).toBeGreaterThan(reads);
  await expect(review).toBeHidden();
  await ui.button('finish').click();
  await expect(review).toContainText('Ответов с текстом принято: 2 из 8');
  await expect(finish).toBeEnabled();
  await page.keyboard.press('Escape');
  await expect(ui.editor).toBeFocused();
  expect(backend.requests.commands).toEqual([]);
});

test('UI-05 05.4 оставляет предыдущую ленту видимой при вопросе о завершении в перерыве', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const { backend, ui } = await openStructuredSubmission(page);
  backend.submit = (route, command) => {
    backend.view = { ...backend.view, state: 'between', position: command.expected_position + 1,
      current_situation: null, allowed_actions: ['next', 'finish'], accepted_answers: 1, remaining_seconds: 6360 };
    return json(route, backend.view);
  };
  const history = ui.panel.getByRole('region', { name: 'Материалы и история ситуации' });
  const previousTask = history.locator('[data-written-kind="assignment"]');
  const outgoing = history.locator('[data-written-outgoing]');
  const timer = ui.panel.locator('[data-timer]');
  const review = ui.panel.locator('[data-action-confirmation]');
  const cancel = review.getByRole('button', { name: 'Продолжить оценку', exact: true });
  const answer = 'Проверю условия и отвечу коллеге.';

  await ui.editor.fill(answer);
  await ui.button('submit').click();
  await expect(ui.panel).toHaveAttribute('data-written-paused', '');
  await expect(timer).toHaveAccessibleName('Оставшееся время, пауза');
  await expect(timer).toHaveText('106:00');
  await expect(ui.button('next')).toBeVisible();
  expect(backend.requests.commands.map(({ command }) => command)).toEqual([
    expect.objectContaining({ kind: 'submit', confirmation: 'answer', text: answer }),
  ]);

  await ui.button('finish').click();
  await expect(review).toBeVisible();
  await expect(cancel).toBeFocused();
  await expect(review).toContainText('Ответов с текстом принято: 1 из 8');
  await expect(review).not.toContainText('Черновик текущей ситуации');
  await expect(timer).toHaveAccessibleName('Оставшееся время, пауза');
  await expect(history).toHaveCount(1);
  await expect(previousTask).toBeInViewport({ ratio: 0.9 });
  await expect(outgoing).toHaveCount(1);
  await expect(outgoing).toBeInViewport({ ratio: 0.9 });
  await expect(outgoing.locator('p')).toHaveText(answer);
  await expect(ui.panel.locator('textarea')).toHaveCount(0);
  await expect(ui.panel.locator('[data-written-between]')).toBeHidden();
  await expect(ui.refresh).toBeHidden();

  await cancel.click();
  await expect(review).toBeHidden();
  await expect(ui.button('next')).toBeVisible();
  await expect(ui.panel).toHaveAttribute('data-written-paused', '');
  expect(backend.requests.commands).toHaveLength(1);
});

test('UI-05 05.5 показывает один отправленный текст и после перезагрузки только читает квитанцию', async ({ page }) => {
  await pauseDraftClock(page);
  const { backend, ui } = await openStructuredSubmission(page);
  const held = Promise.withResolvers();
  let accepted = false;
  backend.submit = async (route) => { await held.promise; await route.abort('connectionreset'); };
  backend.receipt = (route, requestId) => json(route, {
    request_id: requestId, accepted, ...(accepted ? { kind: 'submit' } : {}),
  });
  const text = 'Сверю исходные данные и отправлю ответ.';
  const outgoing = ui.panel.locator('[data-written-outgoing]');
  const waiting = ui.panel.locator('[data-written-pending-status]');

  try {
    await ui.editor.fill(text);
    await ui.button('submit').click();
    await expect.poll(() => backend.requests.commands.length).toBe(1);
    const [{ command }] = backend.requests.commands;
    await expect(outgoing).toHaveCount(1);
    await expect(outgoing).toContainText(text);
    await expect(outgoing).not.toContainText('Ответ принят');
    await expect(ui.panel.locator('textarea:visible:not([readonly]):not([disabled])')).toHaveCount(0);
    await expect(ui.button('finish')).toBeDisabled();
    await expect(waiting).toBeEmpty();
    await page.clock.runFor(200);
    await expect(waiting).toHaveText('Пожалуйста, подождите…');
    await page.clock.runFor(3340);
    await expect(waiting).toHaveText('Это занимает чуть больше времени, чем обычно');
    await expect(outgoing).toBeVisible();

    held.resolve();
    await expect(ui.verify).toBeEnabled();
    await expect(waiting).toHaveText('Нужно немного больше времени');
    await expect(ui.panel.locator('[data-retry-delivery]')).toBeHidden();
    await expect(outgoing).toBeVisible();
    expect(backend.requests.receipts).toEqual([command.request_id]);
    const readsBeforeWaiting = backend.requests.reads.length;
    await page.clock.runFor(6010);
    expect(backend.requests.reads).toHaveLength(readsBeforeWaiting);
    expect(backend.requests.receipts).toEqual([command.request_id]);

    await page.reload();
    await expect(ui.verify).toBeEnabled();
    await expect(outgoing).toHaveCount(1);
    await expect(outgoing).toBeVisible();
    await expect(ui.panel.locator('[data-retry-delivery]')).toBeHidden();
    const receiptsAfterReload = backend.requests.receipts.length;
    await ui.verify.click();
    await expect.poll(() => backend.requests.receipts.length).toBe(receiptsAfterReload + 1);
    await expect(ui.verify).toBeEnabled();
    expect(backend.requests.commands).toHaveLength(1);

    accepted = true;
    backend.view = { ...backend.view, state: 'between', position: 3, current_situation: null,
      allowed_actions: ['next', 'finish'], accepted_answers: 1 };
    await ui.verify.click();
    await expect(ui.panel.getByRole('status')).toContainText('Ответ принят');
    await expect(ui.panel.locator('textarea')).toHaveCount(0);
    await expect(outgoing).toHaveCount(1);
    await expect(outgoing).toBeVisible();
    await expect(outgoing.locator('p')).toHaveText(text);
    await expect(ui.verify).toBeHidden();
    expect(backend.requests.receipts).toEqual(Array(backend.requests.receipts.length).fill(command.request_id));
    expect(backend.requests.commands).toHaveLength(1);
  } finally { held.resolve(); }
});

test('UI-05 05.5 возвращает редактор после HTTP 422 и отправляет новый запрос только по кнопке', async ({ page }) => {
  await pauseDraftClock(page);
  const { backend, ui } = await openStructuredSubmission(page);
  backend.submit = (route) => {
    if (backend.requests.commands.length === 1) return json(route, { detail: 'SYNTHETIC_ANSWER_REJECTED' }, 422);
    backend.view = { ...backend.view, state: 'between', position: 3, current_situation: null,
      allowed_actions: ['next', 'finish'], accepted_answers: 1 };
    return json(route, backend.view);
  };
  const initial = '  Уточню срок и перечень условий.\n';
  const warning = ui.panel.locator('[data-written-submit-warning]');
  const retry = ui.button('submit');
  const outgoing = ui.panel.locator('[data-written-outgoing]');
  await ui.editor.fill(initial);
  await ui.editor.evaluate(element => { element.dataset.rejectionEditor = 'original'; });
  await ui.button('submit').click();

  await expect(warning).toBeVisible();
  await expect(warning).toHaveText('Ответ не отправлен. Ваш текст остался здесь.');
  await expect(ui.editor).toHaveAttribute('data-rejection-editor', 'original');
  await expect(ui.editor).toBeEditable();
  await expect(ui.editor).toHaveValue(initial);
  await expect(retry).toHaveAccessibleName('Повторить отправку');
  await expect(ui.verify).toBeHidden();
  await expect(outgoing).toBeHidden();
  const [first] = backend.requests.commands;
  expect(first.command.text).toBe(initial);
  const finalText = initial + 'Сверю получение письма.';
  await ui.editor.fill(finalText);
  await page.clock.runFor(500);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(finalText);
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.receipts).toEqual([]);

  await retry.click();
  await expect(ui.panel.getByRole('status')).toContainText('Ответ принят');
  await expect(ui.panel.locator('textarea')).toHaveCount(0);
  await expect(outgoing).toHaveCount(1);
  await expect(outgoing.locator('p')).toHaveText(finalText);
  expect(backend.requests.commands).toHaveLength(2);
  const second = backend.requests.commands[1].command;
  expect(second).toMatchObject({ kind: 'submit', confirmation: 'answer', text: finalText });
  expect(second.request_id).not.toBe(first.command.request_id);
  expect(backend.requests.receipts).toEqual([]);
});

test('UI-05 05.5 отмена выхода возвращает ту же ленту и не отправляет команды', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await pauseDraftClock(page);
  const { backend, ui } = await openStructuredSubmission(page);
  const text = 'Уточню условия и сохраню текст.\nПроверю ещё раз.';
  const document = ui.panel.locator('details[data-written-kind="document"]');
  const review = ui.panel.locator('[data-action-confirmation]');
  const stay = review.getByRole('button', { name: 'Остаться', exact: true });
  const timer = ui.panel.locator('[data-timer]');
  const writes = [];
  const nativeDialogs = [];
  await document.locator('summary').click();
  await ui.editor.fill(text);
  await page.clock.runFor(460);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(text);
  await ui.editor.evaluate((element) => { element.setSelectionRange(3, 12, 'backward'); });
  const address = page.url();
  page.on('request', request => {
    if (request.method() !== 'GET' && new URL(request.url()).pathname.startsWith('/users/')) {
      writes.push(request.method());
    }
  });
  page.on('dialog', async dialog => { nativeDialogs.push(dialog.type()); await dialog.dismiss(); });

  await chooseAccountItem(page, 'Выйти');
  await expect(review).toHaveCount(1);
  await expect(review).toContainText('Выйти из кабинета?');
  await expect(review).toContainText('Время на ответ продолжит идти.');
  await expect(stay).toBeFocused();
  await expect(ui.panel.getByRole('dialog')).toHaveCount(0);
  await expect(ui.panel.locator('textarea')).toHaveCount(1);
  await expect(ui.editor).toBeHidden();
  await expect(document).toHaveAttribute('open', '');
  backend.view.remaining_seconds = 6360;
  await page.clock.runFor(3050);
  await expect(timer).toHaveText('106:00');
  await expect(stay).toBeFocused();

  await page.keyboard.press('Enter');
  await expect(review).toBeHidden();
  await expect(accountMenuButton(page)).toBeFocused();
  await expect(page).toHaveURL(address);
  await expect(ui.editor).toBeEditable();
  await expect(ui.editor).toHaveValue(text);
  expect(await ui.editor.evaluate(element => [element.selectionStart, element.selectionEnd, element.selectionDirection]))
    .toEqual([3, 12, 'backward']);
  await expect(document).toHaveAttribute('open', '');
  await expect(timer).toHaveText('106:00');
  expect(nativeDialogs).toEqual([]);
  expect(writes).toEqual([]);
  expect(backend.requests.commands).toEqual([]);
  expect(backend.requests.drafts).toHaveLength(1);
});

for (const action of [
  { name: 'text submission', kind: 'submit', confirmation: 'answer' },
  { name: 'empty submission', kind: 'submit', confirmation: 'empty' },
  { name: 'skip', kind: 'skip', confirmation: 'skip' },
  { name: 'finish', kind: 'finish', confirmation: 'finish' },
]) test(`P4K-S24-02 applies accepted ${action.name} when runtime GET fails`, async ({ page }) => {
  const view = await writtenView();
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1',
    accepted_answers: 0, allowed_actions: ['submit', 'skip', 'finish'] });
  const heldDraft = Promise.withResolvers();
  let commandAccepted = false;
  let failRead = true;
  backend.draft = async (route) => {
    await heldDraft.promise;
    await json(route, { detail: 'ASSESSMENT_REVISION_CONFLICT' }, 409);
  };
  backend.read = (route) => commandAccepted && failRead
    ? json(route, { detail: 'HTTP_RUNTIME_UNAVAILABLE' }, 503) : json(route, backend.view);
  backend.submit = (route) => {
    if (commandAccepted) return json(route, { detail: 'ASSESSMENT_POSITION_CONFLICT' }, 409);
    commandAccepted = true;
    backend.view = action.kind === 'finish' ? {
      ...backend.view, state: 'collection_closed', waiting_for_result: true, close_reason: 'participant_finished',
      current_situation: { ...backend.view.current_situation, state: 'closed' }, allowed_actions: [],
    } : {
      ...backend.view, state: 'between', position: 1, current_situation: null, allowed_actions: ['next', 'finish'],
      accepted_answers: action.confirmation === 'answer' ? 1 : 0,
    };
    return json(route, backend.view);
  };

  const ui = await openControls(page, backend);
  try {
    await ui.editor.fill('Черновик при незавершённом сохранении');
    await expect.poll(() => backend.requests.drafts.length).toBe(1);
    if (action.confirmation === 'empty') await ui.editor.fill('');
    const oldReads = backend.requests.reads.length;
    await ui.button(action.kind).click();
    if (action.confirmation !== 'answer') await ui.panel.locator('[data-confirm-action]').click();
    await expect.poll(() => backend.requests.commands.length).toBe(1);
    await expect.poll(() => backend.requests.reads.length).toBeGreaterThan(oldReads);
    await expect(ui.panel.getByRole('status')).toContainText('Не удалось обновить состояние оценки.');
    await ui.panel.evaluate((panel) => {
      const staleEditor = panel.querySelector('[data-answer-editor] textarea');
      if (!staleEditor) return;
      staleEditor.value = 'Запоздалая попытка сдачи';
      staleEditor.dispatchEvent(new Event('input', { bubbles: true }));
      panel.querySelector('[data-command=submit]')?.click();
    });
    await expect(ui.editor).toHaveCount(0);
    await expect(ui.button('submit')).toHaveCount(0);
    await expect(ui.button('skip')).toHaveCount(0);
    if (action.kind === 'finish') {
      await expect(ui.button('finish')).toHaveCount(0);
      await expect(ui.panel.getByRole('heading', { name: 'Оценка завершена' })).toBeVisible();
    } else {
      await expect(ui.button('next')).toBeEnabled();
    }

    heldDraft.resolve();
    failRead = false;
    const beforeRefresh = backend.requests.reads.length;
    await ui.refresh.click();
    await expect.poll(() => backend.requests.reads.length).toBeGreaterThan(beforeRefresh);
    await expect(ui.editor).toHaveCount(0);
    expect(backend.requests.commands.map(({ command }) => command)).toEqual([
      expect.objectContaining({ kind: action.kind, confirmation: action.confirmation, request_id: expect.any(String) }),
    ]);
    expect(backend.requests.drafts).toHaveLength(1);
  } finally { heldDraft.resolve(); }
});

for (const source of ['receipt only', 'other assignment projection']) {
  test(`P4K-S24-02 keeps accepted submission closed with ${source}`, async ({ page }) => {
    const view = await writtenView();
    const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1',
      accepted_answers: 0, allowed_actions: ['submit', 'skip', 'finish'],
      current_situation: { ...view.current_situation, draft: { version: 1, text: firstAnswer } } });
    const closed = { ...backend.view, state: 'between', position: 1, current_situation: null,
      accepted_answers: 1, allowed_actions: ['next', 'finish'] };
    let failRead = false;
    backend.read = (route) => failRead
      ? json(route, { detail: 'HTTP_RUNTIME_UNAVAILABLE' }, 503) : json(route, backend.view);
    backend.submit = (route) => {
      failRead = true;
      return source === 'receipt only' ? route.abort('connectionreset')
        : json(route, { ...closed, assignment_id: view.assignment_id + 1 });
    };
    backend.receipt = (route, requestId) => json(route, { request_id: requestId, kind: 'submit', accepted: true });
    const ui = await openControls(page, backend);
    await expect(ui.editor).toHaveValue(firstAnswer);
    await ui.button('submit').click();
    await expect(ui.panel.getByRole('status')).toContainText('Не удалось обновить состояние оценки.');
    await expect(ui.editor).toHaveCount(0);
    await expect(ui.panel.locator('[data-command]')).toHaveCount(0);

    failRead = false;
    const beforeRefresh = backend.requests.reads.length;
    await ui.refresh.click();
    await expect.poll(() => backend.requests.reads.length).toBeGreaterThan(beforeRefresh);
    await expect(ui.editor).toHaveCount(0);
    await expect(ui.panel.locator('[data-command]')).toHaveCount(0);

    backend.view = closed;
    await ui.refresh.click();
    await expect(ui.button('next')).toBeEnabled();
    await expect(ui.editor).toHaveCount(0);
    expect(backend.requests.commands).toHaveLength(1);
    expect(backend.requests.receipts).toEqual(source === 'receipt only'
      ? [backend.requests.commands[0].command.request_id] : []);
    expect(backend.requests.drafts).toEqual([]);
  });
}

for (const action of [
  { kind: 'submit', confirmation: 'empty', title: 'Сдать ситуацию без текста?', label: 'Сдать без текста', cancel: 'Вернуться к ответу', text: '' },
  { kind: 'skip', confirmation: 'skip', title: 'Пропустить ситуацию?', label: 'Пропустить ситуацию', cancel: 'Отмена' },
]) test(`P4K-S24-02 uses the shared inline confirmation for ${action.kind}`, async ({ page }) => {
  const view = await writtenView();
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1', accepted_answers: 0,
    allowed_actions: ['finish', 'submit', 'skip'] });
  backend.submit = (route) => {
    backend.view = { ...backend.view, state: 'between', position: 1, current_situation: null, allowed_actions: ['next', 'finish'] };
    return json(route, backend.view);
  };
  const ui = await openControls(page, backend);
  await ui.button(action.kind).click();
  const review = ui.panel.locator('[data-action-confirmation]');
  await expect(review).toContainText(action.title);
  await expect(review.getByRole('button', { name: action.cancel, exact: true })).toBeFocused();
  expect(backend.requests.commands).toEqual([]);
  await review.getByRole('button', { name: action.label, exact: true }).click();
  const { kind, confirmation, text } = action;
  await expect.poll(() => backend.requests.commands.map(({command}) => command)).toEqual([
    expect.objectContaining({ kind, confirmation, draft_version: 0, ...(text !== undefined ? { text } : {}) }),
  ]);
  if (kind === 'skip') expect(backend.requests.commands[0].command).not.toHaveProperty('text');
  else await expect(ui.panel).toContainText('Ситуация сдана без текста');
});

for (const width of [1440, 390]) test(`P4K-S24-02 requires confirmation for an invisible-only answer at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: width === 390 ? 660 : 1000 });
  const view = await writtenView(7);
  const backend = controlsRuntime({ ...view,
    submission_contract: 'written-submission/1', accepted_answers: 0, allowed_actions: ['submit', 'finish'] });
  backend.submit = (route) => {
    backend.view = { ...backend.view, state: 'collection_closed', position: view.planned_total,
      current_situation: null, waiting_for_result: true, allowed_actions: [] };
    return json(route, backend.view);
  };
  const ui = await openControls(page, backend);
  const review = ui.panel.locator('[data-action-confirmation]');
  await ui.button('finish').click();
  await expect(review).toContainText('Нет принятых ответов. Баллов не будет.');
  await expect(review).toContainText('Вернуться к оценке после завершения нельзя.');
  await page.keyboard.press('Escape');
  await expect(ui.editor).toBeFocused();

  const brailleBlank = width === 1440 ? '\u2800' : ' \t\u2800\n';
  await ui.editor.fill(brailleBlank);
  await ui.button('submit').click();
  await expect(review).toBeVisible();
  expect(backend.requests.commands).toEqual([]);
  await review.getByRole('button', { name: 'Вернуться к ответу' }).click();
  await expect(ui.editor).toHaveValue(brailleBlank);

  const invisible = '\u200b\u2060\ufeff\u0085\ufe0f\u2800';
  await ui.editor.fill(invisible);
  await ui.button('submit').dblclick();
  await expect(review).toContainText('Это последняя ситуация. Сбор ответов закончится.');
  await expect(review.getByRole('button', { name: 'Вернуться к ответу' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(ui.editor).toHaveValue(invisible);
  expect(backend.requests.commands).toEqual([]);

  await ui.button('submit').click();
  await review.getByRole('button', { name: 'Сдать без текста' }).click();
  await expect(ui.panel).toContainText('Ситуация сдана без текста');
  expect(backend.requests.commands.map(({ command }) => command)).toEqual([
    expect.objectContaining({ kind: 'submit', text: invisible, confirmation: 'empty' }),
  ]);
});

test('P4K-S24-02 discards a confirmation after the count changes or the deadline closes the situation', async ({ page }) => {
  const view = await writtenView(2);
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1', accepted_answers: 2 });
  const ui = await openControls(page, backend);
  const review = ui.panel.locator('[data-action-confirmation]');

  await ui.button('finish').click();
  await expect(review).toContainText('Ответов с текстом принято: 2 из 8');
  backend.view = { ...backend.view, accepted_answers: undefined };
  await ui.refresh.click();
  await expect(review).toBeHidden();
  await ui.button('finish').click();
  await expect(ui.panel).toContainText('Число принятых ответов пока недоступно');
  await expect(review).toBeHidden();

  await ui.button('submit').click();
  await expect(review).toBeVisible();
  backend.view = { ...backend.view, state: 'collection_closed', current_situation: null, remaining_seconds: 0,
    waiting_for_result: true, close_reason: 'calendar_deadline', allowed_actions: [] };
  await ui.refresh.click();
  await expect(review).toBeHidden();
  await expect(ui.editor).toHaveCount(0);
  expect(backend.requests.commands).toEqual([]);
});

test('P4K-S24-02 cancellation of ordinary navigation keeps the draft in the same Assessment', async ({ page }) => {
  const view = await writtenView();
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1', accepted_answers: 0 });
  const put = Promise.withResolvers();
  backend.draft = async (route) => { await put.promise; return route.abort('connectionreset'); };
  const ui = await openControls(page, backend);
  try {
    await ui.editor.fill('Черновик для продолжения ситуации');
    await expect.poll(() => backend.requests.drafts.length).toBe(1);
    await chooseAccountItem(page, 'Мои оценки');
    const review = ui.panel.locator('[data-action-confirmation]');
    await expect(review).toContainText('Покинуть ситуацию?');
    await expect(ui.panel.getByRole('dialog')).toHaveCount(0);
    await review.getByRole('button', { name: 'Остаться', exact: true }).click();
    await expect(ui.editor).toHaveValue('Черновик для продолжения ситуации');
    await chooseAccountItem(page, 'Выйти');
    await expect(review).toContainText('Выйти из кабинета?');
    await expect(review).toContainText('Время на ответ продолжит идти.');
    await expect(ui.panel.getByRole('dialog')).toHaveCount(0);
    await review.getByRole('button', { name: 'Остаться', exact: true }).click();
    await expect(ui.editor).toHaveValue('Черновик для продолжения ситуации');
    expect(backend.requests.commands).toEqual([]);
  } finally { put.resolve(); }
});

test('P4K-S24-02 cancels inline navigation when the session expires', async ({ page }) => {
  const view = await writtenView();
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1', accepted_answers: 0 });
  const pendingSave = Promise.withResolvers();
  backend.draft = async (route) => { await pendingSave.promise; return route.abort('connectionreset'); };
  const ui = await openControls(page, backend);
  const email = 'synthetic@example.test';
  await page.route('**/users/auth/email/request-link', (route) => json(route, { email, auth_mode: 'password' }));
  await page.route('**/users/auth/email/password-login', (route) => json(route, {
    exists: true, user: { id: 8, email, full_name: 'Synthetic participant' }, is_admin: false,
    dashboard: {}, agent: { session_id: 'synthetic-profile', stage: 'profile' },
  }));
  try {
    await ui.editor.fill('Черновик перед окончанием сессии');
    await expect.poll(() => backend.requests.drafts.length).toBe(1);
    await chooseAccountItem(page, 'Мои оценки');
    await expect(ui.panel.locator('[data-action-confirmation]')).toContainText('Покинуть ситуацию?');
    backend.read = (route) => json(route, { detail: 'Session not found' }, 401);
    await expect(page.locator('#auth-panel')).toBeVisible({ timeout: 8000 });
    await expect(ui.panel.locator('[data-action-confirmation]')).toHaveCount(0);
    await page.locator('#email-input').fill(email);
    await page.locator('#request-magic-link-button').click();
    await page.locator('#magic-token-input').fill('Synthetic-password-42');
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    await chooseAccountItem(page, 'Выйти');
    await expect(page.getByRole('dialog', { name: 'Выйти из кабинета?' })).toBeVisible();
    expect(backend.requests.commands).toEqual([]);
  } finally { pendingSave.resolve(); }
});

test('P4K-S24-02 reauthenticates and reads the original receipt without retaining the answer', async ({ page }) => {
  const backend = controlsRuntime({ ...await writtenView(), submission_contract: 'written-submission/1',
    accepted_answers: 0 });
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant' };
  const other = { id: 9, email: 'other@example.test', full_name: 'Other synthetic participant' };
  let signedUser = user;
  const account = () => ({ user: signedUser, is_admin: false, dashboard: {} });
  let signedIn = true;
  let committed = false;
  backend.submit = (route) => route.abort('connectionreset');
  backend.receipt = (route, requestId) => json(route, { request_id: requestId, accepted: committed,
    ...(committed ? { kind: 'submit' } : {}) });
  const ui = await openControls(page, backend);
  await page.route('**/users/session/restore', (route) => json(route, { authenticated: signedIn, ...account() }));
  await page.route('**/users/session/logout', (route) => {
    signedIn = false;
    return json(route, {});
  });
  await page.route('**/users/9/session-bootstrap', (route) => json(route, account()));
  await page.route('**/users/9/journey-state', (route) => json(route, {
    next_action: 'show_dashboard', profile: { status: 'complete' },
  }));
  await page.route('**/users/auth/email/request-link', (route) => json(route, {
    email: route.request().postDataJSON().email, auth_mode: 'password',
  }));
  await page.route('**/users/auth/email/password-login', (route) => {
    signedUser = route.request().postDataJSON().email === other.email ? other : user;
    signedIn = true;
    return json(route, { exists: true, ...account() });
  });
  const signOut = async () => {
    await chooseAccountItem(page, 'Выйти');
    await ui.panel.locator('[data-action-confirmation]').getByRole('button', { name: 'Выйти', exact: true }).click();
    await expect(page.locator('#auth-panel')).toBeVisible();
  };
  const signIn = async (email) => {
    await page.locator('#email-input').fill(email);
    await page.locator('#request-magic-link-button').click();
    await page.locator('#magic-token-input').fill('Synthetic-password-42');
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);
    await expect(ui.refresh).toBeVisible();
  };

  const answer = 'Синтетический текст для проверки повторного входа';
  await ui.editor.fill(answer);
  await ui.button('submit').click();
  await expect(ui.verify).toBeEnabled();
  const [{ command }] = backend.requests.commands;
  expect(backend.requests.receipts).toEqual([command.request_id]);

  await signOut();
  expect(await page.evaluate(text => Object.values(sessionStorage).some(value => value.includes(text)), answer)).toBe(false);

  committed = true;
  backend.view = { ...backend.view, state: 'collection_closed', close_reason: 'calendar_deadline',
    current_situation: null, accepted_answers: 1, waiting_for_result: true, allowed_actions: [] };
  await signIn(other.email);
  await expect(ui.verify).toBeHidden();
  await expect(ui.panel).not.toContainText(answer);
  expect(backend.requests.receipts).toEqual([command.request_id]);
  await signOut();
  await signIn(user.email);

  await expect(ui.verify).toBeEnabled();
  await expect(ui.retryDelivery).toBeHidden();
  await expect(ui.panel).not.toContainText(answer);
  await expect(ui.editor).toHaveCount(0);
  await ui.verify.click();
  await expect(ui.panel.getByRole('status')).toContainText('Ответ принят.');
  await expect(ui.verify).toBeHidden();
  expect(backend.requests.receipts).toEqual([command.request_id, command.request_id]);
  expect(backend.requests.commands).toHaveLength(1);
});

test('P4K-S24-02 withdraws an unrecorded submission after reauthentication', async ({ page }) => {
  const view = await writtenView();
  const saved = 'Сохранённый ответ до потери соединения';
  view.current_situation.draft = { version: 3, text: saved, edit_id: '035c63d8-df0f-4160-815f-695224ffdc78' };
  const backend = controlsRuntime({ ...view, submission_contract: 'written-submission/1', accepted_answers: 0 });
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant' };
  const account = { user, is_admin: false, dashboard: {} };
  let signedIn = true;
  let withdrawn = false;
  let breakRead = false;
  const withdrawals = [];
  backend.submit = (route) => route.abort('connectionreset');
  backend.receipt = (route, requestId) => json(route, { request_id: requestId, accepted: false,
    ...(withdrawn ? { withdrawn: true } : {}) });
  backend.read = (route) => breakRead ? json(route, { detail: 'Temporary read failure' }, 503) : json(route, backend.view);
  const ui = await openControls(page, backend);
  await page.route('**/users/session/restore', (route) => json(route, { authenticated: signedIn, ...account }));
  await page.route('**/users/session/logout', (route) => { signedIn = false; return json(route, {}); });
  await page.route('**/users/auth/email/request-link', (route) => json(route, { email: user.email, auth_mode: 'password' }));
  await page.route('**/users/auth/email/password-login', (route) => {
    signedIn = true;
    return json(route, { exists: true, ...account });
  });
  await page.route('**/runtime/receipt/withdraw', (route) => {
    const body = route.request().postDataJSON();
    withdrawals.push({ method: route.request().method(), body });
    withdrawn = true;
    breakRead = true;
    return json(route, { request_id: body.request_id, accepted: false, withdrawn: true });
  });

  await expect(ui.editor).toHaveValue(saved);
  await ui.button('submit').click();
  await expect(ui.verify).toBeEnabled();
  const [{ command }] = backend.requests.commands;
  expect(backend.requests.receipts).toEqual([command.request_id]);
  await chooseAccountItem(page, 'Выйти');
  await ui.panel.locator('[data-action-confirmation]').getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.locator('#auth-panel')).toBeVisible();
  await page.locator('#email-input').fill(user.email);
  await page.locator('#request-magic-link-button').click();
  await page.locator('#magic-token-input').fill('Synthetic-password-42');
  await page.locator('#verify-magic-link-button').click();
  await expect(page.locator('#dashboard-panel')).toBeVisible();
  await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);

  await ui.verify.click();
  await page.reload();
  await ui.verify.click();
  await expect(ui.verify).toBeEnabled();
  await expect(ui.button('submit')).toBeDisabled();
  await expect(ui.button('finish')).toBeDisabled();
  await expect(ui.retryDelivery).toBeHidden();
  await expect(ui.editor).toHaveValue(saved);
  await expect(ui.editor).not.toBeEditable();
  expect(backend.requests.receipts).toEqual(Array(3).fill(command.request_id));
  expect(backend.requests.commands).toHaveLength(1);
  expect(withdrawals).toEqual([]);
  expect(backend.requests.drafts).toEqual([]);

  const withdraw = ui.panel.getByRole('button', { name: 'Отменить неподтверждённое действие' });
  await expect(withdraw).toBeVisible();
  await withdraw.click();
  await expect(ui.panel.getByRole('status')).toContainText('Не удалось проверить отправку');
  await expect(ui.button('submit')).toBeDisabled();
  await expect(ui.button('finish')).toBeDisabled();
  expect(withdrawals).toEqual([{ method: 'POST', body: { request_id: command.request_id } }]);
  breakRead = false;
  await page.reload();
  await ui.verify.click();
  await expect(ui.verify).toBeHidden();
  await expect(ui.editor).toHaveValue(saved);
  await expect(ui.editor).toBeEditable();
  await expect(ui.button('submit')).toBeEnabled();
  await expect(ui.button('finish')).toBeEnabled();
  const updated = saved + '. Добавляю уточнение.';
  await ui.editor.fill(updated);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(updated);
  expect(backend.view.current_situation.revision).toBe(view.current_situation.revision);
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.receipts).toEqual(Array(4).fill(command.request_id));
});

for (const mode of ['POST', 'receipt']) {
  test('P4K-S24-02 R2 · сохранность текста при ожидании ' + mode, async ({ page }) => {
    const backend = controlsRuntime({ ...await writtenView(), submission_contract: 'written-submission/1', accepted_answers: 0 });
    const hold = Promise.withResolvers();
    const text = 'Проверю условия и сроки.';
    backend.submit = async (route) => {
      if (mode === 'receipt') return route.abort('connectionreset');
      await hold.promise;
      backend.view = { ...backend.view, state: 'between', position: 1, current_situation: null,
        allowed_actions: ['next', 'finish'], accepted_answers: 1 };
      return json(route, backend.view);
    };
    const ui = await openControls(page, backend);
    await page.route('**/runtime/receipt/withdraw', (route) => {
      const { request_id } = route.request().postDataJSON();
      expect(request_id).toBe(backend.requests.commands[0].command.request_id);
      return json(route, { request_id, accepted: false, withdrawn: true });
    });
    try {
      await ui.editor.fill(text);
      await expect.poll(() => backend.view.current_situation.draft.text).toBe(text);
      await ui.button('submit').click();
      await expect.poll(() => backend.requests.commands.length).toBe(1);
      if (mode === 'receipt') await expect(ui.verify).toBeEnabled();
      await expect(ui.editor).toBeVisible();
      expect.soft(await ui.editor.isEditable(), 'Идёт отправка, правки нельзя потерять').toBe(false);
      if (mode === 'POST') {
        hold.resolve();
        await expect(ui.button('next')).toBeEnabled();
        await expect(ui.editor).toHaveCount(0);
        const unsaved = ui.panel.getByText('Несохранённый текст закрытой ситуации', { exact: true });
        await expect(unsaved).toHaveCount(0);
        await page.reload();
        await expect(ui.button('next')).toBeEnabled();
        await expect(unsaved).toHaveCount(0);
      } else {
        await ui.panel.locator('[data-withdraw-delivery]').click();
        await expect(ui.button('submit')).toBeEnabled();
        await expect(ui.editor).toBeEditable();
        await expect(ui.editor).toHaveValue(text);
      }
      expect(backend.requests.commands.map(x => x.command.text)).toEqual([text]);
    } finally { hold.resolve(); }
  });
}

for (const mode of ['проверка', 'отмена', 'отмена с потерей ответа', 'получен поздний HTTP 409']) {
  const action = mode === 'получен поздний HTTP 409' ? mode : 'выполнена ' + mode;
  test('P4K-S24-02 R2 · вкладка Б сдала свой текст, в А ' + action, async ({ page, context }) => {
    const backend = controlsRuntime({ ...await writtenView(), submission_contract: 'written-submission/1', accepted_answers: 0 });
    const aText = 'Моя несохранённая правка из первой вкладки.';
    const bText = 'Сданная работа из второй вкладки.';
    const hold = Promise.withResolvers();
    const rejectSubmission = Promise.withResolvers();
    const lateConflict = mode === 'получен поздний HTTP 409';
    const loseWithdrawal = mode === 'отмена с потерей ответа';
    const saveDraft = backend.draft;
    let aId, bId;
    let withdrawn = false;
    const withdrawals = [];
    backend.draft = async (route, value) => {
      if (value.text !== aText) return saveDraft(route, value);
      await hold.promise;
      if (lateConflict) return json(route, { detail: 'ASSESSMENT_CASE_NOT_CURRENT' }, 409);
      return route.abort('connectionreset').catch(() => {});
    };
    backend.submit = async (route, command) => {
      if (command.text === aText) {
        aId = command.request_id;
        if (lateConflict) {
          await rejectSubmission.promise;
          return json(route, { detail: 'ASSESSMENT_POSITION_CONFLICT' }, 409);
        }
        return route.abort('connectionreset');
      }
      expect(command.text).toBe(bText);
      bId = command.request_id;
      backend.view = { ...backend.view, state: 'between', position: 1, current_situation: null,
        allowed_actions: ['next', 'finish'], accepted_answers: 1 };
      return json(route, backend.view);
    };
    backend.receipt = (route, id) => json(route, { request_id: id, accepted: id === bId,
      ...(id === aId && withdrawn ? { withdrawn: true } : {}) });
    const a = await openControls(page, backend);
    const b = await openControls(await context.newPage(), backend);
    await page.route('**/runtime/receipt/withdraw', (route) => {
      expect(route.request().postDataJSON()).toEqual({ request_id: aId });
      withdrawals.push(aId);
      withdrawn = true;
      if (loseWithdrawal) return route.abort('connectionreset');
      return json(route, { request_id: aId, accepted: false, withdrawn: true });
    });
    try {
      await a.editor.fill(aText);
      await expect.poll(() => backend.requests.drafts.length).toBe(1);
      await a.button('submit').click();
      if (lateConflict) await expect(a.verify).toBeDisabled();
      else await expect(a.verify).toBeEnabled();
      await b.editor.fill(bText);
      await expect.poll(() => backend.view.current_situation.draft.text).toBe(bText);
      await b.button('submit').click();
      await expect(b.button('next')).toBeEnabled();
      if (lateConflict) {
        hold.resolve();
        await expect(a.editor).toHaveCount(0);
        await expect(a.verify).toBeDisabled();
        rejectSubmission.resolve();
      } else if (mode === 'проверка') await a.verify.click();
      else {
        await a.panel.locator('[data-withdraw-delivery]').click();
        if (loseWithdrawal) {
          await expect(a.panel.getByRole('status')).toContainText('Не удалось проверить отправку');
          expect(withdrawals).toEqual([aId]);
          await page.reload();
          await expect(a.verify).toBeEnabled();
          const previousReads = backend.requests.receipts.length;
          await a.verify.click();
          await expect.poll(() => backend.requests.receipts.slice(previousReads)).toEqual([aId]);
          expect(withdrawals).toEqual([aId]);
        }
      }
      await expect(a.button('next')).toBeEnabled();
      await expect(a.verify).toBeHidden();
      hold.resolve();
      for (const reload of [false, true]) {
        if (reload) await page.reload();
        await expect(a.button('next')).toBeEnabled();
        await expect(a.editor).toHaveCount(0);
        const fragment = a.panel.locator('details > p').filter({ hasText: aText });
        expect.soft(await fragment.count(), 'Фрагмент для чтения, reload=' + reload).toBe(1);
        if (await fragment.count() === 1) {
          await a.panel.getByText('Несохранённый текст закрытой ситуации', { exact: true }).click();
          await expect(fragment).toBeVisible();
          expect(await fragment.textContent()).toBe(aText);
        }
      }
      expect(backend.requests.commands.map(x => x.command.text)).toEqual([aText, bText]);
      expect(backend.requests.drafts.map(x => x.text)).toEqual([aText, bText]);
      expect(backend.view.accepted_answers).toBe(1);
    } finally {
      hold.resolve();
      rejectSubmission.resolve();
    }
  });
}

for (const pending of [false, true]) test('UI-05 R1 сохраняет отдельно текст из другой вкладки, ожидание=' + pending, async ({ page, context }, info) => {
  const views = await explicitOpeningViews();
  const backend = controlsRuntime(views.activeFirst);
  const localText = 'Свой фрагмент, который сервер не сохранил.';
  const acceptedText = 'Принятый ответ из другой вкладки.';
  const saveDraft = backend.draft;
  backend.draft = (route, value) => value.text === localText ? route.abort('connectionreset') : saveDraft(route, value);
  backend.submit = (route, command) => {
    if (command.text === localText) return route.abort('connectionreset');
    if (command.kind === 'next') backend.view = views.activeSecond;
    else {
      expect(command.text).toBe(acceptedText);
      backend.view = views.between('ready');
      backend.view.previous_situation.accepted_reply = acceptedText;
    }
    return json(route, backend.view);
  };
  const width = pending ? 360 : 1440;
  await page.setViewportSize({ width, height: pending ? 640 : 900 });
  const a = await openControls(page, backend, explicitSession);
  const b = await openControls(await context.newPage(), backend, explicitSession);
  const fragment = a.panel.locator('[data-written-displaced]');
  const outgoing = a.panel.locator('[data-written-closed-context] [data-written-outgoing]');
  await a.editor.fill(localText);
  await expect(a.panel.locator('[data-written-save-warning]')).toBeVisible();
  if (pending) {
    await a.button('submit').click();
    await expect(a.verify).toBeEnabled();
    await expect(fragment).toHaveCount(0);
  }
  await b.editor.fill(acceptedText);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(acceptedText);
  await b.button('submit').click();
  await expect(b.button('next')).toBeEnabled();
  if (pending) await a.verify.click();
  await expect(fragment).toHaveAttribute('data-situation-id', situation);
  await expect(fragment.getByText('Не отправлено', { exact: true })).toBeVisible();
  await expect(fragment.locator('[data-displaced-text]')).toHaveText(localText);
  await expect(outgoing).toHaveCount(1);
  await expect(outgoing.locator('p')).toHaveText(acceptedText);
  await expect(a.editor).toHaveCount(0);

  await page.reload();
  await expect(fragment.locator('[data-displaced-text]')).toHaveText(localText);
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await fragment.getByRole('button', { name: 'Скопировать текст' }).click();
  await expect(fragment.getByRole('status')).toHaveText('Текст скопирован.');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(localText);
  await page.screenshot({ path: info.outputPath(`R1-local-fragment-${width}.png`) });

  await a.button('next').click();
  await expect(a.editor).toHaveValue('');
  await expect(fragment.locator('[data-displaced-text]')).toHaveText(localText);
  expect(backend.requests.commands.filter(({ command }) => command.kind === 'submit')).toHaveLength(pending ? 2 : 1);
  await page.route('**/users/session/logout', (route) => json(route, {}));
  await chooseAccountItem(page, 'Выйти');
  await a.panel.locator('[data-action-confirmation]').getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.locator('#auth-panel')).toBeVisible();
  await expect(fragment).toHaveCount(0);
  expect(await page.evaluate(text => JSON.stringify(sessionStorage).includes(text), localText)).toBe(false);
});

test('UI-05 R1 совпавший текст не дублирует принятую реплику', async ({ page }) => {
  const views = await explicitOpeningViews();
  const backend = controlsRuntime(views.activeFirst);
  backend.draft = route => route.abort('connectionreset');
  const ui = await openControls(page, backend, explicitSession);
  await ui.editor.fill(firstAnswer);
  await expect(ui.panel.locator('[data-written-save-warning]')).toBeVisible();
  backend.view = views.between('ready');
  await expect(ui.button('next')).toBeEnabled({ timeout: 8000 });
  await expect(ui.panel.locator('[data-written-outgoing]')).toHaveCount(1);
  await expect(ui.panel.locator('[data-written-displaced]')).toHaveCount(0);
  expect(await page.evaluate(text => JSON.stringify(sessionStorage).includes(text), firstAnswer)).toBe(false);
});

for (const savedText of ['', 'Предыдущая сохранённая редакция']) test('UI-05 R3 после входа проверяет доступный текст, черновик=' + Boolean(savedText), async ({ page }, info) => {
  const views = await explicitOpeningViews();
  const active = views.activeFirst;
  if (savedText) active.current_situation.draft = { version: 3, text: savedText, edit_id: '035c63d8-df0f-4160-815f-695224ffdc78' };
  const backend = controlsRuntime(active);
  const user = { id: 8, email: 'synthetic@example.test', full_name: 'Synthetic participant' };
  const account = { user, is_admin: false, dashboard: {} };
  const unsaved = 'Текст редакции из потерянной сдачи.';
  let signedIn = true;
  backend.submit = backend.draft = (route) => route.abort('connectionreset');
  const width = savedText ? 1440 : 360;
  await page.setViewportSize({ width, height: savedText ? 900 : 640 });
  const ui = await openControls(page, backend, explicitSession);
  await page.route('**/users/session/restore', route => json(route, { authenticated: signedIn, ...account }));
  await page.route('**/users/session/logout', (route) => { signedIn = false; return json(route, {}); });
  await page.route('**/users/auth/email/request-link', route => json(route, { email: user.email, auth_mode: 'password' }));
  await page.route('**/users/auth/email/password-login', (route) => {
    signedIn = true;
    return json(route, { exists: true, ...account });
  });
  const withdrawals = [];
  await page.route('**/runtime/receipt/withdraw', (route) => {
    const request = route.request().postDataJSON();
    withdrawals.push(request.request_id);
    return json(route, { request_id: request.request_id, accepted: false, withdrawn: true });
  });
  await ui.editor.fill(unsaved);
  await expect(ui.panel.locator('[data-written-save-warning]')).toBeVisible();
  await ui.button('submit').click();
  await expect(ui.verify).toBeEnabled();
  const [{ command }] = backend.requests.commands;
  await chooseAccountItem(page, 'Выйти');
  await ui.panel.locator('[data-action-confirmation]').getByRole('button', { name: 'Выйти', exact: true }).click();
  await expect(page.locator('#auth-panel')).toBeVisible();
  expect(await page.evaluate(text => JSON.stringify(sessionStorage).includes(text), unsaved)).toBe(false);
  await page.locator('#email-input').fill(user.email);
  await page.locator('#request-magic-link-button').click();
  await page.locator('#magic-token-input').fill('Synthetic-password-42');
  await page.locator('#verify-magic-link-button').click();
  await expect(page.locator('#dashboard-panel')).toBeVisible();
  await page.goto(`${base}/?screen=assessment-run&assessment_id=${identity}`);
  await ui.verify.click();
  await expect(ui.verify).toBeEnabled();
  expect(withdrawals).toEqual([]);
  await ui.panel.getByRole('button', { name: 'Отменить неподтверждённое действие' }).click();
  await expect(ui.editor).toBeEditable();
  await expect(ui.editor).toHaveValue(savedText);
  await expect(ui.panel.locator(':scope > [role=status]')).toHaveText(savedText
    ? 'Ответ не отправлен. Проверьте сохранённый черновик.' : 'Ответ не отправлен. Введите ответ заново.');
  await expect(ui.button('submit')).toHaveText('Сдать итог ситуации');
  expect(withdrawals).toEqual([command.request_id]);
  expect(backend.requests.commands).toHaveLength(1);
  await page.screenshot({ path: info.outputPath(`R3-after-withdrawal-${width}.png`) });
});

for (const width of [1440, 360]) test('UI-05 U2 различает действие и исход пропуска последней ситуации ' + width, async ({ page }, info) => {
  await page.setViewportSize({ width, height: width === 360 ? 640 : 900 });
  const views = await explicitOpeningViews();
  const active = { ...views.activeSecond, position: 7, planned_total: 8, closed_situations: 7, accepted_answers: 6 };
  active.current_situation.position = 7;
  const backend = controlsRuntime(active);
  const ui = await openControls(page, backend, explicitSession);
  await expect(ui.button('skip')).toBeEnabled();
  await ui.button('skip').click();
  const confirmation = ui.panel.locator('[data-action-confirmation]');
  await expect(confirmation).toContainText('Это последняя ситуация. Сбор ответов закончится.');
  const cancel = confirmation.getByRole('button', { name: 'Отмена', exact: true });
  await expect(cancel).toBeFocused();
  await page.screenshot({ path: info.outputPath(`U2-last-skip-${width}.png`) });
  await cancel.click();
  await expect(ui.editor).toBeEditable();
  expect(backend.requests.commands).toEqual([]);
  backend.submit = (route) => {
    backend.view = { ...active, position: 8, current_situation: null, allowed_actions: [],
      state: 'collection_closed', waiting_for_result: true, close_reason: 'route_completed' };
    return json(route, backend.view);
  };
  await ui.button('skip').click();
  await confirmation.getByRole('button', { name: 'Пропустить ситуацию', exact: true }).click();
  await expect(ui.editor).toHaveCount(0);
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.commands[0].command).toMatchObject({ kind: 'skip', confirmation: 'skip', expected_position: 7 });
});

for (const kind of ['start', 'next', 'retry']) test('UI-06 R2 снимает ожидание исходной команды ' + kind, async ({ page }, info) => {
  const views = await explicitOpeningViews();
  const before = kind === 'start' ? views.waiting('ready') : kind === 'next' ? views.between('ready') :
    { ...views.between('failed'), allowed_actions: ['retry', 'finish'], retry_target: failedPreparation };
  const backend = controlsRuntime(before);
  backend.view.calendar_deadline = before.calendar_deadline;
  let withdrawn = false;
  backend.submit = route => route.abort('connectionreset');
  const width = kind === 'next' ? 360 : 1440;
  await page.setViewportSize({ width, height: width === 360 ? 640 : 900 });
  const ui = await openControls(page, backend, explicitSession);
  const withdrawCalls = [];
  await page.route('**/runtime/receipt/withdraw', route => {
    const body = route.request().postDataJSON();
    withdrawCalls.push(body);
    withdrawn = true;
    return json(route, { request_id: body.request_id, accepted: false, withdrawn: true });
  });

  await ui.button(kind).click();
  await expect(ui.verify).toBeEnabled();
  const [{ command }] = backend.requests.commands;
  expect(command).not.toHaveProperty('expected_state');
  await page.reload();
  await ui.verify.click();
  await expect(ui.verify).toBeEnabled();
  await expect(ui.button(kind)).toBeDisabled();
  expect(withdrawCalls).toEqual([]);
  expect(backend.requests.commands).toHaveLength(1);
  expect(backend.requests.receipts.every(id => id === command.request_id)).toBe(true);
  if (kind !== 'retry') await page.screenshot({ path: info.outputPath(`R2-withdraw-${width}.png`) });

  await ui.panel.getByRole('button', { name: 'Отменить неподтверждённое действие' }).click();
  await expect(ui.button(kind)).toBeEnabled();
  await expect(ui.verify).toBeHidden();
  expect(withdrawCalls).toEqual([{ request_id: command.request_id }]);
  backend.submit = (route, fresh) => {
    expect(withdrawn).toBe(true);
    expect(fresh.request_id).not.toBe(command.request_id);
    backend.view = kind === 'start' ? views.activeFirst : kind === 'next' ? views.activeSecond : views.between('preparing');
    return json(route, backend.view);
  };
  await ui.button(kind).click();
  if (kind === 'retry') {
    await expect(ui.panel).toContainText('Скоро можно будет продолжить');
    await expect(ui.editor).toHaveCount(0);
  } else {
    await expect(ui.editor).toBeEditable();
  }
  expect(backend.requests.commands).toHaveLength(2);
});

test('UI-06 R2 восстанавливает редактор и часы после открытия в другой вкладке', async ({ page, context }) => {
  await pauseDraftClock(page);
  const views = await explicitOpeningViews();
  const backend = controlsRuntime(views.waiting('ready'));
  backend.view.calendar_deadline = null;
  backend.submit = route => route.abort('connectionreset');
  const a = await openControls(page, backend, explicitSession);
  const b = await openControls(await context.newPage(), backend, explicitSession);
  await a.button('start').click();
  await expect(a.verify).toBeEnabled();
  const [{ command: lost }] = backend.requests.commands;
  backend.submit = (route) => {
    backend.view = { ...views.activeFirst, remaining_seconds: 7001 };
    return json(route, backend.view);
  };
  await b.button('start').click();
  await expect(b.editor).toBeEditable();
  expect(backend.view.current_situation.revision).toBe(lost.expected_revision);
  await a.verify.click();
  await expect(a.editor).toBeEditable();
  await expect(a.panel.getByRole('timer')).toHaveText('116:41');
  await expect(a.verify).toBeHidden();
  expect(backend.requests.commands).toHaveLength(2);
  expect(backend.requests.receipts).toEqual([lost.request_id, lost.request_id, lost.request_id]);
});

test('UI-06 R2 подтверждённое открытие ждёт свежего чтения без повторного POST', async ({ page }) => {
  const views = await explicitOpeningViews();
  const backend = controlsRuntime(views.waiting('ready'));
  backend.view.calendar_deadline = null;
  backend.submit = route => route.abort('connectionreset');
  let accepted = false;
  let readFails = false;
  backend.receipt = (route, requestId) => json(route, { request_id: requestId, accepted, ...(accepted ? { kind: 'start' } : {}) });
  backend.read = route => readFails ? json(route, { detail: 'SYNTHETIC_OFFLINE' }, 503) : json(route, backend.view);
  const ui = await openControls(page, backend, explicitSession);
  await page.route('**/runtime/receipt/withdraw', route => {
    accepted = true;
    readFails = true;
    backend.view = views.activeFirst;
    return json(route, { request_id: route.request().postDataJSON().request_id, accepted: true, kind: 'start' });
  });
  await ui.button('start').click();
  await expect(ui.verify).toBeEnabled();
  await ui.panel.getByRole('button', { name: 'Отменить неподтверждённое действие' }).click();
  await expect(ui.panel.locator('[data-written-pending-status]')).toHaveText('Действие принято. Нужно обновить состояние.');
  await expect(ui.verify).toBeEnabled();
  await expect(ui.button('start')).toBeDisabled();
  await expect(ui.editor).toHaveCount(0);
  readFails = false;
  await ui.verify.click();
  await expect(ui.editor).toBeEditable();
  await expect(ui.verify).toBeHidden();
  expect(backend.requests.commands).toHaveLength(1);
});

const review56Runtime = identity => `/users/assessment/${identity}/runtime`;

const review56Read = (page, runId = identity) => page.waitForResponse(response =>
  response.request().method() === 'GET' && new URL(response.url()).pathname === review56Runtime(runId));

for (const { nextState, cancellation } of [
  { nextState: 'ready', cancellation: 'button' },
  { nextState: 'failed', cancellation: 'Escape' },
  { nextState: 'failed', cancellation: 'scope' },
]) {
  test(`UI-06 R4 восстанавливает актуальные действия после подтверждения: ${nextState}, ${cancellation}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await pauseDraftClock(page);
    const views = await explicitOpeningViews();
    const backend = controlsRuntime(views.between('preparing'));
    const ui = await openControls(page, backend, explicitSession);
    const history = ui.panel.locator('[data-written-closed-context]');
    const document = history.locator('details[data-written-kind="document"]');
    await document.locator('summary').click();
    const scroll = await history.evaluate(region => {
      region.scrollTop = 90;
      return region.scrollTop;
    });
    expect(scroll).toBeGreaterThan(0);
    const timer = ui.panel.getByRole('timer');
    const remaining = await timer.textContent();

    await ui.button('finish').click();
    const dialog = ui.panel.locator('[data-action-confirmation]');
    await expect(dialog).toBeVisible();
    backend.view = nextState === 'ready' ? views.between('ready') : {
      ...views.between('failed'), allowed_actions: ['retry', 'finish'], retry_target: failedPreparation,
    };
    if (cancellation === 'scope') backend.view.current_situation.revision += 1;
    const read = review56Read(page);
    await page.clock.runFor(3010);
    const response = await read;
    await response.finished();
    expect((await response.json()).current_situation.state).toBe(nextState);

    if (cancellation !== 'scope') {
      await expect(dialog).toBeVisible();
      if (cancellation === 'button') await dialog.getByRole('button', { name: 'Продолжить оценку' }).click();
      else await page.keyboard.press('Escape');
    }
    await expect(dialog).toBeHidden();
    await expect(ui.button(nextState === 'ready' ? 'next' : 'retry')).toBeEnabled();
    await expect(ui.button('finish')).toBeFocused();
    await expect(document).toHaveAttribute('open', '');
    expect(await history.evaluate(region => region.scrollTop)).toBe(scroll);
    await expect(timer).toHaveText(remaining);
    await expect(ui.editor).toHaveCount(0);
    expect(backend.requests.commands).toEqual([]);
  });
}

for (const delivered of [false, true]) {
  test(`UI-06 R5 восстанавливает подготовку после потери ${delivered ? 'ответа' : 'запроса'}`, async ({ page }) => {
    await pauseDraftClock(page);
    const views = await explicitOpeningViews();
    const backend = controlsRuntime({ ...views.waiting('preparing'), state: 'planned', current_situation: null });
    const handle = backend.handle;
    let prepares = 0;
    backend.handle = (route, suffix, query) => {
      if (suffix !== '/prepare') return handle(route, suffix, query);
      prepares += 1;
      if (prepares === 1) {
        if (delivered) backend.view = views.waiting('preparing');
        return route.abort('connectionreset');
      }
      backend.view = views.waiting('preparing');
      return json(route, backend.view);
    };
    const ui = await openControls(page, backend, explicitSession);
    await expect.poll(() => backend.requests.reads.length).toBeGreaterThanOrEqual(2);
    expect(prepares).toBe(1);
    const prepareAgain = ui.panel.getByRole('button', { name: 'Повторить подготовку' });
    if (delivered) {
      await expect(ui.panel).toContainText('Готовим первую ситуацию');
      await expect(prepareAgain).toHaveCount(0);
    } else {
      await expect(ui.panel).toContainText('Подготовку пока не удалось подтвердить');
      await expect(prepareAgain).toBeEnabled();
      await prepareAgain.evaluate(button => { button.click(); button.click(); });
      await expect.poll(() => prepares).toBe(2);
      await expect(ui.panel).toContainText('Готовим первую ситуацию');
      await expect(prepareAgain).toHaveCount(0);
    }

    expect(backend.requests.commands).toEqual([]);
    await expect(ui.panel.getByRole('timer')).toHaveCount(0);
    await expect(ui.editor).toHaveCount(0);
    await expect(ui.button('start')).toHaveCount(0);
    expect(prepares).toBe(delivered ? 1 : 2);
    backend.view = views.waiting('ready');
    await ui.panel.getByRole('button', { name: 'Проверить готовность' }).click();
    await expect(ui.button('start')).toBeEnabled();
    await expect(ui.panel.getByRole('timer')).toHaveCount(0);
    expect(backend.requests.commands).toEqual([]);
    backend.submit = route => {
      backend.view = views.activeFirst;
      return json(route, backend.view);
    };
    await ui.button('start').click();
    await expect(ui.editor).toBeEditable();
    await expect(ui.panel.getByRole('timer')).toHaveText('120:00');
    expect(backend.requests.commands.map(({ command }) => command.kind)).toEqual(['start']);
  });
}

for (const mode of ['waiting', 'between']) {
  for (const stage of ['preparing', 'failed']) {
    test(`UI-06 U1 проверяет готовность и выходит в кабинет: ${mode}, ${stage}`, async ({ page }) => {
      await pauseDraftClock(page);
      const views = await explicitOpeningViews();
      const backend = controlsRuntime(views[mode](stage));
      const ui = await openControls(page, backend, explicitSession);
      const check = ui.panel.getByRole('button', { name: 'Проверить готовность' });
      await expect(check).toBeVisible();
      const initialReads = backend.requests.reads.length;
      const response = review56Read(page);
      await check.click();
      await (await response).finished();
      expect(backend.requests.reads).toHaveLength(initialReads + 1);
      expect(backend.requests.commands).toEqual([]);
      await expect(check).toBeVisible();
      await ui.panel.getByRole('button', { name: 'К моим оценкам' }).click();
      await expect(page.locator('#dashboard-panel')).toBeVisible();
      expect(backend.requests.commands).toEqual([]);
    });
  }
}

for (const { reloadFirst, draftSaved } of [
  { reloadFirst: true, draftSaved: false },
  { reloadFirst: false, draftSaved: false },
  { reloadFirst: true, draftSaved: true },
]) test(`UI-05 R2 A возвращает ответ из предыдущей ситуации: reload=${reloadFirst}, сохранённый черновик=${draftSaved}`, async ({ page, context }) => {
  const views = await explicitOpeningViews();
  await page.setViewportSize({ width: reloadFirst ? 360 : 1440, height: reloadFirst ? 800 : 900 });
  for (const active of [views.activeFirst, views.activeSecond]) {
    active.current_situation.revision = 1;
    active.current_situation.draft = { version: 1 };
  }
  const backend = controlsRuntime(views.activeFirst);
  const local = 'Мой несохранённый ответ на первую ситуацию';
  const accepted = 'Другой ответ на первую ситуацию';
  const save = backend.draft;
  backend.draft = (route, value) => !draftSaved && value.text === local ? route.abort('connectionreset') : save(route, value);
  backend.submit = (route, command) => {
    if (command.text === local) return route.abort('connectionreset');
    if (command.kind === 'next') backend.view = views.activeSecond;
    else {
      expect(command.text).toBe(accepted);
      backend.view = views.between('ready');
      backend.view.current_situation.revision = 1;
      backend.view.previous_situation.accepted_reply = accepted;
    }
    return json(route, backend.view);
  };
  const writesInNext = [];
  page.on('request', request => {
    if (request.method() === 'PUT' && request.url().endsWith('/runtime/' + nextSituation + '/draft')) {
      writesInNext.push(request.postDataJSON().text);
    }
  });
  const a = await openControls(page, backend, explicitSession);
  await a.editor.fill(local);
  if (draftSaved) await expect.poll(() => backend.view.current_situation.draft.text).toBe(local);
  else await expect(a.panel.locator('[data-written-save-warning]')).toBeVisible();
  await a.button('submit').click();
  await expect(a.verify).toBeEnabled();
  const b = await openControls(await context.newPage(), backend, explicitSession);
  await b.editor.fill(accepted);
  await expect.poll(() => backend.view.current_situation.draft.text).toBe(accepted);
  await b.button('submit').click();
  await b.button('next').click();
  await expect(b.editor).toBeEditable();
  const history = a.panel.locator('.assessment-run-history[data-situation-id="' + nextSituation + '"]');
  const fragment = a.panel.locator('[data-written-displaced]');
  if (reloadFirst) {
    await page.reload();
    await expect(a.verify).toBeEnabled();
    await expect(history).toBeVisible();
    await expect(history).not.toContainText(local);
  }
  await a.verify.click();
  await expect(a.editor).toBeEditable();
  await expect(a.editor).toHaveValue('');
  await expect(history).not.toContainText(local);
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await expect(a.editor).toBeEditable();
    await expect(fragment.locator('[data-displaced-text]')).toHaveText(local);
    await expect(fragment).toContainText('Ситуация 1');
    await expect(fragment).toContainText('Не отправлено');
    await expect(fragment).toHaveAttribute('data-situation-id', situation);
    if (!reload) {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      await fragment.getByRole('button', { name: 'Скопировать текст' }).click();
      await expect(fragment.getByRole('status')).toHaveText('Текст скопирован.');
      expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(local);
    }
    await expect(a.editor).toHaveValue('');
  }
  expect(backend.requests.commands.map(({ command }) => command.kind)).toEqual(['submit', 'submit', 'next']);
  expect(writesInNext).toEqual([]);
  expect(backend.requests.receipts.length).toBeGreaterThan(1);
  expect([...new Set(backend.requests.receipts)]).toEqual([backend.requests.commands[0].command.request_id]);
});

for (const text of ['', 'Исправленная версия']) test('UI-05 R2 B снимает предупреждение после изменения отклонённого текста, пусто=' + !text, async ({ page }) => {
  const backend = controlsRuntime((await explicitOpeningViews()).activeFirst);
  backend.submit = route => json(route, { detail: 'SYNTHETIC_ANSWER_REJECTED' }, 422);
  const ui = await openControls(page, backend, explicitSession);
  const message = ui.panel.locator('[data-written-submit-warning]');
  await ui.editor.fill('Первоначальный ответ');
  await ui.button('submit').click();
  await expect(message).toBeVisible();
  await expect(ui.button('submit')).toHaveText('Повторить отправку');
  await ui.editor.fill(text);
  await expect(ui.editor).toHaveValue(text);
  await expect(message).toBeHidden();
  await expect(ui.button('submit')).toHaveText('Сдать итог ситуации');
  await expect.poll(() => backend.view.current_situation.draft.text ?? '').toBe(text);
  expect(backend.requests.commands).toHaveLength(1);
});

for (const reason of ['time_budget', 'calendar_deadline']) test('UI-06 R2 C скрывает черновик при завершении, ' + reason, async ({ page }) => {
  await pauseDraftClock(page);
  const views = await explicitOpeningViews();
  const backend = controlsRuntime(views.activeFirst);
  backend.draft = route => route.abort('connectionreset');
  const ui = await openControls(page, backend, explicitSession);
  const text = 'Локальная версия. Не является ответом.';
  await ui.editor.fill(text);
  await page.clock.runFor(495);
  await expect(ui.panel.locator('[data-written-save-warning]')).toBeVisible();
  backend.view = { ...views.activeFirst, state: 'collection_closed', waiting_for_result: true, close_reason: reason,
    remaining_seconds: reason === 'time_budget' ? 0 : 155, allowed_actions: [], closed_situations: 1,
    current_situation: { ...views.activeFirst.current_situation, state: 'closed', close_reason: reason } };
  await page.clock.runFor(3010);
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await expect(ui.panel.locator('[data-written-expiry]')).toBeVisible();
    await expect(ui.panel).not.toContainText(text);
    await expect(ui.panel.locator('[data-copy-displaced]')).toHaveCount(0);
    await expect(ui.panel).not.toContainText('Исход локального фрагмента не подтверждён');
    expect(await page.evaluate(text => JSON.stringify(sessionStorage).includes(text), text)).toBe(true);
    await expect(ui.editor).toHaveCount(0);
    await expect(ui.panel.getByRole('timer')).toHaveCount(0);
    expect(backend.requests.commands).toHaveLength(0);
  }
  await chooseAccountItem(page, 'Мои оценки');
  await expect(page.locator('#dashboard-panel')).toBeVisible();
});

test('UI-06 R2 D после потери первого чтения повторяет подготовку только по действию участника', async ({ page }) => {
  await pauseDraftClock(page);
  const views = await explicitOpeningViews();
  const backend = controlsRuntime({ ...views.waiting('preparing'), state: 'planned', current_situation: null });
  backend.view.calendar_deadline = null;
  const handle = backend.handle;
  let prepares = 0;
  backend.handle = (route, suffix, query) => {
    if (suffix !== '/prepare') return handle(route, suffix, query);
    prepares += 1;
    backend.view = views.waiting('preparing');
    return json(route, backend.view);
  };
  backend.read = route => backend.requests.reads.length === 1 ? route.abort('connectionreset') : json(route, backend.view);
  const opening = openControls(page, backend, explicitSession);
  await expect(page.locator('#assessment-run-panel')).toContainText('Не удалось открыть оценку');

  const recoveredRead = review56Read(page);
  await page.clock.runFor(3010);
  expect((await (await recoveredRead).json()).state).toBe('planned');
  const ui = await opening;
  const check = ui.panel.getByRole('button', { name: 'Проверить готовность' });
  const prepare = ui.panel.getByRole('button', { name: 'Повторить подготовку' });
  await expect(prepare).toBeEnabled();
  expect(prepares).toBe(0);
  const manualRead = review56Read(page);
  await check.click();
  expect((await (await manualRead).json()).state).toBe('planned');
  expect(prepares).toBe(0);
  expect(backend.requests.commands).toEqual([]);

  await prepare.evaluate(button => { button.click(); button.click(); });
  await expect(ui.panel).toContainText('Готовим первую ситуацию');
  expect(prepares).toBe(1);
  backend.view = views.waiting('ready');
  await check.click();
  await expect(ui.button('start')).toBeEnabled();
  await expect(ui.panel.getByRole('timer')).toHaveCount(0);
  await expect(ui.editor).toHaveCount(0);
  expect(backend.requests.commands).toEqual([]);

  backend.submit = route => {
    backend.view = views.activeFirst;
    return json(route, backend.view);
  };
  await ui.button('start').click();
  await expect(ui.editor).toBeEditable();
  await expect(ui.panel.getByRole('timer')).toHaveText('120:00');
  expect(backend.requests.commands.map(({ command }) => command.kind)).toEqual(['start']);
  expect(prepares).toBe(1);
});
