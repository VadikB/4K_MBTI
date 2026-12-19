export const accountMenuButton = (page) => page.getByRole('button', { name: 'Меню пользователя', exact: true });

export const accountMenuItem = (page, name) =>
  page.locator('#app-account-menu').getByRole('button', { name, exact: true });

export const chooseAccountItem = async (page, name) => {
  const trigger = accountMenuButton(page);
  if (await trigger.getAttribute('aria-expanded') !== 'true') await trigger.click();
  await accountMenuItem(page, name).click();
};

export const returnToAssessments = async (page, role = 'participant') => {
  await chooseAccountItem(page, role === 'admin' ? 'Моя оценка' : 'Мои оценки');
  const prompt = page.getByRole('dialog', { name: 'Покинуть ситуацию?' });
  await Promise.race([
    prompt.waitFor({ state: 'visible' }),
    page.locator('#dashboard-panel').waitFor({ state: 'visible' }),
  ]);
  if (await prompt.isVisible()) await prompt.getByRole('button', { name: 'Покинуть ситуацию' }).click();
};
