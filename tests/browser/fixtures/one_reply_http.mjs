// Синтетическая оболочка входа. Runtime, запоздалый ответ и квитанция проходят через FastAPI.
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const { port, assessment, participant, answer, materials, folder } = JSON.parse(fs.readFileSync(0, 'utf8'));
const base = 'http://127.0.0.1:' + port;
const url = base + '/?screen=assessment-run&assessment_id=' + assessment;
const runtime = '/users/assessment/' + assessment + '/runtime';
const chrome = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const browser = await chromium.launch(fs.existsSync(chrome) ? { executablePath: chrome } : {});
try {
  const page = await browser.newPage({ locale: 'ru-RU', viewport: { width: 1200, height: 900 } });
  page.setDefaultTimeout(30000);
  const user = { id: participant, email: 'member@example.test', full_name: 'Участник' };
  const lost = Promise.withResolvers();
  await page.route('**/*', async (route) => {
    const target = new URL(route.request().url());
    const p = target.pathname;
    if (target.origin !== base) return route.abort();
    if (p === runtime + '/commands') {
      const confirmed = await route.fetch();
      lost.resolve(confirmed.status());
      return route.abort('connectionreset');
    }
    if (p.startsWith(runtime)) return route.continue();
    if (p === '/users/session/restore' || p === '/users/' + participant + '/session-bootstrap') {
      return route.fulfill({ json: { user, authenticated: true, is_admin: false, dashboard: {} } });
    }
    if (p === '/users/' + participant + '/journey-state') {
      return route.fulfill({ json: { next_action: 'show_dashboard', profile: { status: 'complete' } } });
    }
    if (p === '/users/version') return route.fulfill({ json: { version: 'OR-05' } });
    if (p === '/' || p.startsWith('/web/')) {
      const file = p === '/' ? 'web/index.html' : p.slice(1);
      if (fs.existsSync(file)) return route.fulfill({ path: file });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto(url);
  const panel = page.locator('#assessment-run-panel');
  const editor = panel.getByRole('textbox', { name: 'Ваш ответ' });
  await editor.waitFor();
  expect(await panel.locator('[data-assessment-material] p').allTextContents()).toEqual(materials.map((m) => m.text));
  const saved = page.waitForResponse((response) => response.url().endsWith('/draft'));
  await editor.fill(answer);
  expect((await (await saved).json()).text).toBe(answer);
  await page.reload();
  await expect(editor).toHaveValue(answer, { timeout: 30000 });
  await page.screenshot({ path: path.join(folder, 'live-draft.png'), fullPage: true });
  await panel.locator('[data-command=submit]').click();
  await expect(panel.locator('[data-command=next]')).toBeVisible({ timeout: 30000 });
  expect(await lost.promise).toBe(200);
  await expect(panel.getByRole('status')).toContainText('Ответ принят');
  await page.screenshot({ path: path.join(folder, 'live-receipt.png'), fullPage: true });
} finally {
  await browser.close();
}
