/** U02 browser + actual FastAPI + an owned PostgreSQL database. The provider is controlled. */
import { chromium, expect, request } from '@playwright/test';
import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { once } from 'node:events';
import { writeFile } from 'node:fs/promises';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';

const python = process.env.BROWSER_PYTHON || 'python3';
const recentText = 'Новая неподанная правка участника.';
const submittedText = 'Синтетический ответ из окна оценки.';
const outsideText = 'Реплика из соседней вкладки.';
const cases = new Map();
const adminCases = new Set();

async function fixture(ownerRole, program) {
  const child = spawn(python, ['-B', 'tests/browser/fixtures/assessment_u02_live_server.py', ownerRole, ...(program ? [program] : [])], {
    stdio: ['ignore', 'pipe', 'pipe'], env: {
      ...process.env, PYTHON_DOTENV_DISABLED: '1', PYTHONUTF8: '1',
      PYTHONPATH: [process.cwd(), process.env.PYTHONPATH].filter(Boolean).join(path.delimiter),
    },
  });
  let errors = '';
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', chunk => { errors = (errors + chunk).slice(-6000); });
  const exited = once(child, 'exit');
  let base;
  let stopping;
  const stop = () => stopping ??= (async () => {
    if (child.exitCode === null) {
      if (base) {
        try {
          const response = await fetch(base + '/__u02/control/stop', {
            method: 'POST', signal: AbortSignal.timeout(6000),
          });
          await response.arrayBuffer();
        } catch { /* The process may already be closing. */ }
      } else child.kill();
    }
    const result = await Promise.race([exited, delay(35000, null, { ref: false })]);
    if (!result) {
      child.kill();
      throw new Error(`Loopback fixture did not stop gracefully\n${errors}`);
    }
    expect(result[0], errors).toBe(0);
  })();
  try {
    const output = createInterface({ input: child.stdout });
    const address = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Loopback fixture startup timed out')), 110000);
      child.once('error', reject);
      child.once('exit', code => reject(new Error(`Loopback fixture exited (${code})\n${errors}`)));
      output.on('line', line => {
        if (!line.startsWith('U02_READY ')) return;
        clearTimeout(timer);
        resolve(JSON.parse(line.slice('U02_READY '.length)));
      });
      exited.then(() => clearTimeout(timer), () => clearTimeout(timer));
    });
    base = `http://127.0.0.1:${address.port}`;
    expect(address.program).toMatchObject(program === 'student'
      ? { code: 'student_pilot', version: '1.0' }
      : { code: 'specialist_pilot', version: '0.0.902' });
    await expect.poll(async () => {
      try { return (await fetch(base + '/__u02/ready')).status; }
      catch { return 0; }
    }, { timeout: 8000 }).toBe(200);
    return { base, stop, pinnedProgram: address.program };
  } catch (error) {
    await stop().catch(() => {});
    throw error;
  }
}

async function json(response, status = 200) {
  expect(response.status(), await response.text()).toBe(status);
  return response.json();
}

async function assessment(browser, base) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  context.setDefaultTimeout(15000);
  const root = await json(await context.request.get(base + '/__u02/session'));
  const url = `${base}/users/assessment/${root.assessment_id}/runtime`;
  const page = await context.newPage();
  const panel = page.locator('#assessment-run-panel');
  const open = async tab => {
    await tab.goto(base);
    const screenSource = tab.waitForResponse(response => response.url() === base + '/web/js/screens/assessment-run.js');
    await tab.evaluate(async ({ owner_id: ownerId, assessment_id: assessmentId }) => {
      const { state } = await import('/web/js/state.js');
      const { openAssessmentRun } = await import('/web/js/screens/assessment-run.js');
      state.pendingUser = { id: ownerId };
      state.identityEpoch = 1;
      await openAssessmentRun(assessmentId);
    }, root);
    return createHash('sha256').update(await (await screenSource).body()).digest('hex');
  };
  const frontendSha256 = await open(page);
  const read = async () => json(await context.request.get(url));
  const evidence = async () => json(await context.request.get(base + '/__u02/evidence'));
  const control = async name => json(await context.request.post(base + `/__u02/control/${name}`));
  const editor = panel.locator('textarea');
  const command = kind => panel.locator(`[data-command="${kind}"]`);
  return { context, page, panel, url, read, evidence, control, editor, command, frontendSha256, open };
}

function scope(view, kind, requestId) {
  return { kind, request_id: requestId, expected_position: view.position,
    situation_id: view.current_situation.situation_id, expected_revision: view.current_situation.revision };
}

function assertOneTurn(evidence, text, key) {
  expect(evidence.turns).toHaveLength(1);
  expect(evidence.turns[0]).toMatchObject({ text, payload: { request_id: key } });
}

async function selectOnlyRecipient(panel, kind, id) {
  const audience = panel.locator(`[data-audience="${kind}"]`);
  for (const recipient of await audience.locator(`input:not([value="${id}"])`).all()) await recipient.uncheck();
  await audience.locator(`input[value="${id}"]`).check();
}

const writtenRecipient = ui => selectOnlyRecipient(ui.panel, 'submit', 'participant');

async function submitAndPrepareNext(ui) {
  const submitted = ui.page.waitForResponse(response => response.url() === ui.url + '/commands');
  await ui.command('submit').click();
  expect((await submitted).status()).toBe(200);
  await ui.control('drain');
  await expect(ui.command('next')).toBeEnabled();
}

cases.set('draft-conflict-two-tabs', async (ui) => {
  const tab = await ui.context.newPage();
  await ui.open(tab);
  const other = tab.locator('#assessment-run-panel');
  const editor = other.locator('textarea');
  const choices = other.getByRole('button', { name: 'Использовать сохранённый вариант' });
  const initialDraft = (await ui.read()).current_situation.draft;
  const versions = [];
  tab.on('request', request => {
    if (request.method() === 'PUT' && request.url().endsWith('/draft')) {
      versions.push(request.postDataJSON().expected_version);
    }
  });
  const releaseRead = Promise.withResolvers();
  let reading = false;
  await tab.route(ui.url, async route => {
    reading = true;
    await releaseRead.promise;
    await route.continue();
  }, { times: 1 });
  try {
    await ui.editor.fill(outsideText);
    await expect.poll(async () => (await ui.evidence()).first.draft_json.text).toBe(outsideText);
    const conflict = tab.waitForResponse(response => response.request().method() === 'PUT' && response.status() === 409);
    await editor.fill(recentText);
    expect(await (await conflict).json()).toEqual({ detail: 'DRAFT_VERSION_CONFLICT' });
    await expect.poll(() => reading).toBe(true);
    await expect(other.locator('[data-command="submit"]')).toBeDisabled();
    await expect(other.locator('[data-command="turn"]')).toBeDisabled();
    releaseRead.resolve();
    await expect(other.getByText('Ваш вариант', { exact: true })).toBeVisible();
    await expect(other.getByText('Сохранённый вариант', { exact: true })).toBeVisible();
    await expect(other.getByText(outsideText, { exact: true })).toBeVisible();
    await expect(editor).toHaveValue(recentText);

    await ui.editor.fill(submittedText);
    await expect.poll(async () => (await ui.evidence()).first.draft_json.text).toBe(submittedText);
    await other.getByRole('button', { name: 'Оставить мой вариант' }).click();
    await expect(other.getByText(submittedText, { exact: true })).toBeVisible();
    await expect(editor).toHaveValue(recentText);
    const before = await ui.evidence();
    expect(before.first.draft_json.text).toBe(submittedText);
    await choices.click();
    await expect(editor).toHaveValue(submittedText);
    await expect(other.locator('[data-command="submit"]')).toBeEnabled();
    expect(await ui.evidence()).toEqual(before);
    expect(versions).toEqual([initialDraft.version ?? 0, (initialDraft.version ?? 0) + 1]);
    return { conflicting_tabs: 2, stale_resolution_preserved: true, saved_turns: 0 };
  } finally {
    releaseRead.resolve();
  }
});

for (const ownerRole of ['member', 'admin']) {
  for (const [choice, button, kind] of [
    ['keep', 'Оставить мой вариант', 'turn'],
    ['use-saved', 'Использовать сохранённый вариант', 'submit'],
  ]) {
    const name = `resolved-answer-${ownerRole}-${choice}`;
    if (ownerRole === 'admin') adminCases.add(name);
    cases.set(name, async ui => {
      const initial = await ui.read();
      const situation = initial.current_situation;
      const draftUrl = ui.url + `/${situation.situation_id}/draft`;
      const foreign = await request.newContext({ baseURL: new URL(ui.url).origin });
      const tab = await ui.context.newPage();
      const releaseRead = Promise.withResolvers();
      try {
        await ui.open(tab);
        const other = tab.locator('#assessment-run-panel');
        const editor = other.locator('textarea');
        const send = other.locator(`[data-command="${kind}"]`);
        const commands = [];
        tab.on('request', candidate => {
          if (candidate.url() === ui.url + '/commands') commands.push(candidate.postDataJSON());
        });
        await tab.route(ui.url, async route => {
          await releaseRead.promise;
          await route.continue();
        });
        await selectOnlyRecipient(ui.panel, 'turn', 'participant');
        await writtenRecipient(ui);
        await ui.editor.fill(outsideText);
        await expect.poll(async () => (await ui.evidence()).first.draft_json).toMatchObject({
          text: outsideText, recipient_choices: { turn: ['participant'], submit: ['participant'] },
        });
        const conflict = tab.waitForResponse(response => response.url() === draftUrl && response.status() === 409);
        await editor.fill(recentText);
        expect(await (await conflict).json()).toEqual({ detail: 'DRAFT_VERSION_CONFLICT' });
        await expect(send).toBeDisabled();
        releaseRead.resolve();
        await expect(other.getByText('Ваш вариант', { exact: true })).toBeVisible();
        await expect(other.getByText('Сохранённый вариант', { exact: true })).toBeVisible();
        await selectOnlyRecipient(other, kind, 'customer');
        const selected = choice === 'keep'
          ? { text: recentText, recipients: ['customer'] }
          : { text: outsideText, recipients: ['participant'] };
        await other.getByRole('button', { name: button }).click();
        await expect(editor).toHaveValue(selected.text);
        await expect(send).toBeEnabled();
        expect(commands).toHaveLength(0);

        const before = await ui.evidence();
        expect(before.owner).toEqual({ role: ownerRole, is_participant: true, owns_assessment: true });
        expect(before.turns).toHaveLength(0);
        const saved = before.first.draft_json;
        expect(saved.text).toBe(selected.text);
        expect(saved.recipient_choices[kind]).toEqual(selected.recipients);
        await json(await foreign.get('/__u02/session?actor=other-admin'));
        const deniedRead = await json(await foreign.get(ui.url), 404);
        const deniedWrite = await json(await foreign.put(draftUrl, { data: {
          text: submittedText, recipients: selected.recipients, edit_id: randomUUID(),
          expected_revision: situation.revision, expected_version: saved.version,
        } }), 404);
        expect(Object.keys(deniedRead)).toEqual(['detail']);
        expect(Object.keys(deniedWrite)).toEqual(['detail']);
        expect(await ui.evidence()).toEqual(before);

        const posted = tab.waitForResponse(response => response.url() === ui.url + '/commands');
        await send.click();
        const result = await json(await posted);
        const original = commands[0];
        expect(commands).toHaveLength(1);
        expect(original).toMatchObject({ ...selected, kind, situation_id: situation.situation_id,
          draft_edit_id: saved.edit_id, draft_version: saved.version });
        const receiptUrl = ui.url + '/receipt';
        const params = { request_id: original.request_id };
        expect(await json(await ui.context.request.get(receiptUrl, { params }))).toEqual({
          ...params, accepted: true, kind,
        });
        expect(await json(await foreign.get(receiptUrl, { params }), 404)).toEqual({ detail: 'ASSESSMENT_NOT_AVAILABLE' });
        const committed = await ui.evidence();
        expect(await json(await ui.context.request.post(ui.url + '/commands', { data: original }))).toEqual(result);
        expect(await ui.evidence()).toEqual(committed);
        expect(committed.actions.filter(action => action.kind === kind)).toEqual([
          { kind, request_id: original.request_id, state: kind === 'turn' ? 'pending' : 'completed' },
        ]);
        assertOneTurn(committed, selected.text, original.request_id);
        expect(committed.turns[0]).toMatchObject({
          recipients: selected.recipients, payload: { submission: kind === 'submit' },
        });
        if (kind === 'turn') {
          await ui.control('drain');
          const reopened = await ui.read();
          expect(reopened.current_situation.history).toEqual(expect.arrayContaining([
            expect.objectContaining({ author: 'customer', text: 'Управляемая реплика для проверки диалога.' }),
          ]));
          assertOneTurn(await ui.evidence(), selected.text, original.request_id);
        } else {
          expect(committed.first).toMatchObject({ state: 'closed', close_reason: 'explicit_submission' });
        }
        return { choice, owner_role: ownerRole, answer_kind: kind, denied_same_org: 404,
          saved_turns: 1, same_request_replay: true };
      } finally {
        releaseRead.resolve();
        await foreign.dispose();
      }
    });
  }
}

cases.set('receipt-after-draft-choice', async ui => {
  const initial = await ui.read();
  const situation = initial.current_situation;
  const draftUrl = ui.url + `/${situation.situation_id}/draft`;
  const releaseDraft = Promise.withResolvers();
  const releaseRead = Promise.withResolvers();
  const commands = [];
  let localDraft;
  await ui.page.route(draftUrl, async route => {
    localDraft = route.request().postDataJSON();
    await releaseDraft.promise;
    await route.continue();
  }, { times: 1 });
  await ui.page.route(ui.url, async route => {
    await releaseRead.promise;
    await route.continue();
  });
  await ui.page.route(ui.url + '/commands', async route => {
    commands.push(route.request().postDataJSON());
    if (commands.length !== 1) return route.continue();
    expect((await route.fetch({ maxRedirects: 0 })).status()).toBe(200);
    await route.abort('connectionreset');
  });
  await ui.page.route(url => url.pathname.endsWith('/runtime/receipt'),
    route => route.abort('connectionreset'), { times: 1 });
  try {
    await ui.editor.fill(recentText);
    await expect.poll(() => localDraft?.text).toBe(recentText);
    const saved = await json(await ui.context.request.put(draftUrl, { data: {
      expected_revision: situation.revision, expected_version: situation.draft.version ?? 0,
      text: outsideText, edit_id: randomUUID(), recipients: ['participant'],
      recipient_choices: { turn: ['participant'], submit: ['participant'] },
    } }));
    await ui.command('turn').click();
    await expect(ui.panel.locator('[data-pending-command]')).toBeVisible();
    await expect(ui.panel.locator('[data-receipt]')).toBeEnabled();
    expect(commands).toHaveLength(1);
    const original = commands[0];
    expect(original).toMatchObject({ text: recentText, recipients: ['customer'], draft_edit_id: localDraft.edit_id });
    const latePut = ui.page.waitForResponse(response => response.url() === draftUrl && response.status() === 409);
    releaseDraft.resolve();
    expect(await (await latePut).json()).toEqual({ detail: 'ASSESSMENT_REVISION_CONFLICT' });
    releaseRead.resolve();
    await expect(ui.panel.getByText('Сохранённый вариант', { exact: true })).toBeVisible();
    await ui.control('drain');
    await ui.panel.getByRole('button', { name: 'Использовать сохранённый вариант' }).click();
    await expect(ui.editor).toHaveValue(outsideText);
    await expect(ui.command('turn')).toBeDisabled();
    await expect(ui.panel.locator('[data-pending-text]')).toHaveText(recentText);
    const receipt = ui.page.waitForResponse(response => response.url().includes('/runtime/receipt?'));
    await ui.panel.locator('[data-receipt]').click();
    expect(await (await receipt).json()).toEqual({
      request_id: original.request_id, accepted: true, kind: 'turn',
    });
    await expect(ui.panel.locator('[data-pending-command]')).toBeHidden();
    await expect(ui.panel.locator('[data-assessment-role="own"]').getByText(recentText, { exact: true })).toBeVisible();
    await expect(ui.editor).toHaveValue(saved.text);
    await expect(ui.panel.locator('[data-audience="turn"] input[value="participant"]')).toBeChecked();
    expect(commands).toHaveLength(1);
    assertOneTurn(await ui.evidence(), recentText, original.request_id);
    return { lost_after_commit: true, receipt_only: true, kept_different_selected_draft: true, saved_turns: 1 };
  } finally {
    releaseDraft.resolve();
    releaseRead.resolve();
  }
});

for (const point of ['before', 'after']) {
  cases.set(`lost-draft-${point}`, async (ui) => {
    const initial = await ui.read();
    const situation = initial.current_situation;
    const draftUrl = ui.url + `/${situation.situation_id}/draft`;
    const failure = ui.page.waitForEvent('requestfailed', request => request.url() === draftUrl);
    let responseStatus;
    let sent;
    await ui.page.route(draftUrl, async route => {
      sent = route.request().postDataJSON();
      if (point === 'after') responseStatus = (await route.fetch({ maxRedirects: 0 })).status();
      await route.abort('connectionreset');
    }, { times: 1 });
    await ui.editor.fill(recentText);
    await failure;
    expect(responseStatus).toBe(point === 'after' ? 200 : undefined);
    const refreshed = ui.page.waitForResponse(response => response.url() === ui.url && response.status() === 200);
    await ui.panel.locator('[data-refresh]').click();
    const readback = await (await refreshed).json();
    if (point === 'after') {
      expect(readback.current_situation.draft).toMatchObject({ edit_id: sent.edit_id, text: recentText,
        recipient_choices: sent.recipient_choices });
      await expect(ui.panel.locator('[role="status"]')).not.toContainText('Черновик пока не сохранён.');
    } else {
      expect(readback.current_situation.draft).not.toHaveProperty('edit_id');
    }
    await expect(ui.editor).toHaveValue(recentText);
    const posted = ui.page.waitForResponse(response => response.url() === ui.url + '/commands');
    await ui.command('turn').click();
    const accepted = await posted;
    expect(accepted.status()).toBe(200);
    const original = accepted.request().postDataJSON();
    expect(original).toMatchObject({ text: recentText, draft_edit_id: sent.edit_id });
    expect(await json(await ui.context.request.get(ui.url + '/receipt', { params: { request_id: original.request_id } })))
      .toEqual({ request_id: original.request_id, accepted: true, kind: 'turn' });
    assertOneTurn(await ui.evidence(), recentText, original.request_id);
    return { lost_put: point, saved_turns: 1 };
  });
}

cases.set('old-draft-through-next', async (ui) => {
  const first = await ui.read();
  await submitAndPrepareNext(ui);
  await ui.command('next').click();
  await expect(ui.panel.getByRole('heading', { name: 'Ситуация 2' })).toBeVisible();
  await writtenRecipient(ui);
  const second = await ui.read();
  const oldDraft = ui.url + `/${second.current_situation.situation_id}/draft`;
  const releaseRead = Promise.withResolvers();
  const releaseDraft = Promise.withResolvers();
  let staleRead;
  let draftHeld = false;
  const replies = [];
  await ui.page.route(ui.url + '/commands', async route => {
    const response = await route.fetch({ maxRedirects: 0 });
    replies.push({ request: route.request().postDataJSON(), status: response.status() });
    await route.fulfill({ response });
  });
  await ui.page.route(ui.url, async route => {
    const response = await route.fetch({ maxRedirects: 0 });
    staleRead = await response.json();
    await releaseRead.promise;
    await route.fulfill({ response, headers: { ...response.headers(), 'x-u02-held': '1' } });
  }, { times: 1 });
  await ui.page.route(oldDraft, async route => {
    if (!route.request().postDataJSON().text) return route.continue();
    draftHeld = true;
    await releaseDraft.promise;
    await route.continue();
  });

  try {
    await ui.panel.locator('[data-refresh]').click();
    await expect.poll(() => staleRead).toMatchObject({ position: 1, state: 'active' });
    await ui.editor.fill(submittedText);
    await expect.poll(() => draftHeld).toBe(true);
    await submitAndPrepareNext(ui);
    await ui.command('next').click();
    await expect(ui.panel.getByRole('heading', { name: 'Ситуация 3' })).toBeVisible();
    await expect(ui.editor).toHaveValue('');

    await ui.editor.fill(recentText);
    const stalePut = ui.page.waitForResponse(response => response.url() === oldDraft && response.status() === 409);
    releaseDraft.resolve();
    expect(await (await stalePut).json()).toEqual({ detail: 'ASSESSMENT_CASE_NOT_CURRENT' });
    await ui.panel.locator('[data-refresh]').click();
    await expect.poll(async () => (await ui.read()).current_situation.draft.text).toBe(recentText);

    await writtenRecipient(ui);
    await submitAndPrepareNext(ui);
    await ui.command('next').click();
    await expect(ui.panel.getByRole('heading', { name: 'Ситуация 4' })).toBeVisible();
    const staleResponse = ui.page.waitForResponse(response => response.headers()['x-u02-held'] === '1');
    releaseRead.resolve();
    const delayedRead = await (await staleResponse).json();
    expect(delayedRead.position).toBe(1);
    await ui.page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await expect(ui.panel.getByRole('heading', { name: 'Ситуация 4' })).toBeVisible();
    await expect(ui.editor).toHaveValue('');

    expect(replies.map(({ request, status }) => [request.kind, request.expected_position, status]))
      .toEqual([['submit', 1, 200], ['next', 2, 200], ['submit', 2, 200], ['next', 3, 200]]);
    for (const { request } of replies.filter(({ request }) => request.kind === 'submit')) {
      expect(await json(await ui.context.request.get(ui.url + '/receipt', { params: { request_id: request.request_id } })))
        .toEqual({ request_id: request.request_id, accepted: true, kind: 'submit' });
      expect(await json(await ui.context.request.post(ui.url + '/commands', {
        data: { ...request, request_id: randomUUID() },
      }), 409)).toEqual({ detail: 'ASSESSMENT_POSITION_CONFLICT' });
    }
    const after = await ui.read();
    expect(after.calendar_deadline).toBe(first.calendar_deadline);
    expect(after.remaining_seconds).toBeLessThanOrEqual(first.remaining_seconds);
    const evidence = await ui.evidence();
    expect(evidence.actions.filter(action => action.kind === 'submit')).toHaveLength(3);
    return { transitions: ['2→3', '3→4'], stale_put_status: 409, duplicate_submissions: 0 };
  } finally {
    releaseRead.resolve();
    releaseDraft.resolve();
  }
});

for (const kind of ['turn', 'submit']) {
  cases.set(`stale-${kind}`, async (ui) => {
    const initial = await ui.read();
    let stale = true;
    const commands = [];
    const responses = [];
    await ui.page.route(ui.url, route => stale && route.request().method() === 'GET'
      ? route.fulfill({ json: initial }) : route.continue());
    await ui.page.route(ui.url + '/commands', async route => {
      commands.push(route.request().postDataJSON());
      const response = await route.fetch({ maxRedirects: 0 });
      responses.push({ status: response.status(), data: await response.json() });
      stale = false;
      await route.fulfill({ response });
    });
    await ui.editor.fill(recentText);
    await expect.poll(async () => (await ui.evidence()).first.draft_json.text).toBe(recentText);
    const originalKey = randomUUID();
    await json(await ui.context.request.post(ui.url + '/commands', { data: {
      ...scope(initial, 'turn', originalKey), turn_id: randomUUID(), text: outsideText,
      recipients: initial.current_situation.default_recipients,
    } }));
    const failure = await ui.control('fail-turn');
    const failed = await ui.read();
    expect(failed.retry_target).toMatchObject(failure);
    await ui.command(kind).click();
    await expect(ui.command('retry')).toBeEnabled();
    expect(responses[0]).toEqual({ status: 409, data: { detail: 'ASSESSMENT_ACTION_PENDING' } });
    expect(commands[0].text).toBe(recentText);
    await expect(ui.editor).toHaveValue(recentText);
    await ui.command('retry').click();
    await expect.poll(() => responses.length).toBe(2);
    expect(responses[1].status).toBe(200);
    expect(commands[1]).toMatchObject({ kind: 'retry', expected_position: failed.position, ...failed.retry_target });
    expect(commands[1]).not.toHaveProperty('text');
    expect(commands[1]).not.toHaveProperty('recipients');
    expect(commands[1]).not.toHaveProperty('turn_id');
    await expect(ui.command('turn')).toBeDisabled();
    await ui.control('drain');
    await expect(ui.command('turn')).toBeEnabled({ timeout: 9000 });
    await expect(ui.editor).toHaveValue(recentText);
    const recovered = await ui.read();
    expect(recovered.pending_action).toBeNull();
    expect(recovered.calendar_deadline).toBe(failed.calendar_deadline);
    expect(recovered.remaining_seconds).toBe(failed.remaining_seconds);
    const after = await ui.evidence();
    assertOneTurn(after, outsideText, originalKey);
    expect(after.receipts).toHaveLength(1);
    expect(after.receipts[0]).toMatchObject(failure);
    if (kind === 'turn') {
      await ui.control('expire');
      await expect(ui.panel.getByRole('heading', { name: 'Ответы сохранены' })).toBeVisible({ timeout: 9000 });
      expect((await ui.read()).close_reason).toBe('time_budget');
    } else {
      await ui.control('revoke');
      await expect(ui.panel.getByRole('status')).toContainText('Оценка недоступна.', { timeout: 9000 });
      expect((await ui.context.request.get(ui.url)).status()).toBe(404);
    }
    await expect(ui.editor).toHaveCount(0);
    expect(commands.map(value => value.kind)).toEqual([kind, 'retry']);
    assertOneTurn(await ui.evidence(), outsideText, originalKey);
    return { rejected_status: 409, retry_posts: 1, saved_turns: 1, unchanged_time: true,
      final_state: kind === 'turn' ? 'time_budget' : 'revoked' };
  });

  for (const point of ['before', 'after']) {
    cases.set(`lost-${kind}-${point}`, async (ui) => {
      const commands = [];
      const lookups = [];
      let committed;
      await ui.page.route(ui.url + '/commands', async route => {
        commands.push(route.request().postData());
        if (commands.length !== 1) return route.continue();
        if (point === 'after') committed = (await route.fetch({ maxRedirects: 0 })).status();
        await route.abort('connectionreset');
      });
      await ui.page.route(url => url.pathname.endsWith('/runtime/receipt'), async route => {
        const response = await route.fetch({ maxRedirects: 0 });
        lookups.push(await response.json());
        await route.fulfill({ response });
      });
      if (kind === 'submit') {
        await writtenRecipient(ui);
      }
      await ui.editor.fill(submittedText);
      await expect.poll(async () => (await ui.evidence()).first.draft_json.text).toBe(submittedText);
      await ui.command(kind).click();
      await expect.poll(() => lookups.length).toBe(1);
      const original = JSON.parse(commands[0]);
      expect(original.kind).toBe(kind);
      const expectReceipt = { request_id: original.request_id, accepted: point === 'after' };
      if (point === 'after') expectReceipt.kind = kind;
      expect(lookups[0]).toEqual(expectReceipt);
      if (point === 'before') {
        expect((await ui.evidence()).turns).toHaveLength(0);
        await expect(ui.editor).toHaveValue(submittedText);
        await ui.panel.locator('[data-receipt]').click();
        await expect.poll(() => lookups.length).toBe(2);
        expect(commands).toHaveLength(1);
        const retryDelivery = ui.panel.locator('[data-retry-delivery]');
        await expect(retryDelivery).toBeEnabled();
        await retryDelivery.click();
        await expect.poll(() => commands.length).toBe(2);
        expect(commands[1]).toBe(commands[0]);
      } else {
        expect(committed).toBe(200);
      }
      if (kind === 'turn') {
        await expect(ui.editor).toHaveValue('');
        await expect(ui.command('turn')).toBeDisabled();
      } else {
        await expect(ui.editor).toHaveCount(0);
      }
      await expect(ui.panel.locator('[data-receipt]')).not.toBeVisible();
      const after = await ui.evidence();
      const action = after.actions.filter(value => value.kind === kind);
      expect(action).toHaveLength(1);
      expect(action[0].request_id).toBe(original.request_id);
      assertOneTurn(after, submittedText, original.request_id);
      expect(commands).toHaveLength(point === 'before' ? 2 : 1);
      return { kind, lost: point, posts: commands.length, receipt_checks: lookups.length, saved_turns: 1 };
    });
  }
}

const cabinetPrograms = new Map([
  ['adm03-specialist-between', { program: 'specialist', role: 'admin', planned: 9 }],
  ['adm03-student-resume', { program: 'student', role: 'member', planned: 5 }],
  ['adm04-specialist-finish', { program: 'specialist', role: 'admin', planned: 9, finish: true }],
  ['adm04-student-finish', { program: 'student', role: 'member', planned: 5, finish: true }],
]);

async function cabinets(browser, base, { program, role, planned, finish }) {
  const context = await browser.newContext({ serviceWorkers: 'block' });
  const management = await browser.newContext({ serviceWorkers: 'block' });
  const platform = await browser.newContext({ serviceWorkers: 'block' });
  context.setDefaultTimeout(15000);
  management.setDefaultTimeout(15000);
  try {
    const target = await json(await context.request.get(base + '/__u02/cabinet'));
    const { assessment_id: assessmentId, assignment_id: assignmentId, owner_id: ownerId,
      organization_id: organizationId, versions: [initial, alternate] } = target;
    expect(alternate).toMatchObject({ name: initial.name, assignment_ref: initial.assignment_ref });
    const adminUrl = base + '/users/admin/organizations/' + organizationId;
    const url = base + '/users/assessment/' + assessmentId + '/runtime';
    const control = async name => json(await context.request.post(base + '/__u02/control/' + name));
    const facts = async () => json(await context.request.get(base + '/__u02/evidence'));
    const read = async () => json(await context.request.get(url));
    const journey = async () => json(await context.request.get(base + '/users/' + ownerId + '/journey-state'));
    const bootstrap = async () => json(await context.request.get(base + '/users/' + ownerId + '/session-bootstrap'));
    const page = await context.newPage();
    const card = page.locator('#dashboard-panel [data-assessment-id="' + assessmentId + '"]');
    const panel = page.locator('#assessment-run-panel');
    const requests = [];
    const pendingRuntimeReads = new Set();
    page.on('request', request => {
      if (request.method() === 'GET' && request.url() === url) pendingRuntimeReads.add(request);
      if (request.method() === 'POST' && request.url().startsWith(url)) {
        requests.push(request.url() === url + '/prepare' ? 'prepare' : request.postDataJSON().kind);
      }
    });
    page.on('requestfinished', request => pendingRuntimeReads.delete(request));
    page.on('requestfailed', request => pendingRuntimeReads.delete(request));
    const signIn = async () => {
      await page.goto(base, { waitUntil: 'domcontentloaded' });
      await page.locator('#email-input').fill(target.email);
      const mode = page.waitForResponse(item => item.url().endsWith('/users/auth/email/request-link'));
      await page.locator('#request-magic-link-button').click();
      expect((await json(await mode)).auth_mode).toBe('password');
      await page.locator('#magic-token-input').fill('Cabinet-synthetic-03!');
      const authenticated = page.waitForResponse(item => item.url().endsWith('/users/auth/email/password-login'));
      await page.locator('#verify-magic-link-button').click();
      expect((await json(await authenticated)).user.id).toBe(ownerId);
    };
    const myCabinet = async () => {
      if (role === 'admin') {
        await expect(page.locator('#admin-organizations-panel')).toBeVisible();
        const account = page.locator('.org-admin-account-menu summary');
        await account.click();
        await page.getByRole('button', { name: 'Моя оценка', exact: true }).click();
      }
      await expect(card).toBeVisible();
    };
    const send = async kind => {
      const response = page.waitForResponse(item => item.url() === url + '/commands');
      await panel.locator('[data-command="' + kind + '"]').click();
      return json(await response);
    };
    const submit = async () => {
      await panel.locator('textarea').fill(submittedText);
      await selectOnlyRecipient(panel, 'submit', 'participant');
      await send('submit');
      await control('drain');
    };
    await signIn();
    await myCabinet();
    await expect(card).toHaveAttribute('data-assignment-id', String(assignmentId));
    await expect(card).toContainText('0 из ' + planned);
    expect((await journey()).assessment).toMatchObject({
      status: 'planned', assessment_id: assessmentId, assignment_id: assignmentId,
      runtime_kind: 'assessment', action: 'prepare_assessment',
    });
    await card.getByRole('button', { name: 'Перейти к подготовке' }).click();
    await expect(panel).toBeVisible();
    await expect.poll(async () => (await read()).state).toBe('preparing');
    await control('drain');
    await expect.poll(async () => (await read()).state).toBe('ready');
    await send('start');
    const first = await read();
    expect(first.current_situation.case_id).toBe(program === 'specialist' ? 'CASE.SPEC.01' : 'CASE.STUD.01');
    await control('tick');
    await submit();
    await expect.poll(async () => (await read()).state).toBe('between');
    if (program === 'specialist') {
      await send('next');
      await expect(panel).toContainText('Ситуация 2');
      await control('tick');
      await submit();
      await expect.poll(async () => (await read()).state).toBe('between');
    }
    const completed = program === 'specialist' ? 2 : 1;
    const before = await facts();
    const between = await read();
    expect(between).toMatchObject({
      state: 'between', position: completed, current_situation: { state: 'ready' },
    });
    if (finish) {
      return await completedCabinets({ base, context, management, page, panel, card, target, initial,
        role, planned, completed, before, read, bootstrap, control, facts, requests, signIn, myCabinet });
    }
    const check = (async () => {
      const state = (await journey()).assessment;
      expect(state).toMatchObject({ status: 'between', assessment_id: assessmentId, assignment_id: assignmentId });
      const snapshot = await bootstrap();
      expect(snapshot.dashboard.current_assessments).toHaveLength(1);
      expect(snapshot.dashboard.current_assessments[0]).toMatchObject({
        assessment_id: assessmentId, assignment_id: assignmentId, runtime_kind: 'assessment',
        program_definition_id: initial.id, program_version: initial.version, status: 'between', action: 'resume_assessment', completed_cases: completed, total_cases: planned,
        presented_cases: completed, closed_cases: completed, elapsed_seconds: between.elapsed_seconds,
      });
      expect(Date.parse(snapshot.dashboard.current_assessments[0].calendar_deadline)).toBe(Date.parse(between.calendar_deadline));
    });
    await panel.getByRole('button', { name: 'Мои оценки', exact: true }).click();
    await control('tick');
    await expect(card).toContainText(completed + ' из ' + planned);
    await expect(card).toContainText('Между ситуациями');
    await check();
    if (role === 'admin') {
      await page.locator('#participant-return-management-button').click();
      const organization = page.locator('[data-organization-id="' + target.organization_id + '"]');
      await organization.getByRole('button', { name: 'Участники оценки', exact: true }).click();
      const row = organization.locator('[data-member-user-id="' + ownerId + '"]');
      await expect(row).toContainText('Между ситуациями');
      await expect(row).toContainText('Завершено 2 из 9');
      await row.locator('[data-action="open-member-card"]').click();
      const dialog = page.locator('dialog[open]');
      await expect(dialog).toContainText('Между ситуациями');
      await expect(dialog).toContainText('Завершено 2 из 9');
      await page.keyboard.press('Escape');
      const list = await json(await context.request.get(base + '/users/admin/organizations'));
      const stage = list.items.find(org => org.id === target.organization_id).members
        .find(member => member.user_id === ownerId).assessment_stages['specialist-pilot'];
      expect(stage).toMatchObject({ assessment_id: assessmentId, assignment_id: assignmentId, status: 'between',
        can_cancel: false, progress: { completed, planned, presented: completed, closed: completed } });
      await myCabinet();
    }
    await json(await management.request.get(base + '/__u02/session?actor=other-admin'));
    await json(await platform.request.get(base + '/__u02/session?actor=platform'));
    const adminPage = await management.newPage();
    const adminOrganization = adminPage.locator('[data-organization-id="' + organizationId + '"]');
    const adminRow = adminOrganization.locator('[data-member-user-id="' + ownerId + '"]');
    const adminCardButton = adminRow.locator('[data-action="open-member-card"]');
    const adminList = async () => {
      const orgs = await json(await management.request.get(base + '/users/admin/organizations'));
      const organization = orgs.items.find(item => item.id === organizationId);
      return { program: organization.assessment_program,
        member: organization.members.find(item => item.user_id === ownerId) };
    };
    const readReadiness = async () => {
      const questionnaire = await json(await management.request.get(adminUrl + '/questionnaire'));
      return questionnaire.items.find(item => item.assignment_ref === initial.assignment_ref).readiness;
    };
    const openPeople = async () => {
      await adminOrganization.getByRole('button', { name: 'Участники оценки', exact: true }).click();
      await expect(adminRow).toBeVisible();
    };
    await adminPage.goto(base);
    await openPeople();
    await expect(adminRow).toContainText('Завершено ' + completed + ' из ' + planned);
    await expect(adminCardButton).toHaveAttribute('data-assignment-id', String(assignmentId));
    const original = await adminList();
    const originalStage = original.member.assessment_stages[initial.assignment_ref];
    expect(originalStage).toMatchObject({
      program_definition_id: initial.id, program_version: initial.version, assessment_id: assessmentId,
      assignment_id: assignmentId, status: 'between',
    });
    const initialReadiness = await readReadiness();
    expect(initialReadiness).toMatchObject({
      program_definition_id: initial.id, program_version: initial.version,
      roles: { total: 1, ready: 1 }, assessment_states: { between: 1 },
    });
    const changed = await json(await platform.request.put(adminUrl + '/assessment-program', {
      data: { program_definition_id: alternate.id, operation_id: 'adm03-browser-switch-version' },
    }));
    expect(changed.connection).toMatchObject({
      program_definition_id: alternate.id, program_version: alternate.version,
    });
    await adminPage.reload();
    await openPeople();
    await expect(adminRow.locator('.admin-organization-current-stage')).toHaveText('Оценка не назначена');
    await expect(adminRow).not.toContainText('Завершено ' + completed + ' из ' + planned);
    await expect(adminCardButton).toHaveAttribute('data-assignment-id', '');
    await expect(adminCardButton).toHaveAttribute('data-assessment-program-id', String(alternate.id));
    await expect(adminRow.locator('[data-action="open-member-assignment"], [data-action="cancel-member-assignment"], ' +
      '[data-action="check-member-preparation"]')).toHaveCount(0);
    await adminCardButton.click();
    const alternateCard = adminPage.locator('dialog.org-admin-member-card');
    await expect(alternateCard).toContainText('Оценка не назначена');
    await expect(alternateCard.locator('[data-card-cancel-assignment]:visible, [data-card-check]:visible')).toHaveCount(0);
    await adminPage.keyboard.press('Escape');
    await adminOrganization.getByRole('button', { name: 'Анкета', exact: true }).click();
    await expect(adminOrganization.locator('[data-admin-view="questionnaire"]')).toContainText(
      'Для выбранной оценки ещё нет назначенных участников.',
    );
    const connected = await adminList();
    const alternateReadiness = await readReadiness();
    expect(connected.program.program_definition_id).toBe(alternate.id);
    expect(connected.member.assessment_stages[alternate.assignment_ref]).toBeUndefined();
    expect(connected.member.assessment_assignments).toContain(initial.assignment_ref);
    expect(alternateReadiness).toMatchObject({
      program_definition_id: alternate.id, program_version: alternate.version, roles: { total: 0, ready: 0 },
    });
    expect(alternateReadiness.assessment_states).toEqual({});
    await check();
    const submittedBefore = before.positions.slice(0, completed);
    for (const situation of submittedBefore) {
      expect(situation.final_checksum).toMatch(/^[a-f0-9]{64}$/);
      expect(situation.submission_checksum).toMatch(/^[a-f0-9]{64}$/);
      expect(situation.submission_count).toBeGreaterThan(0);
    }
    const loggedOut = page.waitForResponse(response => response.url().endsWith('/users/session/logout'));
    await page.locator('#dashboard-panel [data-header-user-menu]').hover();
    await page.locator('#dashboard-restart-button').click();
    await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
    await loggedOut;
    await expect(page.locator('#email-input')).toBeVisible();
    await signIn();
    await myCabinet();
    await card.getByRole('button', { name: 'Продолжить оценку' }).click();
    await expect(panel.getByRole('button', { name: 'Открыть ситуацию' })).toBeVisible();
    const reloadGet = page.waitForResponse(response => response.url() === url && response.request().method() === 'GET');
    await page.reload();
    await json(await reloadGet);
    await expect(panel.getByRole('button', { name: 'Открыть ситуацию' })).toBeVisible();
    const reloaded = await facts();
    expect(reloaded).toEqual(before);
    expect(reloaded.program_definition_id).toBe(initial.id);
    expect(requests.filter(kind => kind === 'prepare')).toHaveLength(1);
    expect(requests).not.toContain('finish');
    const countNext = requests.filter(kind => kind === 'next').length;
    await send('next');
    await expect(panel.locator('textarea')).toBeVisible();
    await expect(panel.locator('[data-command="submit"]')).toBeEnabled();
    const after = await read();
    expect(after.current_situation).toMatchObject({
      position: completed, situation_id: between.current_situation.situation_id, state: 'active',
      ...(program === 'specialist' ? { case_id: 'CASE.SPEC.03' } : {}),
    });
    expect(requests.filter(kind => kind === 'next')).toHaveLength(countNext + 1);
    expect(requests).not.toContain('finish');
    expect(after.calendar_deadline).toBe(between.calendar_deadline);
    expect(after.elapsed_seconds).toBe(between.elapsed_seconds);
    const opened = await facts();
    expect(opened.legacy).toEqual({ cycles: 0, sessions: 0 });
    expect(opened.program_definition_id).toBe(initial.id);
    expect(opened.positions.slice(0, completed)).toEqual(submittedBefore);
    await panel.getByRole('button', { name: 'Мои оценки', exact: true }).click();
    await expect(card).toBeVisible();
    // The editor reads runtime after each command and periodically. A late GET
    // can legitimately close collection, which would mask the cabinet-only check.
    await expect.poll(() => pendingRuntimeReads.size).toBe(0);
    await expect(panel).not.toBeVisible();
    expect(await facts()).toEqual(opened);
    await control('expire');
    // By itself the cabinet reader cannot close a collection after its deadline.
    await checkAfterExpiry(bootstrap, journey, facts, opened);
    const ended = await read();
    expect(ended).toMatchObject({ state: 'collection_closed', close_reason: 'time_budget' });
    await page.reload();
    await expect(card.getByRole('button', { name: 'Открыть обработку' })).toBeVisible();
    await card.getByRole('button', { name: 'Открыть обработку' }).click();
    await expect(page.locator('#processing-panel')).toBeVisible();
    const m8 = await json(await context.request.get(base + '/users/assessment/m8/cycles/' + assessmentId + '/status'));
    expect(m8).toMatchObject({ assessment_id: assessmentId, collection_status: 'collection_closed' });
    return { assessment_id: assessmentId, assignment_id: assignmentId, program, planned, completed,
      versions: { initial, alternate, initial_stage: originalStage,
        initial_readiness: initialReadiness, alternate_readiness: alternateReadiness,
        alternate_stage: connected.member.assessment_stages[alternate.assignment_ref] ?? null },
      between: before, reloaded, opened, commands: requests, collection: ended.state };
  } finally {
    await Promise.all([platform.close(), management.close(), context.close()]);
  }
}

async function completedCabinets({ base, context, management, page, panel, card, target, initial,
  role, planned, completed, before, read, bootstrap, control, facts, requests, signIn, myCabinet }) {
  const { assessment_id: assessmentId, assignment_id: assignmentId, owner_id: ownerId,
    organization_id: organizationId } = target;
  const finish = panel.getByRole('button', { name: 'Завершить оценку с сохранёнными ответами' });
  const denied = page.waitForEvent('dialog');
  const firstClick = finish.click();
  await (await denied).dismiss();
  await firstClick;
  expect(requests.filter(kind => kind === 'finish')).toHaveLength(0);
  expect((await read()).state).toBe('between');
  page.once('dialog', dialog => void dialog.accept());
  await finish.click();
  await expect(panel.getByRole('button', { name: 'Перейти к результату' })).toBeVisible();
  expect(requests.filter(kind => kind === 'finish')).toHaveLength(1);
  const closed = await facts();
  expect(closed).toMatchObject({ state: 'collection_closed', close_reason: 'participant_finished',
    assessment_id: assessmentId, assignment_id: assignmentId, legacy: { cycles: 0, sessions: 0 } });
  expect(closed.positions.filter(position => position.presented_at)).toHaveLength(completed);
  expect(closed.positions.slice(0, completed)).toEqual(before.positions.slice(0, completed));

  const checkCard = async (state, reportId = null) => {
    const { dashboard } = await bootstrap();
    expect(dashboard.current_assessments).toHaveLength(0);
    expect(dashboard.completed_assessments).toHaveLength(1);
    expect(dashboard.completed_assessments[0]).toMatchObject({
      assessment_id: assessmentId, assignment_id: assignmentId, program_definition_id: initial.id,
      program_version: initial.version, report_id: reportId, status: state,
      completed_cases: completed, presented_cases: completed, total_cases: planned,
    });
    return dashboard.completed_assessments[0];
  };
  const pending = await checkCard('processing');
  const secondary = await context.newPage();
  const outcome = secondary.locator('#processing-panel');
  await secondary.goto(base + '/?screen=assessment-run&assessment_id=' + assessmentId);
  await secondary.getByRole('button', { name: 'Перейти к результату' }).click();
  await expect(outcome).toContainText('Готовим результат');
  await expect(outcome.getByRole('button', { name: 'Посмотреть результат' })).toHaveCount(0);
  await secondary.getByRole('button', { name: 'В личный кабинет' }).click();
  const pendingCard = secondary.locator('#dashboard-panel [data-assessment-id="' + assessmentId + '"]');
  await expect(pendingCard).toContainText('Готовим результат');
  await secondary.reload();
  await expect(pendingCard).toContainText('Готовим результат');
  await checkCard('processing');

  await json(await management.request.get(base + '/__u02/session?actor=other-admin'));
  const adminPage = await management.newPage();
  const org = adminPage.locator('[data-organization-id="' + organizationId + '"]');
  const row = org.locator('[data-member-user-id="' + ownerId + '"]');
  const memberCard = adminPage.locator('dialog.org-admin-member-card');
  const openPeople = async () => {
    await org.getByRole('button', { name: 'Участники оценки', exact: true }).click();
    await expect(row).toBeVisible();
  };
  await adminPage.goto(base);
  await openPeople();
  await expect(row).toContainText('Готовим результат');
  await row.locator('[data-action="open-member-card"]').click();
  await expect(memberCard).toContainText('Готовим результат');
  await expect(memberCard.getByRole('button', { name: 'Проверить состояние' })).toBeVisible();
  await adminPage.keyboard.press('Escape');
  const registryUrl = base + '/users/admin/m8-access/reports?organization_id=' + organizationId
    + '&program_definition_id=' + initial.id;
  const pendingRegistry = await json(await management.request.get(registryUrl));
  expect(pendingRegistry.items).toHaveLength(1);
  expect(pendingRegistry.items[0]).toMatchObject({ assessment_id: assessmentId, status: 'preparing', report_id: null });
  const statusUrl = base + '/users/assessment/m8/cycles/' + assessmentId + '/status';
  expect(await json(await context.request.get(statusUrl))).toMatchObject({ report_id: null, results_status: 'processing' });

  const published = await control('publish-result');
  expect(published.partial_result).toMatchObject({
    is_incomplete: true, progress: { completed, presented: completed, planned },
  });
  const reportId = published.report_id;
  const ready = await checkCard('report_ready', reportId);
  expect(ready.results_revision_id).toBe(published.results_revision_id);
  const latestUrl = base + '/users/admin/m8-access/assessments/' + assessmentId + '/reports/latest';
  expect(await json(await management.request.get(latestUrl))).toEqual({ assessment_id: assessmentId, id: reportId });
  const registry = await json(await management.request.get(registryUrl));
  expect(registry.items).toHaveLength(1);
  expect(registry.items[0]).toMatchObject({ assessment_id: assessmentId, program_definition_id: initial.id,
    status: 'ready', report_id: reportId, results_revision_id: published.results_revision_id });
  const currentStatus = await json(await context.request.get(statusUrl));
  expect(currentStatus).toMatchObject({ assessment_id: assessmentId, report_id: reportId, results_status: 'ready' });

  const readReportPage = async (tab, actor, trigger) => {
    const reportUrl = base + (actor === 'customer' ? '/users/admin/m8-access/reports/' : '/users/assessment/m8/reports/') + reportId;
    const response = tab.waitForResponse(item => item.url() === reportUrl);
    await trigger.click();
    expect(await json(await response)).toMatchObject({ assessment_id: assessmentId, id: reportId,
      results_revision_id: published.results_revision_id, audience: actor });
    await expect(tab.locator('#m8-report-state')).toHaveText('Результат готов');
    await expect(tab.locator('#m8-report-partial')).toContainText('Подтверждено ' + completed + ' из ' + planned);
    const pdf = await tab.request.get(reportUrl + '/pdf');
    expect(pdf.status()).toBe(200);
    expect((await pdf.body()).subarray(0, 4).toString()).toBe('%PDF');
  };
  // This tab has remained on the closed runtime while the report was published.
  await panel.getByRole('button', { name: 'Перейти к результату' }).click();
  await readReportPage(page, 'assessee', page.locator('#processing-panel').getByRole('button', { name: 'Посмотреть результат' }));

  await adminPage.reload();
  await openPeople();
  await readReportPage(adminPage, 'customer', row.locator('[data-action="open-member-report"]'));
  const back = adminPage.locator('#report-back-button');
  await back.click();
  await expect(row).toBeVisible();
  await row.locator('[data-action="open-member-card"]').click();
  await readReportPage(adminPage, 'customer', memberCard.getByRole('button', { name: /Открыть отчёт|Открыть пояснение/ }));
  await back.click();
  await expect(memberCard).toBeVisible();
  await expect(memberCard).toContainText('Отчёт готов');
  await adminPage.keyboard.press('Escape');
  await expect(row).toBeVisible();
  await org.getByRole('button', { name: 'Отчёты организации' }).click();
  const registryScreen = adminPage.locator('#admin-reports-panel');
  const programFilter = registryScreen.locator('#admin-reports-program');
  await programFilter.selectOption('program-definition:' + initial.id);
  await expect(programFilter).toHaveValue('program-definition:' + initial.id);
  await readReportPage(adminPage, 'customer', registryScreen.getByRole('button', { name: /^(Открыть|Открыть пояснение)$/ }));
  await adminPage.reload();
  await expect(adminPage.locator('#m8-report-state')).toHaveText('Результат готов');
  await back.click();
  await expect(registryScreen.locator('#admin-reports-program')).toHaveValue('program-definition:' + initial.id);

  // The participant's ordinary card survives leaving the report and signing in again.
  await json(await context.request.post(base + '/users/session/logout'));
  await signIn();
  await myCabinet();
  await readReportPage(page, 'assessee', card.getByRole('button', { name: /Открыть отчёт|Открыть пояснение/ }));
  await secondary.close();
  const after = await facts();
  expect(after.legacy).toEqual({ cycles: 0, sessions: 0 });
  expect(after.positions.slice(0, completed)).toEqual(before.positions.slice(0, completed));
  return { assessment_id: assessmentId, assignment_id: assignmentId, program: initial, planned, completed,
    before, closed, after, pending, ready, published, pending_registry: pendingRegistry.items[0],
    ready_registry: registry.items[0], command_kinds: requests, owner_role: role };
}

async function checkAfterExpiry(bootstrap, journey, facts, opened) {
  const { dashboard } = await bootstrap();
  expect(dashboard.current_assessments).toHaveLength(1);
  expect(dashboard.current_assessments[0].status).toBe('active');
  expect((await journey()).assessment.status).toBe('active');
  expect(await facts()).toEqual(opened);
}

const selected = process.argv.slice(2);
const names = selected.length ? selected : [...cases.keys()];
for (const name of names) if (!cases.has(name) && !cabinetPrograms.has(name)) throw new Error(`Unknown U02 case: ${name}`);
if (!process.env.TEST_DATABASE_URL) throw new Error('A loopback TEST_DATABASE_URL is required');

const started = new Date().toISOString();
const results = [];
const browser = await chromium.launch({ executablePath: process.env.P4K_CHROMIUM_BIN });
const browserVersion = browser.version();
try {
  for (const name of names) {
    const caseStarted = new Date().toISOString();
    let server;
    let ui;
    try {
      const cabinet = cabinetPrograms.get(name);
      server = await fixture(cabinet?.role || (adminCases.has(name) ? 'admin' : 'member'), cabinet?.program);
      let proof;
      if (cabinet) proof = await cabinets(browser, server.base, cabinet);
      else {
        ui = await assessment(browser, server.base);
        proof = await cases.get(name)(ui);
        await ui.context.close();
      }
      await server.stop();
      results.push({ name, started_utc: caseStarted, finished_utc: new Date().toISOString(), status: 'PASS',
        frontend_sha256: ui?.frontendSha256, pinned_program: server.pinnedProgram, ...proof });
      console.log(`${name}: PASS`);
    } catch (error) {
      await ui?.context.close().catch(() => {});
      await server?.stop().catch(() => {});
      results.push({ name, started_utc: caseStarted, finished_utc: new Date().toISOString(), status: 'FAIL',
        error: String(error.stack ?? error) });
      console.error(`${name}: FAIL\n${error}`);
    }
  }
} finally {
  await browser.close();
}
const summary = { started_utc: started, finished_utc: new Date().toISOString(),
  mode: 'Chromium plus actual HTTP and isolated PostgreSQL with controlled provider',
  node: process.version, browser: browserVersion, results };
if (process.env.P4K_U02_BROWSER_EVIDENCE) {
  await writeFile(process.env.P4K_U02_BROWSER_EVIDENCE, JSON.stringify(summary, null, 2) + '\n');
}
process.exitCode = results.some(result => result.status !== 'PASS') ? 1 : 0;
