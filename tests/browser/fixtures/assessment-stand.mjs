import { test as base, expect } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { browserStand } from './run-evidence.mjs';

const python = process.env.BROWSER_PYTHON || path.join(process.cwd(), '.venv/bin/python');
const test = base.extend({
  stand: async ({}, use, info) => {
    const dir = browserStand(info, 'assessment-contract');
    const statePath = path.join(dir, 'state.json');
    const cli = action => {
      const result = spawnSync(python, ['-B', 'scripts/test_stand.py', action, '--state', statePath, '--port', '18830'], { encoding: 'utf8' });
      if (result.status !== 0) throw new Error(action + ': ' + result.stderr);
    };
    cli('create');
    let server;
    try {
      cli('bootstrap');
      const seed = spawnSync(python, ['-B', 'scripts/assessment_stand_inputs.py', '--state', statePath], { encoding: 'utf8' });
      if (seed.status !== 0) throw new Error(seed.stderr);
      const fd = fs.openSync(path.join(dir, 'app.log'), 'a');
      server = spawn(python, ['-B', 'scripts/test_stand.py', 'serve', '--state', statePath], { stdio: ['ignore', fd, fd] });
      fs.closeSync(fd);
      const url = 'http://127.0.0.1:18830';
      await expect.poll(async () => { try { return (await fetch(url + '/health/ready')).status; } catch { return 0; } }, { timeout: 30000 }).toBe(200);
      await use({ url, ...JSON.parse(fs.readFileSync(statePath)).assessment_contract });
    } finally {
      if (server && server.exitCode === null) {
        const ended = new Promise(resolve => server.once('exit', resolve));
        server.kill('SIGTERM');
        await Promise.race([ended, new Promise(resolve => setTimeout(resolve, 5000))]);
        if (server.exitCode === null) { server.kill('SIGKILL'); await ended; }
      }
      cli('destroy');
    }
  },
});

async function owner(context, stand) {
  await context.addCookies([{ name: stand.cookie_name, value: stand.owner_token, url: stand.url }]);
}
const endpoint = stand => `${stand.url}/users/assessment/assignments/${stand.assignment_id}`;
async function confirm(request, stand) {
  const base = `${stand.url}/users/${stand.user_id}/acquaintance`;
  const initial = await (await request.get(base)).json();
  expect((await request.post(base + '/consent', { data: { version: initial.readiness.briefing.consent_version } })).status()).toBe(200);
  expect((await request.put(base + '/answers', { data: { confirm: true, answers: {
    answer_1: 'Проверяю заявки и рекомендую способ обработки.',
    answer_2: 'Сопоставляю данные и условия работы.',
    answer_3: 'Сроки и обещания подтверждает руководитель.',
  } } })).status()).toBe(200);
  expect((await request.post(base + '/resolve-profile')).status()).toBe(200);
}

export { test, expect, owner, endpoint, confirm };
