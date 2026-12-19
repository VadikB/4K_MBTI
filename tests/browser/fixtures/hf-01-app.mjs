import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';

const contentTypes = {
  '.html': 'text/html', '.css': 'text/css', '.js': 'application/javascript',
  '.woff': 'font/woff', '.svg': 'image/svg+xml', '.png': 'image/png', '.pdf': 'application/pdf',
};

export async function serveHeaderFixture() {
  const server = http.createServer(async (request, response) => {
    const pathname = new URL(request.url, 'http://127.0.0.1').pathname;
    const file = pathname === '/' ? 'web/index.html' : pathname.slice(1);
    try {
      if (!file.startsWith('web/')) throw new Error('No matching static file');
      const body = await fs.readFile(file);
      response.setHeader('content-type', contentTypes[path.extname(file)] || 'application/octet-stream');
      response.end(body);
    } catch {
      response.writeHead(404).end();
    }
  });
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
  return { url: `http://127.0.0.1:${server.address().port}`, close: () => new Promise((resolve) => server.close(resolve)) };
}

export const assessmentId = 'synthetic-assessment';
export const organizationName = 'Синтетический центр «Вектор»';
export const savedAnswer = 'Сначала согласую условия с командой.';

export async function accountFixture(page, options = {}) {
  const { role = 'participant', assigned = true, resume = false, bootGate } = options;
  const admin = role === 'admin' || role === 'superadmin';
  const superadmin = role === 'superadmin';
  const user = { id: 8, email: 'account@example.test', full_name: admin ? 'Роман Тестов' : 'Марина Тестова', ...options.user };
  const company = { organization_id: 3, organization_name: organizationName, ...options.organization };
  const organization = {
    id: 3, name: company.organization_name, code: 'synthetic', is_active: true, domains: [],
    members_count: 36, reports_count: 0,
    members: Array.from({ length: 36 }, (_, i) => ({ user_id: 200 + i, email: `member${i}@example.test`,
      full_name: `Участник ${i + 1}`, registration_status: 'registered' })),
    admins: admin ? [{ user_id: user.id, email: user.email, full_name: user.full_name, self_participation_allowed: true }] : [],
  };
  const assignment = { assessment_id: assessmentId, assignment_id: 91, status: 'active', route: [{ id: 'existing-case' }],
    timing: { time_budget_seconds: 3600, calendar_window_seconds: 86400 } };
  const dashboard = { current_assessments: assigned ? [{ assessment_id: assessmentId, assignment_id: 91,
    title: 'Оценка взаимодействия в команде', organization_name: company.organization_name, status: 'active',
    status_label: 'Оценка идёт', description: 'Продолжите прохождение с текущей ситуации.',
    action: 'continue', button_label: 'Продолжить оценку', runtime_kind: 'assessment' }] : [], completed_assessments: [] };
  const acquaintance = {
    readiness: { status: assigned ? 'ready' : 'waiting_for_assignment', organization_id: company.organization_id,
      organization_name: company.organization_name, assignment_ref: 'synthetic', questionnaire_revision_id: 4,
      briefing: { organizer: company.organization_name, questions: ['Как вы согласуете решение?'], consent_version: 1 } },
    assignment_id: assigned ? assignment.assignment_id : null, assigned_assessment: assigned ? assignment : null,
    mandatory_complete: assigned && !options.incomplete, late_readiness: { status: 'ready_to_prepare' },
    state: { answers_json: { answer_1: savedAnswer }, consent_accepted_at: '2026-12-19', consent_version: 1 },
    onboarding: { status: options.incomplete ? 'in_progress' : 'completed', current_step: options.incomplete ? 2 : 6 },
  };
  const account = { user, dashboard,
    ...(role === 'unknown' ? {} : { is_admin: admin }),
    ...(admin ? { admin_dashboard: { is_superadmin: superadmin, metrics: [] } } : {}) };
  const state = { signedIn: role !== 'guest', calls: [], unexpected: [], remainingSeconds: 240, draft: null, declineDraft: false };
  const written = Boolean(options.writtenMaterials);
  const history = options.history ?? [
    { id: 1, kind: 'turn', author: 'participant', recipients: [], text: 'Сохранённый ход оценки' },
  ];
  await page.route('**/users/**', async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const method = request.method();
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    state.calls.push({ method, pathname });
    if (pathname === '/users/version') return json({ version: '2.2.31' });
    if (pathname === '/users/auth/email/request-link') return json({ email: user.email, auth_mode: 'password' });
    if (pathname === '/users/auth/email/password-login') {
      if (!options.allowPasswordLogin) return json({ detail: 'Неверный пароль' }, 401);
      state.signedIn = true;
      return json({ exists: true, organization: company, ...account });
    }
    if (pathname === '/users/session/logout' && method === 'POST') { state.signedIn = false; return json({}); }
    if (pathname === '/users/session/restore') {
      if (bootGate) await bootGate;
      if (options.restoreFailure) return json({ detail: 'Сессия временно недоступна' }, 503);
      return json(state.signedIn ? { authenticated: true, organization: company, ...account } : { authenticated: false });
    }
    if (!state.signedIn) return json({}, 401);
    if (pathname === '/users/8/session-bootstrap') return json(account);
    if (pathname === '/users/8/journey-state') return json({
      next_action: !assigned ? 'wait_for_acquaintance_data' : resume ? 'resume_assessment' : options.incomplete ? 'show_onboarding' : 'show_dashboard',
      can_open_dashboard: assigned, acquaintance, onboarding: acquaintance.onboarding, assessment: { status: 'active' },
    });
    if (pathname === '/users/8/acquaintance' && method === 'GET') return json(acquaintance);
    if (pathname === '/users/8/acquaintance/issues') return json({ items: [] });
    if (pathname === '/users/8/profile-summary') return json({ user, total_assessments: Number(assigned), completed_assessments: 0 });
    if (pathname === '/users/admin/organizations') return admin ? json({ is_superadmin: superadmin, items: [organization] }) : json({}, 403);
    if (pathname === '/users/admin/organizations/3/questionnaire') return json({ items: [] });
    if (pathname.startsWith('/users/admin/') && superadmin) return json({ items: [], checks: [] });
    const runtime = `/users/assessment/${assessmentId}/runtime`;
    if (pathname === runtime && method === 'GET') return json({ assessment_id: assessmentId, assignment_id: 91,
      state: 'active', position: 0, planned_total: 1, remaining_seconds: state.remainingSeconds,
      calendar_deadline: '2027-01-19T13:00:00Z', allowed_actions: written ? ['submit'] : ['turn', 'submit'],
      ...(written ? { execution_contract: 'one_reply_v1' } : {}),
      current_situation: { situation_id: 'as-1', state: 'active', revision: 1, position: 0,
        scene: 'Синтетическая ситуация', assignment: 'Распределите работу.', actors: [],
        materials: options.writtenMaterials ?? {}, reply_to: 'Руководитель проекта', history, draft: state.draft },
    });
    if (pathname === `${runtime}/as-1/draft` && method === 'PUT') {
      if (state.declineDraft) return json({ detail: 'Повторите сохранение' }, 503);
      const command = request.postDataJSON();
      state.draft = { ...command, version: command.expected_version + 1 };
      return json(state.draft);
    }
    state.unexpected.push({ method, pathname });
    return json({ detail: 'Unexpected request' }, 500);
  });
  return { ...account, state, acquaintance };
}
