// Снимки штатного интерфейса и статическая копия всех карточек из синтетических GET /m8/reports/{id}.
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const directory = path.resolve(process.argv[2]);
const chrome = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const browser = await chromium.launch(fs.existsSync(chrome) ? { executablePath: chrome } : {});
const origin = 'http://127.0.0.1';
const read = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));

async function render(folder) {
  const report = read(path.join(folder, 'report.json'));
  const { assessment_id: assessment, owner_user_id: id, c67 } = report;
  if (!id || !assessment || !report.id || !Array.isArray(c67?.skills)) throw Error('Нет проекции отчёта участника');
  const user = { id, email: 'member@example.test', full_name: 'Участник' };
  const page = await browser.newPage({ locale: 'ru-RU', viewport: { width: 1440, height: 1000 } });
  let loaded = false;
  await page.route('**/*', (route) => {
    const target = new URL(route.request().url()), p = target.pathname;
    if (target.origin !== origin) return route.abort();
    if (p === '/users/session/restore' || p === '/users/' + id + '/session-bootstrap') {
      return route.fulfill({ json: { user, authenticated: true, is_admin: false, dashboard: {} } });
    }
    if (p === '/users/' + id + '/journey-state') {
      return route.fulfill({ json: { next_action: 'show_dashboard', profile: { status: 'complete' } } });
    }
    if (p === '/users/version') return route.fulfill({ json: { version: 'OR-05' } });
    if (p === '/users/assessment/m8/reports/' + report.id) {
      loaded = true;
      return route.fulfill({ json: report });
    }
    if (p === '/users/assessment/m8/assessments/' + assessment + '/reports/latest') return route.fulfill({ json: report });
    if (p === '/users/assessment/m8/reports/' + report.id + '/comparison') {
      return route.fulfill({ json: { mode: 'none', skills: [] } });
    }
    if (p === '/users/assessment/m8/history') return route.fulfill({ json: { assessments: [] } });
    if (p === '/' || p.startsWith('/web/')) {
      const file = p === '/' ? 'web/index.html' : p.slice(1);
      if (fs.existsSync(file)) return route.fulfill({ path: file });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  const params = new URLSearchParams({ screen: 'report', assessment_id: assessment, report_id: report.id });
  await page.goto(origin + '/?' + params);
  const skills = page.locator('#m8-report-skills [data-skill-id]');
  await expect(page.locator('#m8-report-state')).toHaveText('Результат готов', { timeout: 20000 });
  expect(loaded).toBe(true);
  await expect(skills).toHaveCount(c67.skills.length);
  const rendered = await skills.evaluateAll((items) => items.map((item) => item.dataset.skillId));
  expect(rendered.sort()).toEqual(c67.skills.map((s) => String(s.skill_id)).sort());
  await page.screenshot({ path: path.join(folder, 'report-wide.png'), fullPage: true });
  const html = await page.evaluate(() => {
    const source = document.querySelector('#m8-report-shell');
    const copy = source.cloneNode(true);
    copy.querySelector('#m8-report-state').textContent = 'Синтетическая проверка · управляемые ответы';
    copy.querySelectorAll('.m8-comparison, #m8-report-detail, .m8-chart-modes, .report-tabs, select').forEach((el) => el.remove());
    const rows = copy.querySelectorAll('.m8-skill-row');
    for (const row of rows) {
      document.getElementById(row.id).click();
      const entry = document.createElement('details');
      const title = document.createElement('summary');
      title.className = 'm8-skill-row';
      title.innerHTML = row.innerHTML;
      const detail = document.querySelector('#m8-skill-detail').cloneNode(true);
      detail.removeAttribute('id');
      detail.querySelector('button').remove();
      entry.append(title, detail);
      row.replaceWith(entry);
    }
    copy.querySelectorAll('script,button').forEach((el) => el.remove());
    const styles = [...document.styleSheets].filter((sheet) => /\/(base|tokens|components|report|utilities)\.css/.test(sheet.href))
      .flatMap((sheet) => [...sheet.cssRules].map((rule) => rule.cssText)).join('\n');
    return '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">' +
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">' +
      '<title>Проверка М8 · Специалист</title><style>' + styles +
      '\nbody{display:block;padding:1rem}#report-panel{margin:auto;max-width:980px}.m8-chart-layout{display:block!important}' +
      '.m8-skill-detail{position:static!important;max-height:none!important}summary{cursor:pointer}summary.m8-skill-row:before{content:"＋"}' +
      'details[open]>summary.m8-skill-row:before{content:"−"}</style><main id="report-panel" class="panel report-panel is-m8-report">' +
      copy.outerHTML + '</main></html>';
  });
  await page.setViewportSize({ width: 390, height: 850 });
  await page.screenshot({ path: path.join(folder, 'report-mobile.png'), fullPage: true });
  await page.close();
  const proof = await browser.newPage({ javaScriptEnabled: false });
  await proof.setContent(html);
  await expect(proof.locator('#m8-report-shell')).toBeVisible();
  await expect(proof.locator('summary.m8-skill-row')).toHaveCount(c67.skills.length);
  if (c67.skills.length) {
    await proof.locator('summary.m8-skill-row').first().click();
    await expect(proof.locator('.m8-skill-detail').first()).toBeVisible();
  }
  await proof.close();
  fs.writeFileSync(path.join(folder, 'report.html'), html);
  console.log(path.basename(folder), 'skills', rendered.length);
}

try {
  const cases = fs.readdirSync(directory).filter((name) => fs.existsSync(path.join(directory, name, 'report.json')));
  if (!cases.length) throw Error('Нужны результаты прогона с OR_EVIDENCE');
  for (const name of cases) await render(path.join(directory, name));
} finally {
  await browser.close();
}
