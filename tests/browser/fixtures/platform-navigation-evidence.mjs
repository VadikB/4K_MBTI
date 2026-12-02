import { expect } from '@playwright/test';

export async function observePlatformNavigation(page) {
  const documents = [], sessionReads = [], measurements = [];
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (request.resourceType() === 'document') documents.push(request.url());
    if (path === '/users/session/restore' || path.endsWith('/session-bootstrap')) sessionReads.push(path);
  });
  await page.addInitScript(() => {
    const panelIds = ['session-restore-panel', 'admin-organizations-panel'];
    const transitions = [];
    const hidden = (classes) => (classes || '').split(/\s+/).includes('hidden');
    const observer = new MutationObserver((records) => {
      const byPanel = records.filter(({ target }) => panelIds.includes(target.id));
      for (const [index, { target, oldValue }] of byPanel.entries()) {
        // The next oldValue also captures changes undone before the callback.
        const next = byPanel.slice(index + 1).find((record) => record.target === target);
        const after = hidden(next ? next.oldValue : target.className);
        if (hidden(oldValue) !== after) transitions.push({ panel: target.id, visible: !after });
      }
    });
    observer.observe(document, { subtree: true, attributes: true, attributeFilter: ['class'], attributeOldValue: true });
    window.platformNavEvidence = { documentId: Math.random(), transitions };
  });
  const snapshot = () => page.evaluate(() => ({
    ...window.platformNavEvidence, url: location.href, length: history.length, width: innerWidth,
    elapsedMs: Math.round(performance.now()), scrollWidth: document.documentElement.scrollWidth,
    section: document.querySelector('.platform-navigation [aria-current="page"]')?.dataset.platformSection,
  }));
  const record = async (label) => {
    const state = await snapshot();
    const measurement = { label, ...state, documents: [...documents], sessionReads: [...sessionReads] };
    measurements.push(measurement);
    return measurement;
  };
  const clearTransitions = () => page.evaluate(() => window.platformNavEvidence.transitions.splice(0));
  const assertInternal = async (label, start, section, address) => {
    const state = await record(label);
    expect(state.url).toBe(address);
    expect(state.section).toBe(section);
    await expect(page.locator('#admin-organizations-panel .org-admin-product-header')).toBeVisible();
    expect(state.documents).toEqual(start.documents);
    expect(state.sessionReads).toEqual(start.sessionReads);
    expect(state.documentId).toBe(start.documentId);
    expect(state.transitions).toEqual([]);
    return state;
  };
  return { documents, sessionReads, measurements, snapshot, record, clearTransitions, assertInternal };
}
