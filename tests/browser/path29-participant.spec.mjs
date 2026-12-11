// Task 03 entry boundary. Opening and completing Cases belongs to task 04.
import { test, expect, owner, endpoint } from './fixtures/assessment-stand.mjs';

test('Assessment browser entry exposes its assignment before Case execution', async ({ context, page, stand }) => {
  await owner(context, stand);
  await page.goto(stand.url, { waitUntil: 'domcontentloaded' });
  const value = await page.evaluate(async url => {
    const response = await fetch(url, { credentials: 'same-origin' });
    return { status: response.status, assessment: await response.json() };
  }, endpoint(stand) + '/assessment');
  expect(value.status).toBe(200);
  expect(value.assessment).toMatchObject({ assignment_id: stand.assignment_id,
    status: 'awaiting_profile', position: 0, elapsed_seconds: 0 });
  expect(value.assessment).not.toHaveProperty('execution_envelope');
  expect(value.assessment).not.toHaveProperty('route');
});
