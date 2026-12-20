import { chromium, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';

const { port, access, participant, assessment, assignment, final, hidden, publication } = JSON.parse(readFileSync(0, 'utf8'));
const base = `http://127.0.0.1:${port}`;
const runtime = `/users/assessment/${assessment}/runtime`;
const statusPath = `/users/assessment/m8/assessments/${assessment}/status`;

function read(page, path) {
  return page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.origin === base && url.pathname === path && response.request().method() === 'GET';
  }).then(response => {
    expect(response.status()).toBe(200);
    return response.json();
  });
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ locale: 'ru-RU', viewport: { width: 360, height: 800 } });
  page.setDefaultTimeout(12000);
  const writes = [];
  await page.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== base) return route.abort();
    if (request.method() !== 'GET') {
      writes.push(request.method());
      return route.abort();
    }
    return route.continue({ headers: { ...request.headers(), 'X-Test-Browser-Access': access } });
  });

  const [shell] = await Promise.all([
    read(page, '/users/session/restore'),
    page.goto(base + '/?screen=dashboard'),
  ]);
  expect(shell.authenticated).toBe(true);
  expect(String(shell.user.id)).toBe(String(participant));
  await expect(page.locator('#dashboard-panel')).toBeVisible();

  const panel = page.locator('#assessment-run-panel');
  const outcome = panel.locator('[data-written-outcome]');
  const reportButton = outcome.getByRole('button', { name: 'Открыть отчёт', exact: true });
  const checkFinal = async (navigate) => {
    const [view, status] = await Promise.all([read(page, runtime), read(page, statusPath), navigate()]);
    expect(view.assessment_id).toBe(assessment);
    expect(String(view.assignment_id)).toBe(String(assignment));
    expect(status.assessment_id).toBe(assessment);
    expect(status.collection_status).toBe('collection_closed');
    expect(view.current_situation).toBeNull();
    expect(view.allowed_actions).toEqual([]);
    expect(view.final_situation).toEqual(final);
    const wire = JSON.stringify(view);
    expect(hidden.some(value => wire.includes(value))).toBe(false);

    await expect(panel).toBeVisible();
    const timeline = panel.locator('[data-written-final-timeline]');
    await expect(timeline).toHaveAttribute('data-situation-id', final.situation_id);
    const fragments = final.presentation.fragments;
    await expect(timeline.locator('[data-assessment-material]')).toHaveCount(fragments.length);
    await expect(timeline.locator('[data-written-kind="assignment"]')).toBeVisible();
    for (const fragment of fragments) {
      const source = final.materials[fragment.material_index].text;
      const range = fragment.kind === 'message' ? fragment.body_range : fragment.range;
      const body = timeline.locator(`[data-written-id=${JSON.stringify(fragment.id)}] .assessment-written-text`);
      expect(await body.textContent()).toBe(source.slice(...range));
    }
    const reply = timeline.locator('[data-written-final-reply] p');
    await expect(reply).toHaveCount(1);
    await expect(reply).toBeInViewport();
    expect(await reply.textContent()).toBe(final.accepted_reply);
    const text = await panel.textContent();
    expect(hidden.some(value => text.includes(value))).toBe(false);
    await expect(panel.locator('textarea, [data-timer], [data-command]:visible, [data-retry-delivery]:visible')).toHaveCount(0);
    expect(new URL(page.url()).searchParams.get('assessment_id')).toBe(assessment);
    if (!publication) {
      expect(status.report_id).toBeNull();
      await expect(outcome.getByRole('heading', { name: 'Оценка завершена' })).toBeVisible();
      await expect(reportButton).toHaveCount(0);
      return;
    }
    expect(status.report_id).toBe(publication.id);
    expect(status.results_revision_id).toBe(publication.results_revision_id);
    if (publication.latest_results_revision_id) {
      expect(status.latest_results_revision_id).toBe(publication.latest_results_revision_id);
      expect(status.latest_results_revision_id).not.toBe(status.results_revision_id);
    }
    expect(status.result_summary.program_coverage).toBe('partial');
    await expect(outcome).toContainText('По части навыков данные неполные.');
    await expect(reportButton).toBeVisible();
  };

  await checkFinal(() => page.goto(`${base}/?screen=processing&assessment_id=${assessment}`));
  await checkFinal(() => page.reload());

  if (publication) {
    const [report] = await Promise.all([
      read(page, `/users/assessment/m8/reports/${publication.id}`),
      reportButton.click(),
    ]);
    await expect(page.locator('#m8-report-metadata')).toBeVisible();
    expect(report.assessment_id).toBe(assessment);
    expect(String(report.owner_user_id)).toBe(String(participant));
    expect(report.id).toBe(publication.id);
    expect(report.results_revision_id).toBe(publication.results_revision_id);
    expect(new URL(page.url()).searchParams.get('report_id')).toBe(publication.id);
  }
  expect(writes).toEqual([]);
  console.log(JSON.stringify({
    chromium: true, same_assessment: true, same_assignment: true, same_owner: true,
    fresh_entry: true, reload: true, exact_final_materials: true, exact_accepted_reply: true, future_and_draft_hidden: true,
    premature_report_hidden: !publication, published_report_opened: Boolean(publication), browser_writes: writes.length,
    published_while_newer_pending: Boolean(publication?.latest_results_revision_id),
  }));
} finally {
  await browser.close();
}
