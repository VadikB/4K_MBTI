/** U02 browser + actual FastAPI + an owned PostgreSQL database. The provider is controlled. */
import { chromium, expect } from '@playwright/test';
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

async function fixture() {
  const child = spawn(python, ['-B', 'tests/browser/fixtures/assessment_u02_live_server.py'], {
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
    await expect.poll(async () => {
      try { return (await fetch(base + '/__u02/ready')).status; }
      catch { return 0; }
    }, { timeout: 8000 }).toBe(200);
    return { base, stop };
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
  const root = await json(await context.request.get(base + '/__u02/session'));
  const url = `${base}/users/assessment/${root.assessment_id}/runtime`;
  const page = await context.newPage();
  const panel = page.locator('#assessment-run-panel');
  await page.goto(base);
  const screenSource = page.waitForResponse(response => response.url() === base + '/web/js/screens/assessment-run.js');
  await page.evaluate(async ({ owner_id: ownerId, assessment_id: assessmentId }) => {
    const { state } = await import('/web/js/state.js');
    const { openAssessmentRun } = await import('/web/js/screens/assessment-run.js');
    state.pendingUser = { id: ownerId };
    state.identityEpoch = 1;
    await openAssessmentRun(assessmentId);
  }, root);
  const frontendSha256 = createHash('sha256').update(await (await screenSource).body()).digest('hex');
  const read = async () => json(await context.request.get(url));
  const evidence = async () => json(await context.request.get(base + '/__u02/evidence'));
  const control = async name => json(await context.request.post(base + `/__u02/control/${name}`));
  const editor = panel.locator('textarea');
  const command = kind => panel.locator(`[data-command="${kind}"]`);
  return { context, page, panel, url, read, evidence, control, editor, command, frontendSha256 };
}

function scope(view, kind, requestId) {
  return { kind, request_id: requestId, expected_position: view.position,
    situation_id: view.current_situation.situation_id, expected_revision: view.current_situation.revision };
}

function assertOneTurn(evidence, text, key) {
  expect(evidence.turns).toHaveLength(1);
  expect(evidence.turns[0]).toMatchObject({ text, payload: { request_id: key } });
}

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
        for (const recipient of await ui.panel.locator('input[type="checkbox"]:checked').all()) {
          if (await recipient.getAttribute('value') !== 'participant') await recipient.uncheck();
        }
        await ui.panel.locator('input[value="participant"]').check();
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
        const retryDelivery = ui.panel.locator('[data-receipt]');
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

const selected = process.argv.slice(2);
const names = selected.length ? selected : [...cases.keys()];
for (const name of names) if (!cases.has(name)) throw new Error(`Unknown U02 case: ${name}`);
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
      server = await fixture();
      ui = await assessment(browser, server.base);
      const proof = await cases.get(name)(ui);
      await ui.context.close();
      await server.stop();
      results.push({ name, started_utc: caseStarted, finished_utc: new Date().toISOString(), status: 'PASS',
        frontend_sha256: ui.frontendSha256, ...proof });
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
