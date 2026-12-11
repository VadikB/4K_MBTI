/** №04: synthetic HTTP projections. PostgreSQL execution is checked separately. */
import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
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
    pending_action: null, current_situation: { situation_id: situation, position: 0, case_id: 'CASE.SPEC.03', case_version: 'v0.7', state: submitted ? 'closed' : 'active',
      revision, scene: 'Синтетическая сцена', assignment: 'Рабочее поручение', actors: [{ id: 'C1', name: 'Коллега', active: true }],
      default_recipients: ['C1'], materials: { P00: 'Вводная', M01: 'Исходный материал' }, history: [], draft } });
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
      const value = request.postDataJSON(); expect(value.expected_version).toBe(draft.version);
      draft = { ...value, version: draft.version + 1 }; delete draft.expected_version;
      return json(route, draft);
    }
    if (pathname.endsWith('/runtime/commands')) {
      const value = request.postDataJSON(); commands.push(value);
      expect(value.kind).toBe('submit'); expect(value.text).toBe('Частичный итог'); expect(value.recipients).toEqual(['C1']);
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
    await panel.getByRole('button',{name:'Мои оценки',exact:true}).click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    const before=await panel.innerHTML();release();
    await expect(panel).toBeHidden();
    expect(await panel.innerHTML()).toBe(before);
  }
});
