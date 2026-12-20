import { chromium, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

const { port, access, participant, assessment, assignment, previous, opening, draft_text, remaining } =
  JSON.parse(readFileSync(0, 'utf8'));
const base = 'http://127.0.0.1:' + port;
const runtime = '/users/assessment/' + assessment + '/runtime';
const writes = [];
const timerText = [Math.floor(remaining / 60), remaining % 60].map(value => String(value).padStart(2, '0')).join(':');

function responseFor(page, target, method = 'GET') {
  return page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.origin === base && url.pathname === target && response.request().method() === method;
  });
}

async function successful(response) {
  expect(response.status()).toBe(200);
  return response.json();
}

function checkScope(view) {
  expect(String(view.assessment_id)).toBe(String(assessment));
  expect(String(view.assignment_id)).toBe(String(assignment));
}

async function checkTimeline(locator, versioned) {
  const { presentation, materials } = versioned;
  expect(presentation.version).toBe('1.2.0');
  const assignments = presentation.fragments.filter(fragment => fragment.kind === 'assignment');
  expect(assignments).toHaveLength(1);
  const ordered = presentation.fragments.filter(fragment => fragment.kind !== 'assignment').concat(assignments);
  const rendered = locator.locator('[data-written-kind]');
  await expect(rendered).toHaveCount(ordered.length);
  const matches = await rendered.evaluateAll((nodes, expected) => nodes.every((element, index) => {
    const fragment = expected[index];
    return element.dataset.writtenId === fragment.id && element.dataset.writtenKind === fragment.kind
      && element.querySelector('.assessment-written-text').textContent === fragment.body;
  }), ordered.map(fragment => ({
    id: fragment.id, kind: fragment.kind,
    body: materials[fragment.material_index].text
      .slice(...(fragment.kind === 'message' ? fragment.body_range : fragment.range)).replace(/\r\n?/g, '\n'),
  })));
  expect(matches, 'Лента должна содержать точные материалы своей ситуации').toBe(true);
}

async function checkBetween(panel, view) {
  checkScope(view);
  expect(view.state).toBe('between');
  expect(view.remaining_seconds).toBe(remaining);
  expect(view.previous_situation).toEqual(previous);
  expect(view.current_situation.situation_id).toBe(opening.situation_id);
  expect(view.current_situation.state).toBe('ready');
  expect(view.current_situation.materials).toEqual([]);
  expect(view.current_situation.presentation).toBeUndefined();
  await expect(panel).toHaveAttribute('data-written-paused', '');
  const history = panel.locator('[data-written-closed-context]');
  await expect(history).toHaveAttribute('data-situation-id', previous.situation_id);
  await checkTimeline(history, previous);
  const task = history.locator('[data-written-kind="assignment"]');
  await task.scrollIntoViewIfNeeded();
  await expect(task).toBeInViewport();
  const outgoing = history.locator('[data-written-outgoing]');
  await outgoing.scrollIntoViewIfNeeded();
  await expect(outgoing).toBeInViewport();
  expect(await outgoing.locator('p').textContent()).toBe(previous.accepted_reply);
  await expect(panel.locator('textarea')).toHaveCount(0);
  await expect(panel.locator('[data-command="submit"]')).toHaveCount(0);
  await expect(panel.locator('[data-command="next"]')).toBeEnabled();
  const timer = panel.getByRole('timer', { name: 'Оставшееся время, пауза' });
  await expect(timer).toHaveText(timerText);
  expect(writes).toEqual([]);
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ locale: 'ru-RU', viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(15000);
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin === base && url.pathname.startsWith(runtime) && request.method() !== 'GET') writes.push(request.method());
  });
  await page.route('**/*', route => {
    const request = route.request();
    if (new URL(request.url()).origin !== base) return route.abort();
    return route.continue({ headers: { ...request.headers(), 'X-Test-Browser-Access': access } });
  });

  const [restored] = await Promise.all([
    responseFor(page, '/users/session/restore'),
    page.goto(base + '/?screen=dashboard'),
  ]);
  const shell = await successful(restored);
  expect(shell.authenticated).toBe(true);
  expect(String(shell.user.id)).toBe(String(participant));
  expect(shell.dashboard.current_assessments).toHaveLength(1);
  const [entry] = shell.dashboard.current_assessments;
  expect(String(entry.assessment_id)).toBe(String(assessment));
  expect(String(entry.assignment_id)).toBe(String(assignment));
  expect(entry.action).toBe('resume_assessment');
  const card = page.locator('#current-assessments article[data-assessment-id="' + assessment + '"]');
  const [firstRead] = await Promise.all([
    responseFor(page, runtime),
    card.locator('[data-dashboard-action="resume_assessment"]').click(),
  ]);
  const panel = page.locator('#assessment-run-panel');
  await checkBetween(panel, await successful(firstRead));
  const [reload] = await Promise.all([responseFor(page, runtime), page.reload()]);
  await checkBetween(panel, await successful(reload));
  expect(new URL(page.url()).searchParams.get('assessment_id')).toBe(String(assessment));

  const [opened] = await Promise.all([
    responseFor(page, runtime + '/commands', 'POST'),
    panel.locator('[data-command="next"]').click(),
  ]);
  const active = await successful(opened);
  checkScope(active);
  expect(active.state).toBe('active');
  expect(active.remaining_seconds).toBe(remaining);
  expect(active.previous_situation).toBeUndefined();
  expect(active.current_situation.situation_id).toBe(opening.situation_id);
  await expect(panel.locator('[data-written-closed-context]')).toHaveCount(0);
  await checkTimeline(panel, active.current_situation);
  await expect(panel.locator('textarea')).toHaveCount(1);
  const editor = panel.getByRole('textbox', { name: 'Ваш ответ' });
  await expect(editor).toBeEditable();
  const draftVersion = active.current_situation.draft.version;
  expect(Number.isInteger(draftVersion)).toBe(true);
  const [saved] = await Promise.all([
    responseFor(page, runtime + '/' + opening.situation_id + '/draft', 'PUT'),
    editor.fill(draft_text),
  ]);
  expect(saved.request().postDataJSON()).toMatchObject({
    expected_revision: active.current_situation.revision, expected_version: draftVersion,
  });
  expect(await successful(saved)).toMatchObject({ version: draftVersion + 1, text: draft_text });
  expect(writes).toEqual(['POST', 'PUT']);
  console.log(JSON.stringify({
    chromium: true, same_assessment: true, same_assignment: true, browser_pause_reloaded: true,
    browser_previous_materials_and_reply: true, browser_no_editor_before_open: true,
    browser_explicit_open: true, browser_autosaved: true, editor_count: 1,
  }));
} finally {
  await browser.close();
}
