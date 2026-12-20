import { chooseAccountItem } from './helpers/account-menu.mjs';
// P4K-ADM-PROGRAM-UI-FIX-01. Synthetic HTTP against the actual built UI.
// No source-module replacement, working DB, email, provider, or published TEST.
import { test, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';

const root = process.cwd();
const base = 'http://127.0.0.1:18779';
let server;
const held = new Set();
const gate = () => {
  let release;
  const promise = new Promise((resolve) => { release = resolve; });
  held.add(release);
  return { promise, release };
};
test.beforeAll(async () => {
  server = http.createServer(async (request, response) => {
    try {
      const pathname = new URL(request.url, base).pathname;
      const file = path.join(root, pathname === '/' ? 'web/index.html' : pathname);
      response.setHeader('Content-Type', { '.html': 'text/html', '.js': 'application/javascript',
        '.css': 'text/css', '.svg': 'image/svg+xml', '.woff': 'font/woff' }[path.extname(file)] || 'application/octet-stream');
      response.end(await fs.readFile(file));
    } catch { response.statusCode = 404; response.end('missing'); }
  });
  await new Promise((resolve) => server.listen(18779, '127.0.0.1', resolve));
});
test.afterEach(() => { held.forEach((release) => release()); held.clear(); });
test.afterAll(async () => { if (server) await new Promise((resolve) => server.close(resolve)); });

const json = (route, body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
const card = (page) => page.locator('[data-organization-id="3"]');
const manual = (page) => card(page).locator('form[data-action="preview-early-data"]');
const csv = (page) => card(page).locator('form[data-action="preview-questionnaire"]');
const connectForm = (page) => card(page).locator('form[data-action="connect-assessment-program"]');
const connection = (id) => id ? ({ organization_id: 3, program_definition_id: id,
  program_name: `Синтетическая программа ${id}`, program_version: `synthetic-${id}`,
  assignment_ref: `pilot-${id}`, roles: [{ version_id: 92, code: 'synthetic', name: 'Синтетическая роль' }],
  role_capabilities: [{ version_id: 92, code: 'synthetic', name: 'Синтетическая роль', is_available: true }] }) : null;
const revision = (ref, id = 201, status = 'confirmed', channel = 'product_form') => ({
  id, assignment_ref: ref, status, channel, source_author: 'Синтетический автор сервера',
  effective_confirmed: status === 'confirmed' ? { id, assignment_ref: ref, confirmed_at: null } : null,
  answers_json: { C01: { name: 'Синтетическая организация сервера' } },
  participant_preview: { organization_name: 'Синтетическая организация сервера', result_recipients: 'Участник' },
  validation_json: { errors: [], missing: [] }, recipient_mapping: ['participant'], recipient_user_ids: [],
  readiness: { status: 'ready', company: { status: 'ready' }, assessment: { status: 'ready' } },
});
const file = (label) => ({ name: `synthetic-${label}.csv`, mimeType: 'text/csv',
  buffer: Buffer.from('question_id,field,value\nC01,name,Синтетическая организация\n') });
const scopedPosts = (state) => state.requests.filter((request) => request.method === 'POST' &&
  (/\/questionnaire\/preview$/.test(request.path) || /\/questionnaire\/\d+\/confirm$/.test(request.path) ||
   /\/assessment-assignments$/.test(request.path)));
async function view(page, name) {
  await card(page).getByRole('button', { name, exact: true }).click();
}
async function forcedSubmit(form) {
  // Exercise the registered submit handler, bypassing only the disabled UI and
  // native constraint validation. The actual product function must reject scope.
  await form.evaluate((node) => node.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })));
}
async function settled(page) {
  // Dynamic screen imports and File.text() finish before network assertions.
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect.poll(() => page.evaluate(() => document.readyState)).toBe('complete');
}
async function expectPlatformProgramOnly(page, state) {
  await expect(connectForm(page)).toBeVisible();
  await expect(card(page).locator('.admin-assignment-readiness, form[data-action="assign-member-assessment"]')).toHaveCount(0);
  await expect(manual(page)).toHaveCount(0);
  await expect(csv(page)).toHaveCount(0);
  expect(state.requests.some((request) => request.path.endsWith('/questionnaire'))).toBe(false);
}
async function evidence(page, state, info, label) {
  await info.attach(`${label}-requests`, { body: JSON.stringify({ scope: 'local_synthetic_http_real_built_ui',
    requests: state.requests }, null, 2), contentType: 'application/json' });
  await page.screenshot({ path: info.outputPath(`${label}.png`), fullPage: true });
}

async function fixture(page, { superadmin = true, program = 11, saved = [], unknown = false,
  rolesMode = 'available', questionnaireStatus = 200, memberStage = null, additionalMembers = [],
  selfEnrollment = false, selfMembershipUnknown = false } = {}) {
  test.info().annotations.push({ type: 'synthetic_http',
    description: 'Actual built UI, scoped-command safety and draft lifecycle; no real DB/provider/PATH/TEST claim.' });
  const state = { program, requests: [], saved, nextRevision: 301, reads: 0, puts: 0,
    losePut: false, failRead: false, putGate: null,
    invitationPosts: 0, invitationItems: null, invitationPostGate: null,
    invitationLoseResponse: false, invitationReadStatus: 200, invitationStatuses: [], invitationResponseItems: null,
    invitationPostStatus: 200, invitationLoseBeforeCommit: false,
    collectionReads: 0, collectionStatus: 200, collectionGate: null, importGate: null,
    addedAdmins: selfMembershipUnknown ? [{ user_id: 29, email: 'colleague@example.test',
      full_name: 'Другой администратор', is_participant: false }] : [],
    programReadGate: null, unknown, rolesMode, questionnaireStatus };
  const fixtureConnection = () => {
    const current = connection(state.program);
    if (!current) return current;
    if (state.rolesMode === 'one-reply') Object.assign(current, {
      assignment_ref: 'pilot-11', program_code: 'specialist_pilot', program_name: 'Специалист',
      program_version: state.program === 11 ? '2.4' : '2.4-test', planned_total: 8,
    });
    if (state.rolesMode === 'specialist-editions') Object.assign(current, {
      assignment_ref: 'pilot-11', program_code: 'specialist_pilot', program_name: 'Специалист',
      program_version: state.program === 11 ? '2.3-edu' : '2.4.1',
    });
    if (['retired', 'withdrawn'].includes(state.rolesMode) && state.program === 11) Object.assign(current, {
      program_code: 'specialist_pilot', program_version: state.rolesMode === 'retired' ? '2.3' : '2.4',
      program_name: 'Прежний специалист', planned_total: 9,
      available_for_new_assignments: state.rolesMode === 'retired',
    });
    if (state.rolesMode === 'none') { current.roles = []; current.role_capabilities = []; }
    if (state.rolesMode === 'unavailable') current.role_capabilities = current.role_capabilities.map((role) => ({
      ...role, is_available: false, unavailable_reason: 'Опубликованная версия роли недоступна',
    }));
    if (state.rolesMode === 'unknown') { delete current.roles; delete current.role_capabilities; }
    if (state.rolesMode === 'student') {
      current.program_status = 'published';
      current.roles = [{ version_id: 96, code: 'student', name: 'Студент' }];
      current.role_capabilities = [{ ...current.roles[0], is_available: true },
        { version_id: null, code: 'specialist_expert', name: 'Специалист / эксперт', is_available: false }];
      current.source_refs_json = { participant_context_questionnaire: { artifact_id: 'participant-context-student' } };
    }
    return current;
  };
  let user = { id: 18, email: 'synthetic-admin@example.test', full_name: selfEnrollment ? null : 'Синтетический администратор' };
  const dashboard = { is_superadmin: superadmin, metrics: [], insights: [], activity_series: [], competency_average: [] };
  const organization = (id, name) => {
    const enrolled = id === (state.selfEnrolledOrganizationId || 3) ? state.selfEnrolled : null;
    return { id, code: id === 3 ? 'synthetic-owned' : 'synthetic-owned-4', name, is_active: true,
      domains: [], admins: [{ user_id: user.id, email: user.email, full_name: user.full_name,
        is_participant: selfMembershipUnknown ? null : !selfEnrollment || Boolean(enrolled),
        participant_full_name: enrolled?.full_name,
        participant_position: enrolled?.raw_position }, ...state.addedAdmins],
      members: [{ user_id: 28, email: 'synthetic-member@example.test', full_name: 'Синтетический участник',
        role_description: 'Синтетическая должность', role: 'member',
        assessment_assignments: memberStage ? ['pilot-11'] : [],
        assessment_stages: memberStage ? { 'pilot-11': memberStage } : {} },
        ...(enrolled ? [enrolled] : []), ...additionalMembers],
      members_count: 1 + additionalMembers.length, reports_count: 0,
      ...(state.unknown ? {} : { assessment_program: fixtureConnection() }) };
  };
  const listing = () => ({ is_superadmin: superadmin,
    assessment_programs: ['retired', 'withdrawn'].includes(state.rolesMode) ? [
      { id: 11, code: 'specialist_pilot', name: 'Прежний специалист',
        version: state.rolesMode === 'retired' ? '2.3' : '2.4', available_for_new_assignments: state.rolesMode === 'retired' },
      { id: 12, code: 'specialist_pilot', name: 'Специалист', version: '2.4.1', planned_total: 8 },
      { id: 13, code: 'student_pilot', name: 'Студент', version: '1.0', planned_total: 5 },
    ] : [11, 12].map((id) => ({ id, name: `Синтетическая программа ${id}`, version: `synthetic-${id}` })),
    items: [organization(3, 'Синтетическая организация'),
      ...(selfEnrollment ? [organization(4, 'Вторая организация')] : [])],
  });
  await page.route('**/users/**', async (route) => {
    const request = route.request(), pathname = new URL(request.url()).pathname;
    let body;
    try { body = request.postDataJSON(); } catch { body = null; }
    state.requests.push({ method: request.method(), path: pathname, body });
    if (pathname === '/users/version') return json(route, { version: 'synthetic-adm-program-guards' });
    if (pathname === '/users/session/restore') return json(route, { authenticated: true, exists: true,
      user, is_admin: true, admin_dashboard: dashboard });
    if (pathname === '/users/' + user.id + '/session-bootstrap') return json(route, {
      user, is_admin: true, dashboard: {}, admin_dashboard: dashboard });
    if (selfEnrollment && pathname === '/users/' + user.id + '/journey-state') return json(route, {
      next_action: 'wait_for_acquaintance_data', acquaintance: { readiness: { status: 'waiting_for_assignment' } },
    });
    if (pathname === '/users/session/logout') return json(route, { ok: true });
    if (selfEnrollment && pathname === '/users/auth/email/request-link') return json(route, { auth_mode: 'password' });
    if (selfEnrollment && pathname === '/users/auth/email/password-login') {
      if (state.nextUser) user = state.nextUser;
      return json(route, { exists: true, user, is_admin: true, dashboard: {}, admin_dashboard: dashboard });
    }
    if (selfEnrollment && pathname === '/users/admin/organizations/4/questionnaire') return json(route, { items: [] });
    if (pathname === '/users/admin/dashboard') return json(route, dashboard);
    if (pathname === '/users/admin/organizations') {
      state.collectionReads += 1;
      const responseListing = listing(), responseStatus = state.collectionStatus;
      await state.collectionGate;
      return responseStatus === 200 ? json(route, responseListing)
        : json(route, { detail: 'Синтетический сбой коллекции организаций' }, responseStatus);
    }
    if (pathname === '/users/admin/organizations/3/members/import') {
      const responseListing = listing();
      await state.importGate;
      return json(route, { organizations: responseListing, imported_count: 1, skipped_count: 0 });
    }
    const memberOrganization = pathname.match(/^\/users\/admin\/organizations\/([34])\/members$/);
    if (memberOrganization && request.method() === 'POST') {
      if (selfEnrollment && body.email === user.email) {
        if (state.selfPostGate) await state.selfPostGate;
        if (state.selfPostStatus === 422) return json(route, { detail: 'Укажите должность участника.' }, 422);
        if (state.selfPostStalls) {
          await state.selfPostStalls;
          return route.abort();
        }
        const details = body.missing_details || body;
        state.selfEnrolledOrganizationId = Number(memberOrganization[1]);
        state.selfEnrolled = { user_id: user.id, email: user.email, full_name: details.full_name,
          raw_position: details.role_description, role: 'admin', has_password: true };
        if (state.selfLoseResponse) return route.abort();
      }
      return json(route, listing());
    }
    if (pathname === '/users/admin/organizations/3/personal-invitations' && request.method() === 'POST') {
      state.invitationPosts += 1;
      if (state.invitationLoseBeforeCommit) return route.abort('connectionreset');
      if (state.invitationPostStatus !== 200) {
        await state.invitationPostGate;
        return json(route, { detail: 'Синтетический отказ операции' }, state.invitationPostStatus);
      }
      state.invitationItems = body.emails.map((email, index) => ({ email, status: state.invitationStatuses[index] || 'accepted',
        invitation_id: 100 + index, expires_at: '2026-11-17T12:30:00Z', link_status: 'active' }));
      await state.invitationPostGate;
      return state.invitationLoseResponse ? route.abort('connectionreset')
        : json(route, { items: state.invitationResponseItems || state.invitationItems });
    }
    if (pathname.startsWith('/users/admin/organizations/3/personal-invitations/operations/')) {
      return state.invitationReadStatus === 200 && state.invitationItems
        ? json(route, { items: state.invitationItems })
        : json(route, { detail: 'Synthetic readback unavailable' }, state.invitationReadStatus === 200 ? 404 : state.invitationReadStatus);
    }
    if (pathname === '/users/admin/organizations/3/admins' && request.method() === 'POST') {
      state.addedAdmins.push({ user_id: 32, email: body.email, full_name: body.full_name });
      return json(route, listing());
    }
    if (pathname === '/users/admin/organizations/3/questionnaire') return state.questionnaireStatus === 200
      ? json(route, { items: state.saved }) : json(route, { detail: 'Synthetic questionnaire unavailable' }, state.questionnaireStatus);
    if (pathname === '/users/admin/organizations/3/assessment-program') {
      if (request.method() === 'PUT') {
        state.puts += 1;
        await state.putGate;
        state.program = body.program_definition_id;
        return state.losePut ? route.abort('connectionreset') : json(route, { connection: fixtureConnection() });
      }
      state.reads += 1;
      const responseConnection = fixtureConnection();
      await state.programReadGate;
      return state.failRead ? json(route, { detail: 'Синтетический сбой readback' }, 503)
        : json(route, { connection: responseConnection });
    }
    if (pathname === '/users/admin/organizations/3/questionnaire/preview') {
      return json(route, { ...revision(body.assignment_ref, state.nextRevision++, 'ready_for_confirmation', body.channel),
        source_author: body.source_author, answers_json: body.answers, is_first_publication: state.saved.length === 0 });
    }
    if (/\/questionnaire\/\d+\/confirm$/.test(pathname)) {
      const id = Number(pathname.match(/questionnaire\/(\d+)/)[1]);
      const savedRevision = revision(`pilot-${state.program}`, id);
      state.saved = [savedRevision]; return json(route, savedRevision);
    }
    if (/\/assessment-assignments$/.test(pathname) && request.method() === 'POST') {
      if (state.rolesMode === 'one-reply' && body.program_definition_id !== state.program) {
        return json(route, { detail: 'PROGRAM_SOURCE_SELECTION_STALE' }, 409);
      }
      const users = state.rolesMode === 'one-reply' ? body.user_ids : [28];
      return json(route, { items: users.map((user_id) => ({ user_id, status: 'assigned' })) });
    }
    return json(route, { detail: `Unexpected synthetic endpoint ${pathname}` }, 404);
  });
  await page.goto(base);
  if (superadmin) {
    await expect(page.locator('#admin-open-organizations-button')).toBeVisible();
    await page.locator('#admin-open-organizations-button').click();
    await page.locator('#platform-org-rows [data-org-id="3"]:not([data-org-admins])').click();
  }
  await expect(card(page)).toBeVisible();
  if (!superadmin) {
    await expect.poll(() => state.requests.some((r) => r.path === '/users/admin/organizations/3/questionnaire')).toBe(true);
    await expect(card(page).locator('.admin-questionnaire-load-state').filter({ hasText: 'Загружаем' })).toHaveCount(0);
  }
  return state;
}

for (const rolesMode of ['retired', 'withdrawn']) test('OR-05 устаревший каталог исключает снятую программу ' + rolesMode, async ({ page }, info) => {
  const state = await fixture(page, { rolesMode, unknown: true });
  await connectForm(page).locator('[data-action="check-program-connection"]').click();
  await expect(connectForm(page)).toContainText('Сохранённое подключение больше не позволяет назначать оценки');
  expect(state.reads).toBe(1);
  const select = connectForm(page).locator('select[name="program_definition_id"]');
  await expect(select.locator('option')).toHaveCount(3);
  await expect(select).toHaveValue('');
  await expect(select).not.toContainText('Прежний специалист');
  await expect(select).toContainText('Специалист · ситуаций в плане — 8');
  await expect(select).toContainText('Студент · ситуаций в плане — 5');
  await expect(connectForm(page)).toContainText('Прежняя программа недоступна');
  await evidence(page, state, info, 'or12-versions');
  await select.evaluate((element) => {
    element.add(new Option('Сохранённый выбор', '11'));
    element.value = '11';
  });
  await forcedSubmit(connectForm(page));
  await settled(page);
  expect(state.puts).toBe(0);
});

for (const bulk of [false, true]) test('OR-05 подтверждение версии программы ' + (bulk ? 'для списка' : 'для участника'), async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false, rolesMode: 'one-reply', saved: [revision('pilot-11')],
    additionalMembers: [{ user_id: 29, email: 'member29@example.test', full_name: 'Второй участник',
      role_description: 'Специалист', role: 'member', assessment_assignments: [], assessment_stages: {} }] });
  const choose = async (version, total) => {
    const expected = 'версия ' + version + ' · ситуаций в плане — ' + total;
    await expect(card(page).locator('.admin-organization-head')).toContainText(expected);
    if (bulk) {
      for (const id of [28, 29]) await card(page).locator('input[name="invitation_email"][data-user-id="' + id + '"]').check();
      return card(page).locator('form[data-action="assign-member-assessment"] button');
    }
    const row = card(page).locator('[data-member-user-id="28"]');
    const button = row.locator('[data-action="open-member-assignment"]');
    if (!await button.isVisible()) await row.locator('.admin-organization-member-menu > summary').click();
    await button.click();
    const dialog = page.locator('.admin-member-assignment-dialog');
    await expect(dialog.locator('[data-assignment-program]')).toContainText(expected);
    return dialog.getByRole('button', { name: 'Назначить оценку', exact: true });
  };
  const old = await choose('2.4', 8);
  state.program = 12;
  await old.click();
  await expect(card(page).getByRole('status').filter({ hasText: 'Программа изменилась. Проверьте версию и подтвердите назначение ещё раз.' })).toBeVisible();
  await evidence(page, state, info, 'or-stale-' + (bulk ? 'bulk' : 'individual'));
  const fresh = await choose('2.4-test', 8);
  expect(scopedPosts(state)).toHaveLength(1);
  await fresh.click();
  await expect.poll(() => scopedPosts(state).length).toBe(2);
  const [before, after] = scopedPosts(state).map(({ body }) => body);
  expect(before.program_definition_id).toBe(11);
  expect(after.program_definition_id).toBe(12);
  expect(after.operation_id).not.toBe(before.operation_id);
  expect(after.assignment_ref).toBe(before.assignment_ref);
  expect(after.user_ids.slice().sort()).toEqual(bulk ? [28, 29] : [28]);
  await expect(card(page).getByRole('status').filter({ hasText: 'оценка назначена' })).toBeVisible();
});

for (const student of [false, true]) {
  test('PATH05 missing details and isolated form state · ' + (student ? 'Student' : 'Specialist'), async ({ page }) => {
    const state = await fixture(page, { superadmin: false, rolesMode: student ? 'student' : 'available',
      saved: [revision('pilot-11')], selfEnrollment: true });
    const ordinary = card(page).locator('form[data-action="add-member"]');
    const selfForm = card(page).locator('form[data-action="add-self-participant"]');
    const picker = page.locator('#admin-organization-select');
    const open = () => ordinary.getByRole('button', { name: 'Добавить себя в участники' }).click();
    await ordinary.getByLabel('Email').fill('other-draft@example.test');
    await open();
    await expect(selfForm.getByLabel('Email')).not.toBeEditable();
    await expect(selfForm.getByLabel('ФИО')).toBeEditable();
    await selfForm.getByLabel('ФИО').fill('Введённое ФИО');
    if (student) await expect(selfForm.getByLabel('Должность')).toHaveCount(0);
    else await expect(selfForm.getByLabel('Должность')).toBeEditable();

    await picker.selectOption('4');
    const second = page.locator('[data-organization-id="4"] form[data-action="add-member"]');
    await expect(second.getByLabel('Email')).toHaveValue('');
    await picker.selectOption('3');
    await expect(selfForm).toHaveCount(0);
    await expect(ordinary.getByLabel('Email')).toHaveValue('other-draft@example.test');
    await open();
    await expect(selfForm.getByLabel('ФИО')).toHaveValue('');
    await selfForm.getByLabel('ФИО').fill('Черновик до выхода');
    await chooseAccountItem(page, 'Выйти');
    await expect(page.locator('#auth-panel')).toBeVisible();
    await page.locator('#email-input').fill('synthetic-admin@example.test');
    await page.locator('#request-magic-link-button').click();
    await page.locator('#magic-token-input').fill('Synthetic-password-1!');
    await page.locator('#verify-magic-link-button').click();
    await expect(ordinary).toBeVisible();
    await expect(selfForm).toHaveCount(0);
    await expect(ordinary.getByLabel('Email')).toHaveValue('');
    await open();
    await expect(selfForm.getByLabel('ФИО')).toHaveValue('');
    await selfForm.getByLabel('ФИО').fill('Подтверждённое имя');
    if (!student) await selfForm.getByLabel('Должность').fill('Инженер');
    await selfForm.getByRole('button', { name: 'Добавить себя', exact: true }).click();
    await expect.poll(() => state.requests.find((r) =>
      r.method === 'POST' && r.path === '/users/admin/organizations/3/members')?.body).toEqual({
      email: 'synthetic-admin@example.test', self_participation: true,
      missing_details: { full_name: 'Подтверждённое имя', ...(student ? {} : { role_description: 'Инженер' }) },
    });
  });
}

async function filledSelfForm(page) {
  const ordinary = card(page).locator('form[data-action="add-member"]');
  await ordinary.getByLabel('Email').fill('other-draft@example.test');
  await ordinary.getByRole('button', { name: 'Добавить себя в участники' }).click();
  const form = card(page).locator('form[data-action="add-self-participant"]');
  await form.getByLabel('ФИО').fill('Александра Соколова');
  await form.getByLabel('Должность').fill('Инженер');
  return form;
}

const selfPosts = (state, organizationId = 3) => state.requests.filter(({ method, path }) =>
  method === 'POST' && path === '/users/admin/organizations/' + organizationId + '/members');

test('PATH05 422 after switching tabs preserves values and unlocks the current form', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const form = await filledSelfForm(page);
  const post = gate();
  state.selfPostGate = post.promise;
  state.selfPostStatus = 422;
  const submit = form.getByRole('button', { name: 'Добавить себя', exact: true });
  await submit.click();
  await expect.poll(() => selfPosts(state).length).toBe(1);
  await view(page, 'Данные организации');
  await view(page, 'Участники оценки');
  await expect(submit).toBeDisabled();
  post.release();
  await expect(form.locator('[data-operation-status]')).toHaveText('Укажите должность участника.');
  await expect(submit).toBeEnabled();
  await expect(form.getByLabel('ФИО')).toHaveValue('Александра Соколова');
  await expect(form.getByLabel('Должность')).toHaveValue('Инженер');
  state.selfPostStatus = 200;
  await submit.click();
  await expect(card(page).locator('[data-member-user-id="18"]')).toBeVisible();
  await expect(card(page).locator('form[data-action="add-member"]').getByLabel('Email')).toHaveValue('other-draft@example.test');
});

test('PATH05 deadline on both requests preserves the form and allows a GET-only check', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const form = await filledSelfForm(page);
  await page.clock.install();
  const post = gate();
  const read = gate();
  state.selfPostStalls = post.promise;
  state.collectionGate = read.promise;
  const initialReads = state.collectionReads;
  const submit = form.getByRole('button', { name: 'Добавить себя', exact: true });
  await submit.click();
  await expect.poll(() => selfPosts(state).length).toBe(1);
  await page.clock.fastForward(30_050);
  await expect.poll(() => state.collectionReads).toBe(initialReads + 1);
  await page.clock.fastForward(15_050);
  const check = form.getByRole('button', { name: 'Проверить добавление', exact: true });
  await expect(check).toBeEnabled();
  await expect(submit).toBeEnabled();
  await expect(form.getByLabel('Должность')).toHaveValue('Инженер');
  state.collectionGate = null;
  await check.click();
  await expect.poll(() => state.collectionReads).toBe(initialReads + 2);
  await expect(form.locator('[data-operation-status]')).toContainText('Участие пока не подтверждено');
  await expect(submit).toBeEnabled();
  const [submitted] = selfPosts(state);
  // Model the original transaction committing after the negative read.
  state.selfEnrolled = { user_id: 18, email: submitted.body.email, full_name: submitted.body.missing_details.full_name,
    raw_position: submitted.body.missing_details.role_description, role: 'admin', has_password: true };
  await check.click();
  await expect(card(page).locator('[data-member-user-id="18"]')).toBeVisible();
  await expect(form).toHaveCount(0);
  expect(selfPosts(state)).toHaveLength(1);
  read.release();
  post.release();
});

test('PATH05 a failed read after a committed write can be retried from the same form', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const form = await filledSelfForm(page);
  state.selfLoseResponse = true;
  state.collectionStatus = 503;
  await card(page).getByRole('button', { name: 'С обращениями', exact: true }).click();
  await form.getByRole('button', { name: 'Добавить себя', exact: true }).click();
  const check = form.getByRole('button', { name: 'Проверить добавление', exact: true });
  await expect(form.locator('[data-operation-status]')).toContainText('Не удалось подтвердить добавление');
  await expect(check).toBeEnabled();
  await expect(form.getByLabel('ФИО')).toHaveValue('Александра Соколова');
  await view(page, 'Данные организации');
  await view(page, 'Участники оценки');
  await expect(check).toBeEnabled();
  state.collectionStatus = 200;
  const reads = state.collectionReads;
  await check.click();
  await expect.poll(() => state.collectionReads).toBe(reads + 1);
  await expect(card(page).locator('[data-member-user-id="18"]')).toBeVisible();
  await expect(card(page).locator('form[data-action="add-member"]').locator('[data-operation-status]'))
    .toContainText('Вы добавлены в участники');
  expect(selfPosts(state)).toHaveLength(1);
});

test('PATH05 v2 requires the current administrator’s participation status', async ({ page }) => {
  await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true,
    selfMembershipUnknown: true });
  const ordinary = card(page).locator('form[data-action="add-member"]');
  await expect(ordinary).toBeVisible();
  await expect(ordinary.getByRole('button', { name: 'Добавить себя в участники' })).toHaveCount(0);
});

test('PATH05 v2 locks fields during a slow POST and restores the ordinary draft', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const form = await filledSelfForm(page);
  const post = gate();
  state.selfPostGate = post.promise;
  await form.getByRole('button', { name: 'Добавить себя', exact: true }).click();
  await expect.poll(() => selfPosts(state).length).toBe(1);
  const name = form.getByLabel('ФИО');
  const role = form.getByLabel('Должность');
  await expect(name).not.toBeEditable();
  await expect(role).not.toBeEditable();
  await view(page, 'Данные организации');
  await view(page, 'Участники оценки');
  await role.press('End');
  await role.press('X');
  await expect(role).toHaveValue('Инженер');
  post.release();
  await expect(card(page).locator('[data-member-user-id="18"]')).toBeVisible();
  await expect(form).toHaveCount(0);
  await expect(card(page).locator('form[data-action="add-member"]').getByLabel('Email')).toHaveValue('other-draft@example.test');
  expect(selfPosts(state)).toHaveLength(1);
});

test('PATH05 v2 confirmed membership preserves a newer unsent explicit draft', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const form = await filledSelfForm(page);
  state.selfLoseResponse = true;
  state.collectionStatus = 503;
  await card(page).getByRole('button', { name: 'С обращениями', exact: true }).click();
  await form.getByRole('button', { name: 'Добавить себя', exact: true }).click();
  const check = form.getByRole('button', { name: 'Проверить добавление', exact: true });
  await expect(check).toBeEnabled();
  await form.getByLabel('ФИО').fill('Новый черновик ФИО');
  await form.getByLabel('Должность').fill('  Новая должность  ');
  state.collectionStatus = 200;
  const reads = state.collectionReads;
  await check.click();
  await expect.poll(() => state.collectionReads).toBe(reads + 1);
  const own = card(page).locator('[data-member-user-id="18"]');
  await expect(own).toBeVisible();
  await expect(own).toContainText('Александра Соколова');
  await expect(form.locator('[data-operation-status]')).toHaveText(
    'Вы добавлены в участники. Изменения, внесённые после отправки, не сохранены.');
  await view(page, 'Данные организации');
  await view(page, 'Участники оценки');
  await expect(form.getByLabel('ФИО')).toHaveValue('Новый черновик ФИО');
  await expect(form.getByLabel('Должность')).toHaveValue('  Новая должность  ');
  await expect(form.getByRole('button', { name: 'Добавить себя', exact: true })).toHaveCount(0);
  expect(selfPosts(state)).toHaveLength(1);
  await form.getByRole('button', { name: 'Закрыть черновик', exact: true }).click();
  await expect(form).toHaveCount(0);
  const ordinary = card(page).locator('form[data-action="add-member"]');
  await expect(ordinary.getByLabel('Email')).toHaveValue('other-draft@example.test');
  await expect(ordinary.getByRole('button', { name: 'Добавить себя в участники' })).toHaveCount(0);
});

test('PATH05 R9 an imported collection preserves newer self-participation values', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const form = await filledSelfForm(page);
  state.selfLoseResponse = true;
  state.collectionStatus = 503;
  await card(page).getByRole('button', { name: 'С обращениями', exact: true }).click();
  await form.getByRole('button', { name: 'Добавить себя', exact: true }).click();
  await expect(form.locator('[data-operation-status]')).toContainText('Не удалось подтвердить добавление');
  await form.getByLabel('ФИО').fill('Локальное имя после отправки');
  await form.getByLabel('Должность').fill('Локальная должность после отправки');

  await card(page).getByText('Импорт списка', { exact: true }).click();
  const imported = card(page).locator('form[data-action="import-members"]');
  await imported.locator('input[type="file"]').setInputFiles({
    name: 'synthetic-other.csv', mimeType: 'text/csv',
    buffer: Buffer.from('Email,ФИО,Должность\nother@example.test,Другой участник,Инженер\n'),
  });
  const reads = state.collectionReads;
  const importResponse = page.waitForResponse((response) =>
    new URL(response.url()).pathname === '/users/admin/organizations/3/members/import');
  await imported.getByRole('button', { name: 'Загрузить', exact: true }).click();
  expect((await importResponse).status()).toBe(200);
  await expect(imported.getByRole('status')).toContainText('Импортировано: 1');
  await expect(form.getByLabel('ФИО')).toHaveValue('Локальное имя после отправки');
  await expect(form.getByLabel('Должность')).toHaveValue('Локальная должность после отправки');
  await expect(form.locator('[data-operation-status]')).toHaveText(
    'Вы добавлены в участники. Изменения, внесённые после отправки, не сохранены.');
  await expect(form.getByRole('button', { name: 'Проверить добавление' })).toHaveCount(0);
  await expect(form.getByRole('button', { name: 'Добавить себя', exact: true })).toHaveCount(0);
  await expect(card(page).locator('[data-member-user-id="18"]')).toContainText('Александра Соколова');
  await view(page, 'Данные организации');
  await view(page, 'Участники оценки');
  await expect(form.getByLabel('Должность')).toHaveValue('Локальная должность после отправки');
  expect(state.collectionReads).toBe(reads);
  expect(selfPosts(state)).toHaveLength(1);
  await form.getByRole('button', { name: 'Закрыть черновик' }).click();
  await expect(card(page).locator('form[data-action="add-member"]').getByLabel('Email')).toHaveValue('other-draft@example.test');
});

test('PATH05 R4 return from My Assessment restores the pending operation and selected organization', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  await page.locator('#admin-organization-select').selectOption('4');
  const scope = page.locator('[data-organization-id="4"]');
  await scope.getByRole('button', { name: 'Добавить себя в участники' }).click();
  const form = scope.locator('form[data-action="add-self-participant"]');
  await form.getByLabel('ФИО').fill('Отправленное ФИО');
  await form.getByLabel('Должность').fill('Отправленная должность');
  state.selfPostStalls = Promise.resolve();
  state.collectionStatus = 503;
  await form.getByRole('button', { name: 'Добавить себя', exact: true }).click();
  await expect(form.getByRole('button', { name: 'Проверить добавление' })).toBeEnabled();
  await form.getByLabel('ФИО').fill('Локальное ФИО перед переходом');
  await form.getByLabel('Должность').fill('Локальная должность перед переходом');

  state.collectionStatus = 200;
  await chooseAccountItem(page, 'Моя оценка');
  const empty = page.locator('#admin-assessment-empty-panel');
  const selection = empty.getByRole('combobox', { name: 'Выберите организацию' });
  await expect(selection).toBeVisible();
  const chosenOnEntry = await selection.inputValue();
  await selection.selectOption('4');
  state.collectionStatus = 503;
  await empty.getByRole('button', { name: 'Перейти к участникам и назначению' }).click();
  await expect(form.getByLabel('ФИО')).toHaveValue('Локальное ФИО перед переходом');
  await expect(form.getByLabel('Должность')).toHaveValue('Локальная должность перед переходом');
  expect(chosenOnEntry).toBe('4');

  const [submitted] = selfPosts(state, 4);
  state.selfEnrolledOrganizationId = 4;
  state.selfEnrolled = { user_id: 18, email: submitted.body.email, full_name: submitted.body.missing_details.full_name,
    raw_position: submitted.body.missing_details.role_description, role: 'admin', has_password: true };
  state.collectionStatus = 200;
  const reads = state.collectionReads;
  await form.getByRole('button', { name: 'Проверить добавление' }).click();
  await expect.poll(() => state.collectionReads).toBe(reads + 1);
  await expect(form.locator('[data-operation-status]')).toContainText('Изменения, внесённые после отправки, не сохранены');
  await expect(form.getByLabel('ФИО')).toHaveValue('Локальное ФИО перед переходом');
  await expect(scope.locator('[data-member-user-id="18"]')).toContainText('Отправленное ФИО');
  expect(selfPosts(state, 4)).toHaveLength(1);
  expect(selfPosts(state, 3)).toHaveLength(0);
});

for (const scope of ['organization', 'account']) {
  test('PATH05 discards an in-flight result after switching ' + scope, async ({ page }) => {
    const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
    const form = await filledSelfForm(page);
    const post = gate();
    state.selfPostGate = post.promise;
    state.selfPostStatus = 422;
    await form.getByRole('button', { name: 'Добавить себя', exact: true }).click();
    await expect.poll(() => selfPosts(state).length).toBe(1);
    let nextCard = card(page);
    if (scope === 'organization') {
      await page.locator('#admin-organization-select').selectOption('4');
      nextCard = page.locator('[data-organization-id="4"]');
    } else {
      state.nextUser = { id: 19, email: 'other-admin@example.test', full_name: null };
      await chooseAccountItem(page, 'Выйти');
      await expect(page.locator('#auth-panel')).toBeVisible();
      await page.locator('#email-input').fill(state.nextUser.email);
      await page.locator('#request-magic-link-button').click();
      await page.locator('#magic-token-input').fill('Synthetic-password-1!');
      await page.locator('#verify-magic-link-button').click();
    }
    const ordinary = nextCard.locator('form[data-action="add-member"]');
    await expect(ordinary.getByLabel('Email')).toHaveValue('');
    await ordinary.getByRole('button', { name: 'Добавить себя в участники' }).click();
    const nextForm = nextCard.locator('form[data-action="add-self-participant"]');
    await expect(nextForm.getByLabel('ФИО')).toHaveValue('');
    await nextForm.getByLabel('ФИО').fill('Новый черновик');
    const oldResponse = page.waitForResponse((response) =>
      response.url().endsWith('/organizations/3/members') && response.status() === 422);
    post.release();
    await oldResponse;
    await settled(page);
    await expect(nextForm.getByLabel('ФИО')).toHaveValue('Новый черновик');
    await expect(nextForm.locator('[data-operation-status]')).toHaveCount(0);
    await expect(nextForm.getByRole('button', { name: 'Добавить себя', exact: true })).toBeEnabled();
  });
}

test('PATH05 ordinary form adds the signed-in administrator and displays the saved row', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], selfEnrollment: true });
  const organization = card(page);
  const ordinary = organization.locator('form[data-action="add-member"]');
  await organization.getByRole('button', { name: 'С обращениями', exact: true }).click();
  await ordinary.getByLabel('Email').fill('synthetic-admin@example.test');
  await ordinary.getByLabel('ФИО').fill('Синтетический администратор');
  await ordinary.getByLabel('Должность').fill('Инженер');
  await ordinary.getByRole('button', { name: 'Добавить', exact: true }).click();
  await expect(organization.locator('[data-member-user-id="18"]')).toBeVisible();
  await expect(organization.getByRole('button', { name: 'С обращениями', exact: true })).toBeVisible();
  await expect(ordinary.getByLabel('Email')).toHaveValue('');
  const posts = state.requests.filter((r) => r.method === 'POST' && r.path === '/users/admin/organizations/3/members');
  expect(posts.map((r) => r.body)).toEqual([{
    email: 'synthetic-admin@example.test', full_name: 'Синтетический администратор', role_description: 'Инженер',
  }]);
});

test('student program uses the ordinary member and assignment forms without a job title', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, rolesMode: 'student', saved: [revision('pilot-11')] });
  const organization = card(page);
  const add = organization.locator('form[data-action="add-member"]');
  if (!await add.isVisible()) await organization.getByText('Добавить участников', { exact: true }).click();
  await expect(add).toBeVisible();
  await expect(add.locator('[name="role_description"]')).toHaveCount(0);
  await add.locator('[name="email"]').fill('new-student@example.test');
  await add.locator('[name="full_name"]').fill('Новый синтетический студент');
  await add.getByRole('button', { name: 'Добавить', exact: true }).click();
  await expect.poll(() => state.requests.find((request) => request.method === 'POST' && request.path.endsWith('/members'))?.body.role_description).toBe('');
  await organization.locator('input[name="invitation_email"]').check();
  const assign = organization.locator('form[data-action="assign-member-assessment"]');
  await expect(assign.locator('[name="role_profile_version_id"]')).toHaveValue('96');
  await expect(assign.locator('option[disabled]').filter({ hasText: /Специалист/ })).toHaveCount(1);
  await assign.getByRole('button', { name: 'Назначить оценку', exact: true }).click();
  await expect.poll(() => scopedPosts(state).find((request) => request.path.endsWith('/assessment-assignments'))?.body)
    .toMatchObject({ assignment_ref: 'pilot-11', user_ids: [28], role_profile_version_id: 96,
      program_definition_id: 11 });
  expect(state.requests.some((request) => request.path.endsWith('/assessment-source-options'))).toBe(false);
});

for (const program of [11, 12]) test(
  `ADM-PROGRAM rendered Specialist assignment pins edition ${program}`, async ({ page }) => {
    const state = await fixture(page, { superadmin: false, program, rolesMode: 'specialist-editions',
      saved: [revision('pilot-11')] });
    const organization = card(page);
    await organization.locator('input[name="invitation_email"]').check();
    const form = organization.locator('form[data-action="assign-member-assessment"]');
    await expect(form).toHaveAttribute('data-assessment-program-id', String(program));
    const stale = program === 11 ? 12 : 11;
    await form.evaluate((node, id) => { node.dataset.assessmentProgramId = String(id); }, stale);
    await form.getByRole('button', { name: 'Назначить оценку', exact: true }).click();
    await expect(organization.locator('[data-operation-status]')).toHaveText(
      'Программа оценки изменилась. Проверьте подключение и выберите участников заново.',
    );
    expect(scopedPosts(state)).toEqual([]);
    await form.evaluate((node, id) => { node.dataset.assessmentProgramId = String(id); }, program);
    await form.getByRole('button', { name: 'Назначить оценку', exact: true }).click();
    await expect.poll(() => scopedPosts(state)[0]?.body).toMatchObject({
      assignment_ref: 'pilot-11', program_definition_id: program, user_ids: [28],
    });
  },
);

test('REMAIN-03 unknown invitation survives reload and reads the same operation', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-11-17T12:00:00Z') });
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  state.invitationLoseResponse = true;
  state.invitationReadStatus = 503;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect(page.locator('.admin-invitation-recovery')).toBeVisible();
  expect(state.invitationPosts).toBe(1);
  const firstPost = state.requests.find((request) => request.path.endsWith('/personal-invitations') && request.method === 'POST');
  expect(firstPost.body.operation_id).toBeTruthy();
  await page.reload();
  await expect(page.locator('.admin-invitation-recovery')).toBeVisible();
  state.invitationReadStatus = 200;
  await page.getByRole('button', { name: 'Проверить отправку', exact: true }).click();
  await expect(page.locator('.admin-invitation-recovery')).toHaveCount(0);
  expect(state.invitationPosts).toBe(1);
  expect(state.requests.some((request) => request.path.includes('/personal-invitations/operations/' +
    firstPost.body.operation_id))).toBe(true);
  await expect(page.locator('#admin-organizations-status')).toContainText('Приняты сервисом: 1. Не отправлены: 0. Исход уточняется: 0');
  await card(page).locator('[data-action="open-member-card"]').first().click();
  const details = page.locator('.admin-member-card-dialog .admin-invitation-details');
  await details.locator('summary').click();
  await expect(details).toContainText('17.11.2026');
});

test('REMAIN-03 precommit loss retries the same identity after reload', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  state.invitationLoseBeforeCommit = true;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect(page.locator('.admin-invitation-recovery')).toBeVisible();
  const first = state.requests.find((request) => request.path.endsWith('/personal-invitations') && request.method === 'POST');
  expect(state.invitationItems).toBeNull();
  await page.reload();
  await expect(page.locator('.admin-invitation-recovery')).toBeVisible();
  state.invitationLoseBeforeCommit = false;
  await page.getByRole('button', { name: 'Проверить отправку', exact: true }).click();
  await expect(page.locator('#admin-organizations-status')).toContainText('Результат этой попытки пока не найден');
  expect(state.invitationPosts).toBe(1);
  await page.locator('.admin-invitation-recovery [data-action="recover-member-invitation"]').click();
  await expect(page.locator('.admin-invitation-recovery')).toHaveCount(0);
  const posts = state.requests.filter((request) => request.path.endsWith('/personal-invitations') && request.method === 'POST');
  expect(posts).toHaveLength(2);
  expect(posts[1].body.operation_id).toBe(first.body.operation_id);
  expect(state.invitationItems).toHaveLength(1);
});

test('REMAIN-03 a new invitation does not discard older unresolved identities', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  await page.evaluate(() => {
    const operations = Array.from({ length: 20 }, (_, index) => {
      const email = `old-${index}@example.test`;
      return { requestKey: `18:3:pilot-11:${email}`, operationId: `old-operation-${index}`,
        organizationId: 3, assignmentRef: 'pilot-11', emails: [email] };
    });
    localStorage.setItem('agent4k.pendingInvitations.18', JSON.stringify(operations));
  });
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect.poll(() => state.invitationPosts).toBe(1);
  await expect(page.locator('#admin-organizations-status')).toContainText('Приняты сервисом: 1. Не отправлены: 0. Исход уточняется: 0');
  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('agent4k.pendingInvitations.18')));
  expect(saved).toHaveLength(20);
  expect(saved[0].operationId).toBe('old-operation-0');
});

test('REMAIN-03 late invitation result cannot change a newer view', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  const pending = gate(); state.invitationPostGate = pending.promise;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect.poll(() => state.invitationPosts).toBe(1);
  await view(page, 'Данные организации');
  pending.release();
  await expect.poll(() => page.locator('#admin-organizations-status').textContent()).not.toContain('Приняты сервисом: 1');
  await view(page, 'Участники оценки');
  await expect(page.locator('.admin-invitation-recovery')).toHaveCount(0);
});

test('REMAIN-03 late invitation result cannot change a logged-out actor', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  const pending = gate(); state.invitationPostGate = pending.promise;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect.poll(() => state.invitationPosts).toBe(1);
  await chooseAccountItem(page, 'Выйти');
  await expect(page.locator('#auth-panel')).toBeVisible();
  pending.release();
  await expect(page.locator('#admin-organizations-status')).not.toContainText('Приняты сервисом: 1');
  await expect(page.locator('#admin-organizations-panel')).toBeHidden();
});

test('REMAIN-03 batch reports each recipient and rejects extra response item', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')], additionalMembers: [
    { user_id: 29, email: 'second@example.test', full_name: 'Второй синтетический участник',
      role: 'member', assessment_assignments: [], assessment_stages: {} },
  ] });
  state.invitationStatuses = ['error', 'accepted'];
  state.invitationResponseItems = [
    { email: 'synthetic-member@example.test', status: 'accepted' },
    { email: 'second@example.test', status: 'accepted' },
    { email: 'foreign@example.test', status: 'accepted' },
  ];
  await card(page).locator('input[name="select_all_participants"]').check();
  await card(page).locator('form[data-action="send-member-invitations"] button').click();
  await expect(page.locator('#admin-organizations-status')).toContainText('Приняты сервисом: 1. Не отправлены: 1. Исход уточняется: 0');
  await expect(page.locator('#admin-organizations-status')).not.toContainText('foreign@example.test');
  expect(state.invitationPosts).toBe(1);
  expect(state.requests.filter((request) => request.path.includes('/personal-invitations/operations/')).length).toBe(1);
});

test('REMAIN-03 does not send when operation cannot survive reload', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  await page.evaluate(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (String(key).startsWith('agent4k.pendingInvitations.')) throw new Error('synthetic storage refusal');
      return original.call(this, key, value);
    };
  });
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect(page.locator('#admin-organizations-status')).toContainText('Не удалось подготовить отправку. Приглашения ещё не отправлялись');
  expect(state.invitationPosts).toBe(0);
});

for (const invalid of ['partial', 'duplicate', 'extra']) {
  test(`REMAIN-03 ${invalid} batch response stays unknown without exact readback`, async ({ page }) => {
    const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
    state.invitationReadStatus = 503;
    const item = { email: 'synthetic-member@example.test', status: 'accepted' };
    state.invitationResponseItems = invalid === 'partial' ? [] : invalid === 'duplicate'
      ? [item, item] : [item, { email: 'foreign@example.test', status: 'accepted' }];
    await card(page).locator('[data-action="send-member-invitation"]').click();
    await expect(page.locator('#admin-organizations-status')).toContainText('Исход отправки пока неизвестен');
    await expect(page.locator('.admin-invitation-recovery')).toBeVisible();
    expect(state.invitationPosts).toBe(1);
  });
}

test('REMAIN-03 deferred refusal cannot update a newer view', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  const pending = gate(); state.invitationPostGate = pending.promise;
  state.invitationPostStatus = 400;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect.poll(() => state.invitationPosts).toBe(1);
  await view(page, 'Данные организации');
  pending.release();
  await expect(page.locator('#admin-organizations-status')).not.toContainText('Синтетический отказ операции');
});

test('REMAIN-03 confirmed result survives organization refresh failure', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  state.collectionStatus = 503;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect(page.locator('#admin-organizations-status')).toContainText('Приняты сервисом: 1. Не отправлены: 0. Исход уточняется: 0');
  await expect(page.locator('#admin-organizations-status')).toContainText('Список участников пока не обновлён');
  await expect(page.locator('.admin-invitation-recovery')).toHaveCount(0);
});

for (const superadmin of [false, true]) {
  test(`ADM-PROGRAM AC01 absent ${superadmin ? 'superadmin' : 'admin'}: role-specific forms and commands`, async ({ page }, info) => {
    const state = await fixture(page, { superadmin, program: null, saved: [revision('pilot-11')] });
    if (superadmin) {
      await expectPlatformProgramOnly(page, state);
      await expect(connectForm(page).locator('[data-program-connection-state]')).toHaveText('Программа ещё не подключена.');
      await expect(connectForm(page).locator('[name="program_definition_id"]')).toHaveValue('');
    } else {
      const message = 'Программа оценки не подключена. Обратитесь к суперадминистратору.';
      await expect(card(page).locator('.admin-assignment-readiness')).toHaveCount(0);
      const help = card(page).locator('.admin-member-action-help');
      await help.locator('summary').click();
      await expect(help.getByText(message, { exact: true })).toBeVisible();
      await expect(card(page).locator('form[data-action="assign-member-assessment"]')).toHaveCount(0);
      await view(page, 'Данные организации');
      await expect(manual(page).locator('[name="assignment_ref"]')).toHaveCount(0);
      await expect(card(page).locator('.admin-data-readiness')).toContainText(message);
      await expect(manual(page)).not.toContainText('исторический ключ');
      await manual(page).locator('[name="purpose"]').fill('Синтетическая цель до подключения');
      await forcedSubmit(manual(page));
      await settled(page);
      await view(page, 'Анкета');
      await expect(csv(page).locator('[name="assignment_ref"]')).toHaveCount(0);
      await expect(csv(page)).toContainText(message);
      await expect(csv(page)).not.toContainText('исторический ключ');
      await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
      await csv(page).locator('input[type="file"]').setInputFiles(file('absent'));
      await forcedSubmit(csv(page));
      await settled(page);
    }
    expect(scopedPosts(state)).toEqual([]);
    if (!superadmin) {
      await expect(connectForm(page)).toHaveCount(0);
      await view(page, 'Данные организации');
      await expect(card(page).locator('form[data-action="update-profile"]')).toHaveCount(0);
      expect(state.requests.some((r) => r.path === '/users/admin/organizations/3' && r.method === 'PATCH')).toBe(false);
    }
    await evidence(page, state, info, `absent-${superadmin ? 'superadmin' : 'admin'}`);
  });
}

for (const superadmin of [false, true]) test(`ADM-PROGRAM AC02 unknown ${superadmin ? 'superadmin' : 'admin'}: no invented scope`, async ({ page }, info) => {
  const state = await fixture(page, { superadmin, unknown: true });
  if (superadmin) {
    await expectPlatformProgramOnly(page, state);
    await expect(connectForm(page).locator('[data-program-connection-state]')).toHaveText('Результат подключения пока не подтверждён.');
    await expect(connectForm(page).getByRole('button', { name: 'Проверить состояние подключения' })).toBeVisible();
  } else {
    await expect(card(page).locator('.admin-assignment-readiness')).toHaveCount(0);
    const help = card(page).locator('.admin-member-action-help');
    await help.locator('summary').click();
    await expect(help).toContainText('Подключение программы пока не подтверждено');
    await expect(help.getByRole('button', { name: 'Проверить состояние подключения' })).toBeVisible();
    await expect(card(page).locator('form[data-action="assign-member-assessment"]')).toHaveCount(0);
  }
  for (const [label, form] of (superadmin ? [] : [['Данные организации', manual(page)], ['Анкета', csv(page)]])) {
    await view(page, label);
    const programStatus = label === 'Данные организации' ? card(page).locator('.admin-data-readiness') : form;
    await expect(programStatus).toContainText('Подключение программы пока не подтверждено');
    await expect(form.locator('[name="assignment_ref"]')).toHaveCount(0);
    if (label === 'Данные организации') {
      await form.locator('[name="purpose"]').fill('Синтетическая цель без подключения');
    } else {
      await form.locator('input[type="file"]').setInputFiles(file('unknown-initial'));
    }
    await forcedSubmit(form);
  }
  expect(scopedPosts(state)).toEqual([]);
  await evidence(page, state, info, 'unknown-initial');
});

async function readExternalConnection(page, state, program) {
  state.program = program;
  const people = card(page).getByRole('button', { name: 'Участники оценки', exact: true });
  if (await people.getAttribute('aria-pressed') === 'true') await view(page, 'Данные организации');
  await chooseAccountItem(page, 'Управление');
}

test('ADM-PROGRAM AC04 absent to first connection preserves both unscoped drafts', async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false, program: null });
  await view(page, 'Данные организации');
  await manual(page).locator('[name="purpose"]').fill('Синтетическая цель вручную');
  await manual(page).locator('[name="organization_name"]').fill('Синтетические первые сведения');
  await view(page, 'Анкета');
  await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
  await csv(page).locator('input[type="file"]').setInputFiles(file('first'));
  await readExternalConnection(page, state, 11);
  await expect(csv(page).locator('[name="assignment_ref"]')).toHaveValue('pilot-11');
  await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
  await view(page, 'Анкета');
  await expect(csv(page).locator('[data-csv-reselect]')).toBeVisible();
  await view(page, 'Данные организации');
  await expect(manual(page).locator('[name="purpose"]')).toHaveValue('Синтетическая цель вручную');
  await expect(manual(page).locator('[name="organization_name"]')).toHaveValue('Синтетические первые сведения');
  expect(scopedPosts(state)).toEqual([]);
  await evidence(page, state, info, 'first-connection-drafts');
});

test('ADM-PROGRAM AC02 unknown keeps old A inert; GET-only recovery uses exact B', async ({ page }, info) => {
  const state = await fixture(page, { saved: [revision('pilot-11')] });
  const visibleProgram = connectForm(page).locator('[data-program-connection-state]');
  await expect(visibleProgram).toContainText('Синтетическая программа 11');
  state.losePut = true; state.failRead = true;
  await connectForm(page).locator('[name="program_definition_id"]').selectOption('12');
  await connectForm(page).getByRole('button', { name: 'Подключить', exact: true }).click();
  await expect(connectForm(page)).toContainText('Результат подключения не подтверждён');
  await expect(visibleProgram).toHaveText('Результат подключения пока не подтверждён.');
  await expect(connectForm(page).getByRole('button', { name: 'Подключить', exact: true })).toBeDisabled();
  await expectPlatformProgramOnly(page, state);
  expect(scopedPosts(state)).toEqual([]);
  const puts = state.puts, reads = state.reads;
  state.failRead = false;
  await connectForm(page).getByRole('button', { name: 'Проверить состояние подключения', exact: true }).click();
  await expect(visibleProgram).toHaveText('Подключено: Синтетическая программа 12 · synthetic-12');
  await expect(connectForm(page).locator('[name="program_definition_id"]')).toHaveValue('12');
  await expect(card(page).locator('.admin-questionnaire-preview')).toHaveCount(0);
  expect(state.puts).toBe(puts); expect(state.reads).toBe(reads + 1);
  await evidence(page, state, info, 'unknown-to-exact-B');
});

test('ADM-PROGRAM AC04 manual and CSV authors remain scoped across A to B to A; file reselect is explicit', async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false });
  await view(page, 'Данные организации');
  await manual(page).locator('[name="purpose"]').fill('Синтетическая цель A');
  await manual(page).locator('[name="organization_name"]').fill('Синтетическая организация A');
  await view(page, 'Анкета');
  await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
  await csv(page).locator('input[type="file"]').setInputFiles(file('A'));
  await readExternalConnection(page, state, 12);
  await expect(csv(page).locator('[name="assignment_ref"]')).toHaveValue('pilot-12');
  await view(page, 'Анкета');
  await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
  await csv(page).locator('input[type="file"]').setInputFiles(file('B'));
  await view(page, 'Данные организации');
  await expect(manual(page).locator('[name="purpose"]')).toHaveValue('');
  await expect(manual(page).locator('[name="organization_name"]')).toHaveValue('Синтетическая организация');
  await manual(page).locator('[name="purpose"]').fill('Синтетическая цель B');
  await manual(page).locator('[name="organization_name"]').fill('Синтетическая организация B');
  await readExternalConnection(page, state, 11);
  await expect(manual(page).locator('[name="assignment_ref"]')).toHaveValue('pilot-11');
  await expect(manual(page).locator('[name="purpose"]')).toHaveValue('Синтетическая цель A');
  await expect(manual(page).locator('[name="organization_name"]')).toHaveValue('Синтетическая организация A');
  await view(page, 'Анкета');
  await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
  await expect(csv(page).locator('[data-csv-reselect]')).toContainText('Выберите CSV-файл повторно');
  await expect(csv(page).locator('[data-csv-reselect]')).toHaveAttribute('data-csv-reselect', 'synthetic-A.csv');
  expect(await csv(page).locator('input[type="file"]').evaluate((input) => input.files.length)).toBe(0);
  expect(scopedPosts(state)).toEqual([]);
  await evidence(page, state, info, 'A-B-A-drafts');
});

for (const channel of ['manual', 'csv']) {
  test(`ADM-PROGRAM AC02 confirmed ${channel}: tampered hidden ref cannot preview`, async ({ page }, info) => {
    const state = await fixture(page, { superadmin: false });
    await view(page, channel === 'manual' ? 'Данные организации' : 'Анкета');
    const form = channel === 'manual' ? manual(page) : csv(page);
    await expect(form.locator('[name="source_author"]')).toHaveCount(0);
    if (channel === 'csv') await form.locator('input[type="file"]').setInputFiles(file('tamper'));
    await form.locator('[name="assignment_ref"]').evaluate((input) => { input.value = 'invented-or-stale-ref'; });
    await forcedSubmit(form);
    await settled(page);
    expect(scopedPosts(state)).toEqual([]);
    await expect(card(page).locator('[data-operation-status]').last()).toContainText('Подключённая программа изменилась');
    await evidence(page, state, info, `tampered-${channel}`);
  });
}

test('ADM-PROGRAM AC02 delayed CSV File.text is rechecked after scope becomes unknown', async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  await view(page, 'Анкета');
  await expect(csv(page).locator('[name="source_author"]')).toHaveCount(0);
  await csv(page).locator('input[type="file"]').setInputFiles(file('delayed-A'));
  // Delay this selected native File's read only; product handlers remain intact.
  await csv(page).locator('input[type="file"]').evaluate((input) => {
    const selected = input.files[0], originalText = selected.text.bind(selected);
    selected.text = () => new Promise((resolve, reject) => {
      window.__releaseSyntheticCsv = () => originalText().then(resolve, reject);
    });
  });
  await forcedSubmit(csv(page));
  await seedStaleCollectionThroughAssignment(page, state);
  await view(page, 'Анкета');
  await expect(csv(page)).toContainText('Подключение программы пока не подтверждено');
  await page.evaluate(() => window.__releaseSyntheticCsv());
  await settled(page);
  expect(scopedPosts(state).filter((request) => request.path.includes('/questionnaire/'))).toEqual([]);
  await evidence(page, state, info, 'delayed-CSV-scope');
});

async function seedStaleCollectionThroughAssignment(page, state) {
  await view(page, 'Участники оценки');
  await card(page).locator('input[name="invitation_email"]').check();
  state.collectionStatus = 503;
  const reads = state.collectionReads;
  await card(page).locator('form[data-action="assign-member-assessment"]')
    .getByRole('button', { name: 'Назначить оценку', exact: true }).click();
  await expect.poll(() => state.collectionReads).toBe(reads + 1);
  await expect(page.locator('[data-organizations-stale]')).toBeVisible();
}

for (const channel of ['manual', 'csv']) test(
  `ADM-PROGRAM AC04 failed refresh retains latest ${channel} edits`,
  async ({ page }, info) => {
    const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
    await seedStaleCollectionThroughAssignment(page, state);
    await view(page, channel === 'manual' ? 'Данные организации' : 'Анкета');
    const form = channel === 'manual' ? manual(page) : csv(page);
    if (channel === 'manual') {
      await form.locator('[name="purpose"]').fill('Синтетическая цель после начала GET');
      await form.locator('[name="organization_name"]').fill('Синтетические live сведения после начала GET');
    } else {
      await form.locator('input[type="file"]').setInputFiles(file('live-after-GET'));
    }
    await expect(page.locator('[data-organizations-stale]')).toBeVisible();
    const programStatus = channel === 'manual' ? card(page).locator('.admin-data-readiness') : form;
    await expect(programStatus).toContainText('Подключение программы пока не подтверждено');
    if (channel === 'manual') {
      await expect(form.locator('[name="purpose"]')).toHaveValue('Синтетическая цель после начала GET');
      await expect(form.locator('[name="organization_name"]')).toHaveValue('Синтетические live сведения после начала GET');
    } else {
      expect(await form.locator('input[type="file"]').evaluate((input) => input.files?.[0]?.name))
        .toBe('synthetic-live-after-GET.csv');
    }
    // Now use the actual safe-refresh affordance; modify the same form again
    // while its GET is pending. This distinguishes latest input from snapshot.
    const nextPending = gate(), nextReads = state.collectionReads;
    state.collectionGate = nextPending.promise;
    await page.getByRole('button', { name: 'Обновить безопасно', exact: true }).click();
    await expect.poll(() => state.collectionReads).toBe(nextReads + 1);
    await expect(page.getByRole('button', { name: 'Обновить безопасно', exact: true })).toBeDisabled();
    if (channel === 'manual') {
      await form.locator('[name="purpose"]').fill('Новая синтетическая цель');
    }
    nextPending.release();
    await expect(page.getByRole('button', { name: 'Обновить безопасно', exact: true })).toBeEnabled();
    if (channel === 'manual') {
      await expect(form.locator('[name="purpose"]')).toHaveValue('Новая синтетическая цель');
    } else {
      await expect(form.locator('[data-csv-reselect]')).toHaveAttribute('data-csv-reselect', 'synthetic-live-after-GET.csv');
    }
    await expect(programStatus).toContainText('Подключение программы пока не подтверждено');
    expect(scopedPosts(state).filter((request) => !request.path.endsWith('/assessment-assignments'))).toEqual([]);
    await evidence(page, state, info, `failed-refresh-latest-${channel}`);
  },
);

for (const [label, status] of [['successful', 200], ['failed', 503]]) {
  test('ADM-PROGRAM AC04 older ' + label + ' collection GET cannot invalidate exact B readback', async ({ page }, info) => {
    const state = await fixture(page);
    const pending = gate(), reads = state.collectionReads;
    state.collectionStatus = status;
    state.collectionGate = pending.promise;
    await card(page).getByRole('link', { name: 'Администраторы', exact: true }).click();
    const add = card(page).locator('form[data-action="add-admin"]');
    await add.getByRole('textbox', { name: 'Рабочая почта' }).fill('new-admin@example.test');
    await add.getByRole('button', { name: 'Добавить', exact: true }).click();
    await expect.poll(() => state.collectionReads).toBe(reads + 1);
    await card(page).getByRole('link', { name: 'Обзор', exact: true }).click();
    await connectForm(page).locator('[name="program_definition_id"]').selectOption('12');
    await connectForm(page).getByRole('button', { name: 'Подключить', exact: true }).click();
    await expect(connectForm(page)).toContainText('Опубликованная версия программы подключена');
    const oldResponse = page.waitForResponse((response) =>
      new URL(response.url()).pathname === '/users/admin/organizations' && response.request().method() === 'GET');
    pending.release();
    expect((await oldResponse).status()).toBe(status);
    await settled(page);
    await expect(connectForm(page).locator('[data-program-connection-state]'))
      .toHaveText('Подключено: Синтетическая программа 12 · synthetic-12');
    await expect(page.locator('[data-organizations-stale]')).toHaveCount(0);
    await evidence(page, state, info, 'older-' + label + '-collection-after-B-readback');
  });
}

test('ADM-PROGRAM AC02 older import collection cannot authorize stale program A', async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false });
  const pending = gate(); state.importGate = pending.promise;
  await card(page).getByText('Импорт списка', { exact: true }).click();
  const form = card(page).locator('form[data-action="import-members"]');
  await form.locator('input[type="file"]').setInputFiles({
    name: 'synthetic-members.csv', mimeType: 'text/csv',
    buffer: Buffer.from('Email,ФИО,Должность\nnew-member@example.test,Синтетический участник,Специалист\n'),
  });
  await form.getByRole('button', { name: 'Загрузить', exact: true }).click();
  await expect.poll(() => state.requests.some((r) => r.path.endsWith('/members/import'))).toBe(true);
  const reads = state.collectionReads;
  await readExternalConnection(page, state, 12);
  await view(page, 'Данные организации');
  await expect(manual(page).locator('[name="assignment_ref"]')).toHaveValue('pilot-12');
  const importResponse = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith('/members/import'));
  pending.release();
  await importResponse;
  await expect.poll(() => state.collectionReads).toBe(reads + 2);
  await settled(page);
  await expect(manual(page).locator('[name="assignment_ref"]')).toHaveValue('pilot-12');
  expect(scopedPosts(state)).toEqual([]);
  await evidence(page, state, info, 'import-before-new-B-collection');
});

test('ADM-PROGRAM AC02 old program GET cannot confirm A over a newer collection B', async ({ page }, info) => {
  const state = await fixture(page, { unknown: true });
  const pending = gate(); state.programReadGate = pending.promise;
  const check = connectForm(page).getByRole('button', { name: 'Проверить состояние подключения', exact: true });
  const visibleProgram = connectForm(page).locator('[data-program-connection-state]');
  await check.click();
  await expect.poll(() => state.reads).toBe(1);
  state.unknown = false; state.program = 12;
  await page.locator('.platform-navigation [data-platform-section="organizations"]').click();
  await page.locator('#platform-org-rows [data-org-id="3"][data-platform-org-view="card"]').click();
  await expect(visibleProgram).toHaveText('Результат подключения пока не подтверждён.');
  const readback = page.waitForResponse((r) => new URL(r.url()).pathname.endsWith('/assessment-program'));
  pending.release(); await readback; await settled(page);
  await expect(visibleProgram).toHaveText('Результат подключения пока не подтверждён.');
  await expectPlatformProgramOnly(page, state);
  expect(scopedPosts(state)).toEqual([]);
  state.programReadGate = null;
  await check.click();
  await expect(visibleProgram).toHaveText('Подключено: Синтетическая программа 12 · synthetic-12');
  expect(state.puts).toBe(0); expect(state.reads).toBe(2);
  await evidence(page, state, info, 'old-program-GET-newer-B-collection');
});

for (const scenario of [
  { name: 'role unknown, questionnaire confirmed', rolesMode: 'unknown', confirmed: true, label: 'актуальность не проверена', reason: 'Не удалось проверить доступные роли', blockers: 1 },
  { name: 'no allowed roles, questionnaire confirmed', rolesMode: 'none', confirmed: true, label: 'недоступна', reason: 'нет доступной роли', blockers: 1 },
  { name: 'unavailable role and unconfirmed questionnaire', rolesMode: 'unavailable', confirmed: false, label: 'Синтетическая роль · недоступна', reason: 'Опубликованная версия роли недоступна', blockers: 2 },
  { name: 'available role, unconfirmed exact questionnaire', rolesMode: 'available', confirmed: false, label: 'Синтетическая роль', reason: 'Анкета для выбранной оценки не подтверждена', blockers: 1 },
  { name: 'available role and confirmed exact questionnaire', rolesMode: 'available', confirmed: true, label: 'Синтетическая роль', blockers: 0 },
]) test(`ADM-PROGRAM readiness confirmed: ${scenario.name}`, async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false, rolesMode: scenario.rolesMode,
    saved: [revision(scenario.confirmed ? 'pilot-11' : 'old-program')] });
  await expect(card(page).locator('.admin-assignment-readiness')).toHaveCount(0);
  const help = card(page).locator('.admin-member-action-help');
  const button = card(page).locator('form[data-action="assign-member-assessment"] button');
  if (scenario.blockers) {
    await help.locator('summary').click();
    await expect(help).toContainText(scenario.reason);
    await expect(help.locator('p, li').filter({ hasText: /роль|роли|Анкета/ })).toHaveCount(scenario.blockers);
    if (!scenario.confirmed) await expect(help.getByRole('button', { name: 'Открыть данные организации' })).toBeVisible();
    await expect(button).toHaveCount(0);
    expect(scopedPosts(state)).toEqual([]);
  } else {
    await expect(help).toHaveCount(0);
    await card(page).locator('input[name="invitation_email"]').check();
    await expect(button).toBeEnabled(); await button.click();
    await expect.poll(() => scopedPosts(state).length).toBe(1);
    expect(scopedPosts(state)[0].body.assignment_ref).toBe('pilot-11');
    expect(scopedPosts(state)[0].body.role_profile_version_id).toBe(92);
  }
  await view(page, 'Данные организации');
  const readiness = card(page).locator('.admin-data-readiness');
  await expect(readiness.locator('dt:text-is("Роль в оценке") + dd')).toHaveText(scenario.label);
  await expect(readiness.locator('dt:text-is("Анкета") + dd')).toHaveText(scenario.confirmed ? 'подтверждена' : 'не подтверждена');
  await expect(card(page).locator('form[data-action="update-profile"]')).toHaveCount(0);
  await evidence(page, state, info, 'confirmed-readiness-' + scenario.rolesMode);
});

test('ADM-PROGRAM readiness cached confirmation plus failed read stays unknown', async ({ page }, info) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  state.questionnaireStatus = 503;
  await readExternalConnection(page, state, 11);
  await view(page, 'Данные организации');
  await expect(card(page).locator('.admin-questionnaire-load-state.error').first()).toBeVisible();
  const readiness = card(page).locator('.admin-data-readiness');
  await expect(readiness.locator('dt:text-is("Анкета") + dd')).toHaveText('подтверждена по сохранённой редакции; актуальность не проверена');
  await view(page, 'Участники оценки');
  const help = card(page).locator('.admin-member-action-help');
  await help.locator('summary').click();
  await expect(help).toContainText('Не удалось проверить сохранённую анкету');
  await expect(help).not.toContainText('Анкета для выбранной оценки не подтверждена');
  await expect(card(page).locator('form[data-action="assign-member-assessment"]')).toHaveCount(0);
  expect(scopedPosts(state)).toEqual([]);
  await evidence(page, state, info, 'cached-confirmation-read-unknown');
});

test('F16 organization administrator processing dialog is read only across Escape and program switch', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, memberStage: {
    code: 'processing', action: 'open_processing', assignment_id: 41,
    cycle_id: '11111111-1111-4111-8111-111111111111',
    label: 'Готовится отчёт',
  } });
  await view(page, 'Участники оценки');
  await card(page).locator('[data-action="open-member-processing"]').click();
  const dialog = page.locator('dialog.admin-member-card-dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole('heading', { name: 'Обработка результата' })).toBeVisible();
  await expect(dialog).toContainText('Прохождение завершено. Готовится отчёт.');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  expect(state.requests.filter((request) => ['POST', 'PATCH'].includes(request.method))).toEqual([]);
  await readExternalConnection(page, state, 12);
  await view(page, 'Участники оценки');
  await expect(card(page).locator('[data-action="open-member-processing"]')).toHaveCount(0);
  expect(state.requests.filter((request) => request.method === 'POST')).toEqual([]);
});

for (const rolesMode of ['retired', 'withdrawn']) test(
  'U1 снятая программа исключает новые приглашения ' + rolesMode, async ({ page }) => {
    const state = await fixture(page, { superadmin: false, program: 11, rolesMode,
      saved: [revision('pilot-11')], additionalMembers: [{
        user_id: 29, email: 'previous-invite@example.test', full_name: 'Участник с прежней ссылкой',
        invitation_id: 201, invitation_assignment_ref: 'pilot-11',
        invitation_delivery_status: 'accepted', invitation_link_status: 'expired',
      }, {
        user_id: 30, email: 'active-invite@example.test', full_name: 'Участник с действующей ссылкой',
        invitation_id: 202, invitation_assignment_ref: 'pilot-11',
        invitation_delivery_status: 'accepted', invitation_link_status: 'active',
      }] });
    const organization = card(page);
    await expect(organization.locator('.admin-organization-head')).toContainText('Прежняя программа недоступна');
    await expect(organization.locator('[data-action="send-member-invitation"]:enabled')).toHaveCount(0);
    await expect(organization.locator('input[name="invitation_email"][data-bulk-for~="invite"]:enabled')).toHaveCount(0);
    await expect(organization.locator('form[data-action="send-member-invitations"] button:enabled')).toHaveCount(0);
    await expect(organization.locator('[data-member-user-id="29"]')).toContainText('Срок ссылки истёк');
    await expect(organization.locator('[data-member-user-id="29"]')).not.toContainText('Можно отправить новое приглашение');
    await expect(organization.locator('[data-member-user-id="30"] [data-action="revoke-member-invitation"]')).toHaveCount(1);
    expect(state.invitationPosts).toBe(0);
  },
);

test('U1 снятая программа позволяет проверить прежнее приглашение без повторной отправки', async ({ page }) => {
  const state = await fixture(page, { superadmin: false, saved: [revision('pilot-11')] });
  state.invitationLoseBeforeCommit = true;
  await card(page).locator('[data-action="send-member-invitation"]').click();
  await expect(page.locator('.admin-invitation-recovery')).toBeVisible();
  expect(state.invitationPosts).toBe(1);
  const send = state.requests.find((request) => request.path.endsWith('/personal-invitations') && request.method === 'POST');
  state.rolesMode = 'withdrawn';
  state.invitationLoseBeforeCommit = false;
  await page.reload();
  const button = page.locator('.admin-invitation-recovery [data-action="recover-member-invitation"]');
  await expect(button).toHaveAttribute('data-receipt-only', '');
  await button.click();
  const status = page.locator('#admin-organizations-status');
  await expect(status).toContainText('Результат этой попытки пока не найден');
  expect(state.invitationPosts).toBe(1);
  expect(state.requests.some((request) => request.method === 'GET' &&
    request.path.endsWith('/personal-invitations/operations/' + send.body.operation_id))).toBe(true);

  // An old control that still requests a resend must pass the same current-state check.
  await button.evaluate((element) => element.removeAttribute('data-receipt-only'));
  await button.click();
  await expect(status).toContainText('Для новых приглашений подключите действующую программу');
  expect(state.invitationPosts).toBe(1);
});
