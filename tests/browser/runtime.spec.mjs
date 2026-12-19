import { test, expect, owner, endpoint, confirm } from './fixtures/assessment-stand.mjs';

test('Assessment awaits M4 and rejects preparation before confirmation', async ({ context, stand }) => {
  await owner(context, stand);
  const response = await context.request.get(endpoint(stand) + '/assessment');
  expect(response.status()).toBe(200);
  expect(await response.json()).toMatchObject({ status: 'awaiting_profile', position: 0, elapsed_seconds: 0 });
  expect((await context.request.post(endpoint(stand) + '/prepare')).status()).toBe(409);
});

test('M4 confirmation freezes the eight written situations on the synthetic stand', async ({ context, stand }) => {
  await owner(context, stand);
  await confirm(context.request, stand);
  const response = await context.request.post(endpoint(stand) + '/prepare');
  expect(response.status()).toBe(200);
  expect(stand.route).toHaveLength(8);
  expect(stand.route.at(-1).id).toBe('CASE.SPEC.09');
  expect(await response.json()).toMatchObject({ status: 'planned', route: stand.route,
    program: { code: 'specialist_pilot', version: '2.4' }, execution_contract: 'one_reply_v1',
    timing: { time_budget_seconds: 7200, calendar_window_seconds: 259200 } });
});

test('Assessment reentry returns the same saved identity and route', async ({ context, stand }) => {
  await owner(context, stand);
  await confirm(context.request, stand);
  const saved = await (await context.request.post(endpoint(stand) + '/prepare')).json();
  expect(await (await context.request.post(endpoint(stand) + '/prepare')).json()).toEqual(saved);
  expect(await (await context.request.get(endpoint(stand) + '/assessment')).json()).toEqual(saved);
  expect(JSON.stringify(saved)).not.toContain('profile_fit');
  expect(JSON.stringify(saved)).not.toContain('execution_envelope');
});

test('Assessment ownership and removed Cycle execution endpoints stay closed', async ({ context, stand }) => {
  await owner(context, stand);
  expect((await context.request.post(stand.url + '/users/assessment/cycles/prepare', { data: { idempotency_key: 'retired' } })).status()).toBe(404);
  await context.addCookies([{ name: stand.cookie_name, value: stand.foreign_token, url: stand.url }]);
  expect((await context.request.get(endpoint(stand) + '/assessment')).status()).toBe(404);
  expect((await context.request.post(endpoint(stand) + '/prepare')).status()).toBe(404);
});
