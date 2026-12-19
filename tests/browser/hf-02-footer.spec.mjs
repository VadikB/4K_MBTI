import { pageSurfaceColor } from './helpers/page-surface.mjs';
import { expect, test } from '@playwright/test';
import { accountFixture, assessmentId, serveHeaderFixture } from './fixtures/hf-01-app.mjs';
import { chooseAccountItem } from './helpers/account-menu.mjs';

test.use({ channel: 'chromium' });

const release = '2.2.31';
const yearLine = '© 2026 LIDUM';
const releaseLine = yearLine + ' · Релиз ' + release;
const contact = 'account@example.test';
const privacyName = 'Политика конфиденциальности';
const consentName = 'Согласие на обработку персональных данных';
const defaultPrivacyPath = '/web/assets/docs/privacy-policy.pdf';
const consentPath = '/web/assets/docs/personal-data-consent.pdf';
const viewports = [[1440, 900, 48], [1280, 720, 48], [768, 1024, 24], [360, 800, 16]];
const answer = 'Уточню ограничения и согласую порядок действий.';
const turns = Array.from({ length: 14 }, (_, index) => ({
  id: index + 1, kind: 'turn', author: 'participant', recipients: [],
  text: 'Ход ' + (index + 1) + '. ' + answer,
}));
const writtenMaterials = Array.from({ length: 12 }, (_, index) => ({
  title: 'Документ ' + (index + 1), text: answer.repeat(4), question: index === 11,
}));
const header = (page) => page.locator('.app-header');
const footer = (page) => page.locator('.app-footer');
const meta = (page) => footer(page).locator('.app-footer-meta');
const showRun = (page) => page.goto(stand.url + '/?screen=assessment-run&assessment_id=' + assessmentId);
const emailInput = (page) => page.locator('#email-input');
let stand;

test.beforeAll(async () => { stand = await serveHeaderFixture(); });
test.afterAll(async () => { await stand?.close(); });
test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-19T12:00:00Z'));
});

async function assertRelease(page, expected = releaseLine) {
  await expect(header(page)).toHaveCount(1);
  await expect(footer(page)).toHaveCount(1);
  await expect(footer(page)).toBeVisible();
  await expect(meta(page)).toHaveText(expected, { useInnerText: true });
  await expect(meta(page)).toHaveCSS('color', 'rgb(99, 114, 121)');
  await expect(header(page)).not.toContainText(/Релиз|Версия|2\.2\.31/);
  await expect(page.locator('[data-app-release-badge], .app-footer-release')).toHaveCount(0);
  await expect(page.locator('[data-app-release-number]:visible')).toHaveCount(expected === yearLine ? 0 : 1);
}

async function assertFlow(page, { width, height, gutter, short = false }) {
  await assertRelease(page);
  await page.evaluate(() => document.fonts.ready);
  await expect(footer(page)).toHaveCSS('background-color', pageSurfaceColor);
  await expect(meta(page)).toHaveCSS('font-family', /Onest/);
  await expect(meta(page)).toHaveCSS('font-size', '12px');
  await expect(meta(page)).toHaveCSS('line-height', '16px');
  await expect(meta(page)).toHaveCSS('font-weight', '400');
  for (const edge of ['left', 'right']) {
    await expect(header(page)).toHaveCSS('padding-' + edge, gutter + 'px');
    await expect(footer(page)).toHaveCSS('padding-' + edge, gutter + 'px');
  }
  const layout = await page.evaluate(() => {
    const root = document.documentElement;
    const box = (selector) => document.querySelector(selector).getBoundingClientRect().toJSON();
    return {
      scrollY, width: root.scrollWidth, height: root.scrollHeight,
      header: box('.app-header'), footer: box('.app-footer'), panel: box('.shell > .panel:not(.hidden)'),
      privacy: box('[data-footer-document="privacy"]'), consent: box('[data-footer-document="consent"]'),
      meta: box('.app-footer-meta'),
    };
  });
  expect(layout.width).toBe(width);
  expect(layout.header.height).toBe(72);
  expect(layout.header.bottom).toBeLessThanOrEqual(layout.panel.top);
  expect(layout.panel.bottom).toBeLessThanOrEqual(layout.footer.top);
  expect(layout.footer.width).toBe(width);
  expect(Math.abs(layout.footer.bottom + layout.scrollY - layout.height)).toBeLessThan(1);
  expect(layout.footer.height).toBe(width === 360 ? 112 : 88);
  if (short) expect(layout.footer.bottom).toBe(height);
  if (width === 360) expect(layout.consent.top - layout.privacy.bottom).toBe(8);
  else expect(layout.consent.left - layout.privacy.right).toBe(24);
  expect(layout.meta.top - layout.consent.bottom).toBe(8);
  for (const box of [layout.consent, layout.privacy, layout.meta]) {
    expect(box.left).toBeGreaterThanOrEqual(gutter);
    expect(box.right).toBeLessThanOrEqual(width - gutter);
  }
  return layout;
}

async function openAcquaintance(page) {
  const account = await accountFixture(page, { incomplete: true });
  account.acquaintance.readiness.briefing.questions = [
    'Что для вас важно в работе?', 'С кем вы согласуете решение?', 'Как вы начнёте работу?',
  ];
  account.acquaintance.state.answers_json = { answer_1: answer.repeat(12), answer_2: answer.repeat(11) };
  await page.goto(stand.url);
  await expect(page.locator('#onboarding-title')).toHaveText('Как вы начнёте работу?');
  await expect(page.locator('.onboarding-answer')).toBeEditable();
  return account;
}

async function assertInternalScroll(page, history, editor, latest, viewportHeight) {
  await history.evaluate((node) => { node.scrollTop = 0; });
  await expect.poll(() => history.evaluate((node) => node.scrollHeight - node.clientHeight)).toBeGreaterThan(50);
  expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(viewportHeight);
  const before = { editor: await editor.boundingBox(), footer: await footer(page).boundingBox() };
  await history.press('End');
  await expect.poll(() => history.evaluate((node) => node.scrollTop)).toBeGreaterThan(0);
  await expect(latest).toBeInViewport();
  expect(await page.evaluate(() => scrollY)).toBe(0);
  expect(await editor.boundingBox()).toEqual(before.editor);
  expect(await footer(page).boundingBox()).toEqual(before.footer);
}

async function assertReachable(locator) {
  await locator.scrollIntoViewIfNeeded();
  await expect(locator).toBeInViewport();
  expect(await locator.evaluate((node) => {
    const rect = node.getBoundingClientRect();
    const target = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
    return node.contains(target);
  })).toBe(true);
}

for (const [width, height, gutter] of viewports) {
  test.describe(`HF-02 ${width} × ${height}`, () => {
    test.use({ viewport: { width, height }, hasTouch: width === 360 });

    test('вход', async ({ page }) => {
      await accountFixture(page, { role: 'guest' });
      await page.goto(stand.url);
      await expect(emailInput(page)).toBeVisible();
      await expect(header(page).getByRole('button')).toHaveCount(0);
      await assertFlow(page, { width, height, gutter, short: true });
    });

    test('длинная таблица управления', async ({ page }) => {
      const { state } = await accountFixture(page, { role: 'admin', assigned: false });
      await page.goto(stand.url);
      const people = page.locator('[data-admin-view="people"]:visible');
      await expect(people).toBeVisible();
      await chooseAccountItem(page, 'Моя оценка');
      await expect(page.locator('#admin-assessment-empty-panel')).toBeVisible();
      await chooseAccountItem(page, 'Управление');
      await expect(people).toBeVisible();
      expect((await assertFlow(page, { width, height, gutter })).height).toBeGreaterThan(height);
      await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
      await expect(header(page)).not.toBeInViewport();
      await expect(footer(page)).toBeInViewport({ ratio: 1 });
      await expect(footer(page).getByRole('link', { name: consentName })).toBeInViewport({ ratio: 1 });
      expect(state.unexpected).toEqual([]);
    });

    test('пустая страница собственной оценки', async ({ page }) => {
      await accountFixture(page, { role: 'admin', assigned: false });
      await page.goto(stand.url);
      await chooseAccountItem(page, 'Моя оценка');
      await expect(page.locator('#admin-assessment-empty-panel')).toBeVisible();
      await assertFlow(page, { width, height, gutter, short: true });
    });

    test('знакомство', async ({ page }) => {
      const { state } = await openAcquaintance(page);
      await assertFlow(page, { width, height, gutter, short: true });
      await assertInternalScroll(page, page.locator('#onboarding-history'), page.locator('.onboarding-answer'),
        page.locator('#onboarding-title'), height);
      expect(state.unexpected).toEqual([]);
    });

    test('активная оценка', async ({ page }) => {
      const { state } = await accountFixture(page, { history: turns });
      await showRun(page);
      const editor = page.getByRole('textbox', { name: 'Ваш ответ' });
      await expect(editor).toBeEditable();
      await expect(page.locator('[data-timer]')).toContainText('Осталось');
      await assertFlow(page, { width, height, gutter, short: true });
      await assertInternalScroll(page, page.locator('.assessment-run-history'), editor,
        page.locator('[data-assessment-role]').last(), height);
      expect(state.unexpected).toEqual([]);
    });
  });
}

test('граница 1024 px применяет общий отступ 48 px', async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await accountFixture(page, { role: 'guest' });
  await page.goto(stand.url);
  await expect(emailInput(page)).toBeVisible();
  await assertFlow(page, { width: 1024, height: 768, gutter: 48, short: true });
});

test('поздний релиз обновляет строку один раз и переживает вход, выход и повторный вход', async ({ page }) => {
  const { state } = await accountFixture(page, { role: 'participant', allowPasswordLogin: true });
  state.signedIn = false;
  let releaseVersion;
  const versionGate = new Promise((resolve) => { releaseVersion = resolve; });
  let requests = 0;
  await page.route('**/users/version', async (route) => {
    requests += 1;
    await versionGate;
    await route.fulfill({ json: { version: release } });
  });
  await page.goto(stand.url);
  const email = emailInput(page);
  await email.fill(contact);
  await email.focus();
  await assertRelease(page, yearLine);
  await page.evaluate(() => {
    const node = document.querySelector('.app-footer-meta');
    window.footerUpdates = [];
    new MutationObserver(() => window.footerUpdates.push(node.innerText))
      .observe(node, { childList: true, subtree: true, attributes: true });
  });
  releaseVersion();
  await assertRelease(page);
  await expect(email).toBeFocused();
  await expect(email).toHaveValue(contact);

  const signIn = async () => {
    await email.fill(contact);
    await page.locator('#request-magic-link-button').click();
    await page.locator('#magic-token-input').fill('Synthetic-password-42');
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    await assertRelease(page);
  };
  await signIn();
  await chooseAccountItem(page, 'Выйти');
  await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
  await expect(email).toBeVisible();
  await assertRelease(page);
  await signIn();
  expect(requests).toBe(1);
  expect(await page.evaluate(() => window.footerUpdates)).toEqual([releaseLine]);
  expect(state.unexpected).toEqual([]);
});

for (const [name, status, body] of [
  ['нет значения', 200, {}],
  ['пустое значение', 200, { version: '' }],
  ['ошибка источника', 503, { detail: 'controlled failure' }],
]) {
  test(`вход и кабинет показывают только год · ${name}`, async ({ page }) => {
    const { state } = await accountFixture(page, { role: 'participant', allowPasswordLogin: true });
    state.signedIn = false;
    let requests = 0;
    await page.route('**/users/version', (route) => {
      requests += 1;
      return route.fulfill({ status, json: body });
    });
    const versionResponse = page.waitForResponse('**/users/version');
    await page.goto(stand.url);
    expect((await versionResponse).status()).toBe(status);
    await expect(emailInput(page)).toBeEditable();
    await assertRelease(page, yearLine);
    await emailInput(page).fill(contact);
    await page.locator('#request-magic-link-button').click();
    await page.locator('#magic-token-input').fill('Synthetic-password-42');
    await page.locator('#verify-magic-link-button').click();
    await expect(page.locator('#dashboard-panel')).toBeVisible();
    await assertRelease(page, yearLine);
    expect(requests).toBe(1);
  });
}

test('релиз доступен во время восстановления сессии и остаётся при ошибке', async ({ page }) => {
  let restore;
  const bootGate = new Promise((resolve) => { restore = resolve; });
  await accountFixture(page, { bootGate, restoreFailure: true });
  await page.goto(stand.url);
  await expect(page.locator('#session-restore-title')).toHaveText('Восстанавливаем сессию');
  await assertRelease(page);
  restore();
  await expect(page.locator('#session-restore-title')).toHaveText('Не удалось восстановить сессию');
  await assertRelease(page);
});

async function openFooterDocument(page, name, pathname) {
  const link = footer(page).getByRole('link', { name, exact: true });
  await expect(link).toHaveAttribute('target', '_blank');
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  await expect(link).toHaveCSS('text-decoration-line', 'underline');
  const originUrl = page.url();
  const newTab = page.context().waitForEvent('page');
  await link.click();
  const document = await newTab;
  await expect(document).toHaveURL(stand.url + pathname);
  expect(await document.evaluate(() => window.opener)).toBeNull();
  await document.close();
  await expect(page).toHaveURL(originUrl);
}

test('документы открываются отдельно с защищённым opener и сохраняют ввод', async ({ page, context }) => {
  await accountFixture(page, { role: 'guest' });
  const privacyPath = '/synthetic-privacy-policy';
  await page.route('**/app-config.js', (route) => route.fulfill({
    contentType: 'application/javascript', body: 'window.__APP_CONFIG__ = { privacyPolicyUrl: "' + privacyPath + '" };',
  }));
  await context.route(stand.url + privacyPath, (route) => route.fulfill({
    contentType: 'text/html', body: '<title>Синтетическая политика</title>',
  }));
  const file = await context.request.get(stand.url + consentPath);
  expect(file.status()).toBe(200);
  expect(file.headers()['content-type']).toBe('application/pdf');
  expect((await file.body()).subarray(0, 5).toString()).toBe('%PDF-');
  await page.goto(stand.url);
  const email = emailInput(page);
  await email.fill(contact);

  for (const [name, pathname] of [[privacyName, privacyPath], [consentName, consentPath]]) {
    const link = footer(page).getByRole('link', { name, exact: true });
    await expect(link).toHaveCSS('text-decoration-line', 'underline');
    await expect(link).toHaveCSS('color', 'rgb(70, 69, 84)');
    await link.hover();
    await expect(link).toHaveCSS('color', 'rgb(0, 92, 101)');
    await expect(link).toHaveCSS('text-decoration-line', 'underline');
    await openFooterDocument(page, name, pathname);
    await expect(email).toHaveValue(contact);
  }
  await footer(page).getByRole('link', { name: consentName }).focus();
  await page.keyboard.press('Shift+Tab');
  const privacy = footer(page).getByRole('link', { name: privacyName });
  await expect(privacy).toBeFocused();
  await expect(privacy).toHaveCSS('outline-color', 'rgb(0, 125, 137)');
  await expect(privacy).toHaveCSS('outline-offset', '2px');
});

test('HF-FINAL оба PDF по умолчанию открываются до и после входа и сохраняют состояние', async ({ page }) => {
  const { state } = await accountFixture(page, { allowPasswordLogin: true });
  state.signedIn = false;
  await page.route('**/app-config.js', (route) => route.fulfill({
    contentType: 'application/javascript',
    body: 'window.__APP_CONFIG__ = Object.freeze({ assessmentExternalAnswerTransferEnabled: false });',
  }));
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto(stand.url);
  const email = emailInput(page);
  await email.fill(contact);
  const documents = [[privacyName, defaultPrivacyPath], [consentName, consentPath]];
  const pdfs = [];
  for (const [name, pathname] of documents) {
    const file = await page.request.get(stand.url + pathname);
    expect(file.status()).toBe(200);
    expect(file.headers()['content-type']).toBe('application/pdf');
    const body = await file.body();
    expect(body.subarray(0, 5).toString()).toBe('%PDF-');
    pdfs.push(body);
    await openFooterDocument(page, name, pathname);
    await expect(email).toHaveValue(contact);
  }
  expect(pdfs[0].equals(pdfs[1])).toBe(false);

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('#request-magic-link-button').click();
  await page.locator('#magic-token-input').fill('Synthetic-password-42');
  await page.locator('#verify-magic-link-button').click();
  await page.locator('#assessment-action-button').click();
  const editor = page.getByRole('textbox', { name: 'Ваш ответ' });
  await editor.fill(answer);
  const timer = page.locator('[data-timer]');
  await expect(timer).toContainText('Осталось 4 мин.');
  state.remainingSeconds = 179;
  for (const [name, pathname] of documents) {
    await openFooterDocument(page, name, pathname);
    await expect(editor).toHaveValue(answer);
  }
  await expect(timer).toContainText('Осталось 3 мин.');
  expect(state.unexpected).toEqual([]);
});

for (const [label, privacyPolicyUrl] of [
  ['пустой адрес', ''],
  ['адрес без HTTP', 'mailto:policy@example.test'],
  ['адрес без явной схемы', '//example.test/policy.pdf'],
  ['некорректный адрес', 'https://'],
]) {
  test(`HF-FINAL политика остаётся подписью · ${label}`, async ({ page }) => {
    await accountFixture(page, { role: 'guest' });
    await page.route('**/app-config.js', (route) => route.fulfill({
      contentType: 'application/javascript',
      body: 'window.__APP_CONFIG__ = ' + JSON.stringify({ privacyPolicyUrl }),
    }));
    await page.goto(stand.url);
    await expect(emailInput(page)).toBeVisible();
    const policy = footer(page).locator('[data-footer-document="privacy"]');
    await expect(policy).toHaveText(privacyName);
    expect(await policy.getAttribute('href')).toBeNull();
    await expect(footer(page).getByRole('link', { name: privacyName })).toHaveCount(0);
    await expect(footer(page).getByRole('link', { name: consentName })).toHaveAttribute('href', consentPath);
  });
}

test.describe('HF-02 малая высота при касании', () => {
  test.use({ viewport: { width: 360, height: 800 }, hasTouch: true });

  test('знакомство сохраняет последнее сообщение, ввод и отправку', async ({ page }) => {
    await openAcquaintance(page);
    const editor = page.locator('.onboarding-answer');
    await editor.tap();
    await editor.fill(answer);
    await page.setViewportSize({ width: 360, height: 350 });
    await assertReachable(page.locator('#onboarding-title'));
    await assertReachable(editor);
    const send = page.locator('.onboarding-composer').getByRole('button', { name: 'Отправить' });
    await expect(send).toBeEnabled();
    await assertReachable(send);
    await assertReachable(footer(page).getByRole('link', { name: consentName }));
    await expect(footer(page)).toBeInViewport({ ratio: 1 });
    await expect(editor).toHaveValue(answer);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360);
  });

  for (const [name, data, last] of [
    ['диалог', { history: turns }, '[data-assessment-role]'],
    ['письменная ситуация', { writtenMaterials }, '.assessment-reply-to'],
  ]) {
    test(`оценка · ${name} сохраняет таймер, последнее сообщение, ввод и отправку`, async ({ page }) => {
      await accountFixture(page, data);
      await showRun(page);
      const editor = page.getByRole('textbox', { name: 'Ваш ответ' });
      await expect(editor).toBeEditable();
      await assertInternalScroll(page, page.locator('.assessment-run-history'), editor, page.locator(last).last(), 800);
      await editor.tap();
      await editor.fill(answer);
      await page.setViewportSize({ width: 360, height: 350 });
      await assertReachable(page.locator('[data-timer]'));
      await assertReachable(page.locator(last).last());
      await assertReachable(editor);
      const finish = page.getByRole('button', { name: 'Сдать итог ситуации' });
      await expect(finish).toBeEnabled();
      await assertReachable(finish);
      if (data.history) {
        const send = page.getByRole('button', { name: 'Отправить', exact: true });
        await expect(send).toBeEnabled();
        await assertReachable(send);
      }
      await assertReachable(footer(page).getByRole('link', { name: consentName }));
      await expect(footer(page)).toBeInViewport({ ratio: 1 });
      await expect(editor).toHaveValue(answer);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360);
    });
  }
});
