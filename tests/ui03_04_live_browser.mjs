import { chromium, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

const { port, access, participant, assessment, assignment, marker } = JSON.parse(readFileSync(0, 'utf8'));
const base = 'http://127.0.0.1:' + port;
const runtime = '/users/assessment/' + assessment + '/runtime';
const restore = '/users/session/restore';

function reading(page, target) {
  return page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.origin === base && url.pathname === target && response.request().method() === 'GET';
  });
}

async function successful(response) {
  expect(response.status()).toBe(200);
  return response.json();
}

function checkOwner(shell) {
  expect(shell.authenticated).toBe(true);
  expect(shell.user.id).toBe(participant);
  const card = shell.dashboard.current_assessments.find(item =>
    String(item.assessment_id) === String(assessment) && String(item.assignment_id) === String(assignment));
  expect(card?.action).toBe('resume_assessment');
  return card;
}

async function checkWrittenView(panel, answer) {
  expect(answer.state).toBe('active');
  expect(String(answer.assessment_id)).toBe(String(assessment));
  expect(String(answer.assignment_id)).toBe(String(assignment));
  const current = answer.current_situation;
  const { presentation, materials } = current;
  expect(presentation.version).toBe('1.2.0');
  expect(JSON.stringify(answer).includes(marker), 'Отметка W02 отсутствует в HTTP-ответе оценки').toBe(false);
  const assignments = presentation.fragments.filter(fragment => fragment.kind === 'assignment');
  expect(assignments).toHaveLength(1);
  const order = presentation.fragments.filter(fragment => fragment.kind !== 'assignment').concat(assignments);
  const fragments = panel.locator('[data-written-kind]');
  const editor = panel.getByRole('textbox', { name: 'Ваш ответ' });
  await expect(panel).toBeVisible();
  await expect(panel.locator('textarea')).toHaveCount(1);
  await expect(editor).toBeEditable();
  await expect(panel.locator('[data-command="submit"]')).toHaveCount(1);
  await expect(fragments).toHaveCount(order.length);
  const rendered = await fragments.evaluateAll(nodes => nodes.map(node => ({
    id: node.dataset.writtenId,
    kind: node.dataset.writtenKind,
    text: node.querySelector('.assessment-written-text').textContent,
  })));
  const matches = rendered.every(({ id, kind, text }, index) => {
    const fragment = order[index];
    const range = kind === 'message' ? fragment.body_range : fragment.range;
    return id === fragment.id && kind === fragment.kind
      && text === materials[fragment.material_index].text.slice(...range).replace(/\r\n?/g, '\n');
  });
  expect(matches, 'Лента повторяет исходный порядок и текст участника').toBe(true);
  expect((await panel.textContent()).includes(marker), 'Отметка W02 отсутствует на экране оценки').toBe(false);
  return { current, materials: materials.length, fragments: rendered.length };
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ locale: 'ru-RU', viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(15000);
  const writes = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === base && url.pathname.startsWith(runtime) && request.method() !== 'GET') {
      writes.push(request.method());
    }
  });
  await page.route('**/*', route => {
    const request = route.request();
    if (new URL(request.url()).origin !== base) return route.abort();
    return route.continue({ headers: { ...request.headers(), 'X-Test-Browser-Access': access } });
  });

  const [firstRestore] = await Promise.all([
    reading(page, restore),
    page.goto(base + '/?screen=dashboard'),
  ]);
  const card = checkOwner(await successful(firstRestore));
  const action = page.locator('#current-assessments [data-dashboard-action="resume_assessment"]')
    .filter({ hasText: card.button_label });
  await expect(action).toBeVisible();
  const [initialResponse] = await Promise.all([reading(page, runtime), action.click()]);
  const panel = page.locator('#assessment-run-panel');
  const initial = await checkWrittenView(panel, await successful(initialResponse));
  expect(new URL(page.url()).searchParams.get('assessment_id')).toBe(String(assessment));

  const [secondRestore, reopenedResponse] = await Promise.all([
    reading(page, restore),
    reading(page, runtime),
    page.reload(),
  ]);
  checkOwner(await successful(secondRestore));
  const reopened = await checkWrittenView(panel, await successful(reopenedResponse));
  expect(JSON.stringify(initial.current) === JSON.stringify(reopened.current),
    'При повторном чтении вернулась та же закреплённая ситуация').toBe(true);
  expect(writes).toEqual([]);

  console.log(JSON.stringify({
    case_id: reopened.current.case_id,
    presentation: reopened.current.presentation.version,
    fragments: reopened.fragments,
    materials: reopened.materials,
    editor_count: 1,
    assignment_count: 1,
    cabinet_entry: true,
    response_after_reload_matches: true,
    w02_in_runtime_or_timeline: false,
    assessment_writes: writes.length,
  }));
} finally {
  await browser.close();
}
