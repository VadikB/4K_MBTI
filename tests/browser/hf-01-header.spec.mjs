import { expect, test } from '@playwright/test';
import { accountFixture, assessmentId, organizationName, savedAnswer, serveHeaderFixture } from './fixtures/hf-01-app.mjs';
import { onboardingScopeKey } from '../../web/js/onboarding-flow.js';

let stand;
test.beforeAll(async () => { stand = await serveHeaderFixture(); });
test.afterAll(async () => { await stand?.close(); });

const participantItems = ['Личный кабинет', 'Мои оценки', 'Как это работает', 'Выйти'];
const adminItems = ['Личный кабинет', 'Управление', 'Моя оценка', 'Выйти'];
const header = (page) => page.locator('[data-app-header]');
const avatar = (page) => page.getByRole('button', { name: 'Меню пользователя', exact: true });
const menu = (page) => page.locator('#app-account-menu');
const item = (page, name) => menu(page).getByRole('button', { name, exact: true });
const panel = (page, name) => page.locator('#' + name + '-panel');
const openMenu = async (page, entries) => {
  await avatar(page).click();
  await expect(avatar(page)).toHaveAttribute('aria-expanded', 'true');
  if (entries) await expect(menu(page).getByRole('button')).toHaveText(entries);
};
const select = async (page, name) => { await openMenu(page); await item(page, name).click(); };
const logOut = async (page) => {
  await select(page, 'Выйти');
  const confirmation = page.getByRole('dialog', { name: 'Выйти из кабинета?' });
  if (await confirmation.isVisible()) await confirmation.getByRole('button', { name: 'Выйти' }).click();
  await expect(panel(page, 'auth')).toBeVisible();
  await expect(avatar(page)).toBeHidden();
};

const assertHeader = async (page, { width, gutter, signedIn }) => {
  await expect(header(page)).toHaveCount(1);
  await expect(header(page)).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await expect(header(page)).toHaveCSS('border-bottom-color', 'rgb(214, 226, 229)');
  await expect(header(page)).toHaveCSS('box-shadow', 'none');
  expect(await header(page).boundingBox()).toEqual({ x: 0, y: 0, width, height: 72 });
  const brand = header(page).getByText('4К Ассистент', { exact: true });
  expect((await brand.boundingBox()).x).toBe(gutter);
  await expect(brand).toHaveCSS('font-family', /Onest/);
  await expect(brand).toHaveCSS('font-size', '20px');
  await expect(brand).toHaveCSS('line-height', '28px');
  await expect(brand).toHaveCSS('font-weight', '700');
  await expect(header(page).getByRole('link')).toHaveCount(0);
  if (signedIn) {
    const box = await avatar(page).boundingBox();
    expect(box.width).toBe(40);
    expect(box.height).toBe(40);
    expect(box.x + box.width).toBe(width - gutter);
  } else {
    await expect(header(page).getByRole('button')).toHaveCount(0);
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
};

for (const [width, height, gutter] of [[1440, 900, 48], [1280, 720, 48], [768, 1024, 24], [360, 800, 16]]) {
  test(`HF-01 geometry ${width} × ${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const account = await accountFixture(page, { role: 'admin', assigned: false });
    account.state.signedIn = false;
    await page.goto(stand.url);
    await expect(panel(page, 'auth')).toBeVisible();
    await assertHeader(page, { width, gutter, signedIn: false });

    account.state.signedIn = true;
    await page.reload();
    const management = panel(page, 'admin-organizations');
    await expect(management.locator('[data-admin-view="people"]:visible')).toBeVisible();
    await assertHeader(page, { width, gutter, signedIn: true });
    await expect(avatar(page)).toHaveCSS('background-color', 'rgb(179, 235, 239)');
    await avatar(page).hover();
    await expect(avatar(page)).toHaveCSS('background-color', 'rgb(157, 225, 230)');
    const pageScroll = await page.evaluate(() => ({ y: scrollY, height: document.documentElement.scrollHeight }));
    await openMenu(page, adminItems);
    const popup = await menu(page).boundingBox();
    const trigger = await avatar(page).boundingBox();
    expect(popup.width).toBe(260);
    expect(popup.x + popup.width).toBe(trigger.x + trigger.width);
    expect(popup.y - trigger.y - trigger.height).toBe(8);
    expect(await page.evaluate(() => ({ y: scrollY, height: document.documentElement.scrollHeight }))).toEqual(pageScroll);
    await item(page, 'Моя оценка').click();
    await expect(panel(page, 'admin-assessment-empty')).toBeVisible();
    await assertHeader(page, { width, gutter, signedIn: true });
    await select(page, 'Управление');
    await expect(management.locator('[data-admin-view="people"]:visible')).toBeVisible();
    await page.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
    await expect(header(page)).not.toBeInViewport();
    expect(account.state.calls.some(({ method }) => method !== 'GET')).toBe(false);
    expect(account.state.unexpected).toEqual([]);
  });

  test(`HF-01 chat headers and document flow ${width} × ${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const account = await accountFixture(page);
    await page.goto(stand.url);
    await expect(panel(page, 'dashboard')).toBeVisible();
    await select(page, 'Как это работает');
    await expect(page.locator('#onboarding-messages')).toContainText(savedAnswer);
    await assertHeader(page, { width, gutter, signedIn: true });
    const historyViewport = page.locator('#onboarding-history');
    await historyViewport.evaluate((node) => { node.scrollTop = node.scrollHeight; });
    expect(await page.evaluate(() => scrollY)).toBe(0);
    await page.goto(stand.url + '/?screen=assessment-run&assessment_id=' + assessmentId);
    const runtime = panel(page, 'assessment-run');
    await expect(runtime.getByRole('textbox', { name: 'Ваш ответ' })).toBeVisible();
    await assertHeader(page, { width, gutter, signedIn: true });
    expect(await runtime.locator('[data-timer]').innerText()).toContain('Осталось');
    if (width === 360) {
      await page.setViewportSize({ width, height: 360 });
      const answer = runtime.getByRole('textbox', { name: 'Ваш ответ' });
      await answer.focus();
      await answer.scrollIntoViewIfNeeded();
      await expect(answer).toBeInViewport();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    }
    expect(account.state.unexpected).toEqual([]);
  });
}

test('HF-01 login, session loading and errors show a static logo', async ({ page }) => {
  let release;
  const bootGate = new Promise((resolve) => { release = resolve; });
  await accountFixture(page, { role: 'guest', bootGate });
  await page.goto(stand.url);
  await expect(panel(page, 'session-restore')).toBeVisible();
  await expect(avatar(page)).toBeHidden();
  release();
  await expect(panel(page, 'auth')).toBeVisible();
  const brand = header(page).getByText('4К Ассистент', { exact: true });
  const address = page.url();
  await brand.click();
  await expect(page).toHaveURL(address);
  expect(await brand.evaluate((node) => node.tabIndex)).toBe(-1);
  await page.keyboard.press('Tab');
  await expect(brand).not.toBeFocused();
  await page.locator('#email-input').fill('account@example.test');
  await page.locator('#request-magic-link-button').click();
  await page.locator('#magic-token-input').fill('synthetic-password');
  await page.locator('#verify-magic-link-button').click();
  await expect(page.locator('#auth-error')).toBeVisible();
  await expect(header(page)).toContainText('4К Ассистент');
  await expect(avatar(page)).toBeHidden();
});

test('HF-01 session restore failure has the same header as login', async ({ page }) => {
  await accountFixture(page, { restoreFailure: true });
  await page.goto(stand.url);
  await expect(page.locator('#session-restore-title')).toHaveText('Не удалось восстановить сессию');
  await expect(header(page)).toBeVisible();
  await expect(avatar(page)).toBeHidden();
});

for (const assigned of [false, true]) {
  test(`HF-01 organization admin preserves role and lands on the list, assigned=${assigned}`, async ({ page }) => {
    const account = await accountFixture(page, { role: 'admin', assigned, resume: assigned });
    await page.goto(stand.url);
    const management = panel(page, 'admin-organizations');
    await expect(management.locator('[data-admin-view="people"]:visible')).toBeVisible();
    await management.getByRole('button', { name: 'Данные организации', exact: true }).click();
    await select(page, 'Управление');
    await expect(management.locator('[data-admin-view="people"]:visible')).toBeVisible();
    await select(page, 'Моя оценка');
    const own = panel(page, assigned ? 'dashboard' : 'admin-assessment-empty');
    await expect(own).toBeVisible();
    await expect(avatar(page)).toHaveText('РТ');
    await openMenu(page, adminItems);
    await expect(item(page, 'Моя оценка')).toHaveAttribute('aria-current', 'page');
    await expect(menu(page)).toContainText(organizationName);
    const ownAddress = page.url();
    const historySize = await page.evaluate(() => history.length);
    const reads = account.state.calls.length;
    await item(page, 'Моя оценка').click();
    await expect(menu(page)).toBeHidden();
    expect(page.url()).toBe(ownAddress);
    expect(await page.evaluate(() => history.length)).toBe(historySize);
    expect(account.state.calls.length).toBe(reads);
    await page.reload();
    await expect(own).toBeVisible();
    await openMenu(page, adminItems);
    await expect(menu(page)).toContainText(organizationName);
    await item(page, 'Управление').click();
    await expect(management.locator('[data-admin-view="people"]:visible')).toBeVisible();
    await page.goBack();
    await expect(own).toBeVisible();
    await page.evaluate(() => localStorage.clear());
    await page.goto(stand.url + '/?screen=' + (assigned ? 'dashboard' : 'admin-assessment-empty'));
    await expect(own).toBeVisible();
    await openMenu(page, adminItems);
    await expect(item(page, 'Моя оценка')).toHaveAttribute('aria-current', 'page');
    await item(page, 'Управление').click();
    await expect(management.locator('[data-admin-view="people"]:visible')).toBeVisible();
    expect(account.state.calls.filter(({ method, pathname }) => method !== 'GET' || pathname.includes('/runtime'))).toEqual([]);
    expect(account.state.unexpected).toEqual([]);
    await logOut(page);
  });
}

test('HF-01 participant can read saved acquaintance and open the existing profile', async ({ page }) => {
  const account = await accountFixture(page);
  await page.goto(stand.url + '/?screen=admin-organizations');
  await expect(panel(page, 'dashboard')).toBeVisible();
  await expect(panel(page, 'admin-organizations')).toBeHidden();
  const draftKey = 'agent4k.onboardingDraft:' + onboardingScopeKey(account.user.id, account.acquaintance);
  const earlierDraft = JSON.stringify({ answer_1: 'Предыдущий локальный черновик' });
  await page.evaluate(([key, draft]) => sessionStorage.setItem(key, draft), [draftKey, earlierDraft]);
  await openMenu(page, participantItems);
  await expect(item(page, 'Мои оценки')).toHaveAttribute('aria-current', 'page');
  await item(page, 'Как это работает').click();
  await expect(panel(page, 'onboarding')).toBeVisible();
  await expect(page.locator('#onboarding-messages')).toContainText(savedAnswer);
  await expect(page.locator('#onboarding-title')).toHaveText('Знакомство завершено');
  await expect(page.locator('#onboarding-next')).toBeHidden();
  await expect(page.locator('.onboarding-answer')).toBeHidden();
  await page.reload();
  await expect(page.locator('#onboarding-messages')).toContainText(savedAnswer);
  expect(await page.evaluate((key) => sessionStorage.getItem(key), draftKey)).toBe(earlierDraft);
  await select(page, 'Личный кабинет');
  await expect(page.locator('#profile-name')).toHaveText(account.user.full_name);
  await page.goBack();
  await expect(page.locator('#onboarding-messages')).toContainText(savedAnswer);
  await select(page, 'Мои оценки');
  await expect(panel(page, 'dashboard')).toBeVisible();
  expect(account.state.calls.filter(({ method, pathname }) => method !== 'GET' || pathname.startsWith('/users/admin/'))).toEqual([]);
  expect(account.state.unexpected).toEqual([]);
  await logOut(page);
});

test('HF-01 participant resumes incomplete acquaintance without saving on menu entry', async ({ page }) => {
  const account = await accountFixture(page, { incomplete: true });
  await page.goto(stand.url);
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await select(page, 'Мои оценки');
  await expect(panel(page, 'dashboard')).toBeVisible();
  await select(page, 'Как это работает');
  await expect(page.locator('#onboarding-title')).toHaveText('Всё верно?');
  await expect(page.locator('#feature-list')).toContainText(savedAnswer);
  expect(account.state.calls.filter(({ method }) => method !== 'GET')).toEqual([]);
});

test('HF-FINAL participant without an assignment sees help only from the menu', async ({ page }) => {
  const { state, acquaintance } = await accountFixture(page, { assigned: false });
  await page.goto(stand.url);
  await expect(panel(page, 'auth-complete')).toContainText('Оценка пока не назначена');
  await expect(page.locator('#onboarding-title')).toBeHidden();

  let releaseRead;
  const readGate = new Promise((resolve) => { releaseRead = resolve; });
  await page.route('**/users/8/acquaintance', async (route) => {
    await readGate;
    await route.fulfill({ json: acquaintance });
  });
  const previousDraft = 'agent4k.onboardingDraft:previous-assignment';
  await page.evaluate((key) => sessionStorage.setItem(key, 'Сохранённый черновик'), previousDraft);
  await select(page, 'Как это работает');
  await expect(page.locator('#onboarding-title')).toHaveText('Загружаем знакомство');
  await expect(page.getByRole('button', { name: 'К моим оценкам' })).toBeHidden();
  releaseRead();
  await expect(page.locator('#onboarding-title')).toHaveText('Как это работает');
  await expect(page.locator('#onboarding-description')).toContainText('Когда вам назначат оценку');
  await expect(page.locator('#feature-list')).toContainText('вести диалог или подготовить письменный ответ');
  await expect(page.locator('.onboarding-answer')).toBeHidden();
  await page.reload();
  await expect(page.locator('#onboarding-title')).toHaveText('Как это работает');
  await page.getByRole('button', { name: 'К моим оценкам', exact: true }).click();
  await expect(panel(page, 'dashboard')).toContainText('Пока нет назначенных оценок');
  expect(await page.evaluate((key) => sessionStorage.getItem(key), previousDraft)).toBe('Сохранённый черновик');
  expect(state.calls.filter(({ method }) => method !== 'GET')).toEqual([]);
  expect(state.unexpected).toEqual([]);
});

for (const [label, response, heading] of [
  ['ошибка чтения', { status: 503, json: { detail: 'Временно недоступно' } }, 'Не удалось загрузить знакомство'],
  ['подготовка данных назначения', { json: { readiness: {
    status: 'waiting_for_organization', reason: 'confirmed_questionnaire',
  }, assignment_id: 91, mandatory_complete: false } }, 'Анкета назначения пока не подтверждена'],
]) {
  test(`HF-FINAL меню знакомства сохраняет отдельное состояние · ${label}`, async ({ page }) => {
    const { state } = await accountFixture(page);
    await page.route('**/users/8/acquaintance', (route) => route.fulfill(response));
    await page.goto(stand.url);
    await expect(panel(page, 'dashboard')).toBeVisible();
    await select(page, 'Как это работает');
    await expect(page.getByRole('heading', { name: heading })).toBeVisible();
    await expect(page.getByRole('button', { name: 'К моим оценкам' })).toBeHidden();
    expect(state.calls.filter(({ method }) => method !== 'GET')).toEqual([]);
    expect(state.unexpected).toEqual([]);
  });
}

test('HF-FINAL reads organization once after bootstrap and discards a late response after account switch', async ({ page }) => {
  const account = await accountFixture(page);
  const oldOrganization = menu(page).locator('[data-account-field="organization"]');
  await page.goto(stand.url);
  await expect(panel(page, 'dashboard')).toBeVisible();
  const restoresBeforeMenu = account.state.calls.filter(({ pathname }) => pathname === '/users/session/restore').length;
  for (let count = 0; count < 2; count += 1) {
    await openMenu(page, participantItems);
    await expect(oldOrganization).toHaveText(organizationName);
    await page.keyboard.press('Escape');
  }
  expect(account.state.calls.filter(({ pathname }) => pathname === '/users/session/restore')).toHaveLength(restoresBeforeMenu);

  let releaseOld;
  const oldResponse = new Promise((resolve) => { releaseOld = resolve; });
  const restoreUrl = '**/users/session/restore';
  let organizationReads = 0;
  await page.route(restoreUrl, async (route) => {
    organizationReads += 1;
    await oldResponse;
    await route.fulfill({ json: { authenticated: true, user: account.user, is_admin: false,
      organization: { organization_name: organizationName } } });
  });
  await page.reload();
  await expect(panel(page, 'dashboard')).toBeVisible();
  await expect.poll(() => account.state.calls.some(({ pathname }) => pathname === '/users/8/session-bootstrap')).toBe(true);
  expect(organizationReads).toBe(0);
  const requested = page.waitForRequest(restoreUrl);
  await openMenu(page, participantItems);
  await requested;
  await expect(oldOrganization).toBeHidden();
  await page.keyboard.press('Escape');
  await openMenu(page, participantItems);
  expect(organizationReads).toBe(1);

  await item(page, 'Выйти').click();
  await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
  await expect(panel(page, 'auth')).toBeVisible();
  await expect(oldOrganization).toHaveText('');
  const next = { id: 19, email: 'next-account@example.test', full_name: 'Новый оператор' };
  await page.route('**/users/auth/email/request-link', (route) => route.fulfill({ json: { email: next.email, auth_mode: 'password' } }));
  await page.route('**/users/auth/email/password-login', (route) => {
    account.state.signedIn = true;
    return route.fulfill({ json: { exists: true, user: next, dashboard: account.dashboard, is_admin: true,
      admin_dashboard: { is_superadmin: true, metrics: [] },
      organization: { organization_id: 4, organization_name: 'Другая организация' } } });
  });
  await page.route('**/users/admin/organizations', (route) => route.fulfill({ json: { items: [], is_superadmin: true } }));
  await page.route('**/users/admin/support/preparation', (route) => route.fulfill({ json: { items: [], checks: [] } }));
  await page.locator('#email-input').fill(next.email);
  await page.locator('#request-magic-link-button').click();
  await page.locator('#magic-token-input').fill('Synthetic-password-42');
  await page.locator('#verify-magic-link-button').click();
  await expect(panel(page, 'admin-organizations')).toBeVisible();
  const newItems = ['Личный кабинет', 'Выйти'];
  await openMenu(page, newItems);
  const late = page.waitForResponse(restoreUrl);
  releaseOld();
  await (await late).finished();
  // Process the buffered JSON body before checking the new account again.
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.keyboard.press('Escape');
  await openMenu(page, newItems);
  await expect(menu(page).locator('[data-account-field="name"]')).toHaveText(next.full_name);
  await expect(menu(page).locator('[data-account-field="email"]')).toHaveText(next.email);
  await expect(oldOrganization).toHaveText('Другая организация');
  expect(organizationReads).toBe(1);
  expect(account.state.unexpected).toEqual([]);
});

test('HF-01 menu keyboard, mouse, touch and scrolling with long account fields', async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 360, height: 265 }, hasTouch: true });
  try {
    const page = await context.newPage();
    const long = 'ОченьДлинноеЗначениеДляПроверкиПереноса'.repeat(4);
    await accountFixture(page, { user: { full_name: 'Марина', email: long + '@example.test' },
      organization: { organization_name: long } });
    await page.goto(stand.url);
    await expect(panel(page, 'dashboard')).toBeVisible();
    const accountButton = avatar(page);
    await expect(accountButton).toHaveText('М');
    await accountButton.focus();
    await page.keyboard.press('Enter');
    await expect(menu(page)).toBeVisible();
    await page.keyboard.press('Tab');
    await expect(item(page, 'Личный кабинет')).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(accountButton).toBeFocused();
    await expect(accountButton).toHaveAttribute('aria-expanded', 'false');
    await expect(accountButton).toHaveCSS('outline-width', '2px');
    await page.keyboard.press('Space');
    await expect(menu(page)).toBeVisible();
    await expect(accountButton).toHaveCSS('box-shadow', 'rgb(0, 125, 137) 0px 0px 0px 2px inset');
    await accountButton.tap();
    await expect(menu(page)).toBeHidden();
    await accountButton.tap();
    await expect(menu(page).getByRole('button')).toHaveText(participantItems);
    expect(await menu(page).evaluate((node) => node.scrollHeight > node.clientHeight && node.scrollWidth === node.clientWidth)).toBe(true);
    await item(page, 'Выйти').scrollIntoViewIfNeeded();
    await expect(item(page, 'Выйти')).toBeInViewport();
    expect(await page.evaluate(() => scrollY)).toBe(0);
    await header(page).getByText('4К Ассистент').click();
    await expect(menu(page)).toBeHidden();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360);
  } finally { await context.close(); }
});

test('HF-01 unconfirmed role exposes only sign-out and empty identity has an icon', async ({ page }) => {
  await accountFixture(page, { role: 'unknown', user: { full_name: '', email: '' }, organization: { organization_name: '' } });
  await page.goto(stand.url);
  await expect(panel(page, 'dashboard')).toBeVisible();
  await expect(avatar(page).locator('.app-header-avatar-icon')).toBeVisible();
  await openMenu(page, ['Выйти']);
  await expect(menu(page).locator('.app-header-identity')).toBeHidden();
});

test('HF-01 active situation retains draft and time, and uses the navigation guard', async ({ page }) => {
  const account = await accountFixture(page);
  account.state.declineDraft = true;
  await page.goto(stand.url + '/?screen=assessment-run&assessment_id=' + assessmentId);
  const run = panel(page, 'assessment-run');
  const answer = run.getByRole('textbox', { name: 'Ваш ответ' });
  await answer.fill('Черновик для проверки перехода');
  await expect(run.getByRole('status')).toContainText('Черновик пока не сохранён');
  const address = page.url();
  const before = await page.evaluate(() => ({ length: history.length, y: scrollY,
    draft: Object.entries(sessionStorage).filter(([key]) => key.startsWith('agent4k.assessmentRunDraft:')) }));
  const writes = account.state.calls.filter(({ method }) => method !== 'GET').length;
  await openMenu(page, participantItems);
  account.state.remainingSeconds = 179;
  await expect(run.locator('[data-timer]')).toContainText('Осталось 3 мин.');
  await page.keyboard.press('Escape');
  await expect(answer).toHaveValue('Черновик для проверки перехода');
  await expect(run).toContainText('Сохранённый ход оценки');
  expect(page.url()).toBe(address);
  expect(await page.evaluate(() => ({ length: history.length, y: scrollY,
    draft: Object.entries(sessionStorage).filter(([key]) => key.startsWith('agent4k.assessmentRunDraft:')) }))).toEqual(before);
  expect(account.state.calls.filter(({ method }) => method !== 'GET').length).toBe(writes);
  await select(page, 'Мои оценки');
  const dialog = page.getByRole('dialog', { name: 'Покинуть ситуацию?' });
  await expect(dialog).toContainText('Сервер ещё не подтвердил');
  await dialog.getByRole('button', { name: 'Остаться' }).click();
  await expect(answer).toHaveValue('Черновик для проверки перехода');
  await select(page, 'Мои оценки');
  await dialog.getByRole('button', { name: 'Покинуть ситуацию' }).click();
  await expect(panel(page, 'dashboard')).toBeVisible();
  await expect(run).toBeHidden();
  await page.goBack();
  await expect(answer).toHaveValue('Черновик для проверки перехода');
  expect(account.state.unexpected).toEqual([]);
});

test('HF-01 superadmin keeps platform navigation and has no assessment menu', async ({ page }) => {
  const account = await accountFixture(page, { role: 'superadmin' });
  await page.goto(stand.url + '/?screen=dashboard');
  const nav = page.getByRole('navigation', { name: 'Разделы управления платформой' });
  await expect(nav.getByRole('link')).toHaveText(['Организации', 'Проблемы', 'Проверки']);
  await openMenu(page, ['Личный кабинет', 'Выйти']);
  await page.keyboard.press('Escape');
  await nav.getByRole('link', { name: 'Проблемы' }).click();
  await expect(page).toHaveURL(/screen=admin-platform-problems/);
  await expect(page.locator('#platform-problems')).toBeVisible();
  await nav.getByRole('link', { name: 'Проверки' }).click();
  await expect(page.locator('#platform-checks')).toBeVisible();
  await select(page, 'Личный кабинет');
  await expect(page.locator('#profile-name')).toHaveText(account.user.full_name);
  await logOut(page);
});
