import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';

const tokens = readFileSync('web/styles/tokens.css', 'utf8').toLowerCase();
const components = readFileSync('web/styles/components.css', 'utf8').toLowerCase();
const markup = readFileSync('web/index.html', 'utf8').toLowerCase();
const appRelease = readFileSync('web/js/config.js', 'utf8')
  .match(/APP_RELEASE = "([^"]+)";/)?.[1];
const allowedHex = new Set([
  '#222c30', '#68777c', '#d6e2e5', '#f7f9fb',
  '#ff563d', '#ff9d8e', '#ffc2b8', '#ffe5e0',
  '#18b8c6', '#83dce3', '#b3ebef', '#d9f6f8',
  '#f6f9f9', '#ffffff', '#b42318',
]);

const cssFiles = [
  ...readdirSync('web/styles', { withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.endsWith('.css'))
    .map((entry) => `web/styles/${entry.name}`),
  ...readdirSync('web/styles/screens', { withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.endsWith('.css'))
    .map((entry) => `web/styles/screens/${entry.name}`),
];

const collectFiles = (directory, extension) => readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
  const path = `${directory}/${entry.name}`;
  if (entry.isDirectory()) return collectFiles(path, extension);
  return entry.name.endsWith(extension) ? [path] : [];
});

const rootTokenBlock = tokens.match(/:root\s*\{([\s\S]*?)\}/)?.[1] ?? '';
const rootTokens = new Map(
  [...rootTokenBlock.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)]
    .map((match) => [match[1], match[2].trim()]),
);

const resolveRootToken = (name, trail = []) => {
  assert.ok(rootTokens.has(name), `${name} is not defined in :root`);
  assert.ok(!trail.includes(name), `cyclic token dependency: ${[...trail, name].join(' -> ')}`);
  const value = rootTokens.get(name);
  for (const reference of value.matchAll(/var\((--[a-z0-9-]+)(?:\s*,[^)]*)?\)/g)) {
    resolveRootToken(reference[1], [...trail, name]);
  }
  return value;
};

test('UI03 exposes the owner palette and semantic aliases from one token source', () => {
  for (const color of [
    '#222c30', '#68777c', '#d6e2e5', '#f7f9fb',
    '#ff563d', '#ff9d8e', '#ffc2b8', '#ffe5e0',
    '#18b8c6', '#83dce3', '#b3ebef', '#d9f6f8',
    '#f6f9f9', '#ffffff', '#b42318',
  ]) assert.match(tokens, new RegExp(color));
  assert.match(tokens, /--bg-soft:\s*var\(--palette-canvas\)/);
  assert.equal(resolveRootToken('--palette-canvas'), '#f6f9f9');
  assert.equal(resolveRootToken('--app-page-bg'), 'var(--palette-outcome-canvas)');
  assert.equal(resolveRootToken('--palette-outcome-canvas'), '#f7f7f7');
  assert.match(tokens, /--success-soft:\s*var\(--palette-cyan-050\)/);
  assert.match(tokens, /--warning-surface:\s*var\(--palette-coral-050\)/);
  assert.match(tokens, /--danger:\s*var\(--palette-error\)/);
});

test('QA19-02 resolves every palette token and rejects retired undefined names', () => {
  const retired = new Set([
    '--palette-cyan-600',
    '--palette-coral-600',
    '--palette-graphite-100',
  ]);
  for (const file of cssFiles) {
    const css = readFileSync(file, 'utf8').toLowerCase();
    for (const reference of css.matchAll(/var\((--palette-[a-z0-9-]+)(?:\s*,\s*([^)]*))?\)/g)) {
      const [, name, fallback] = reference;
      assert.ok(!retired.has(name), `${file}: retired undefined token ${name}`);
      if (!rootTokens.has(name)) {
        assert.ok(fallback?.trim(), `${file}: unresolved palette token ${name}`);
        continue;
      }
      resolveRootToken(name);
    }
  }
});

test('UI03 keeps participant and admin primary actions semantically distinct', () => {
  assert.match(components, /\.primary-button\s*\{[\s\S]*background:\s*var\(--accent-bright\);[\s\S]*color:\s*var\(--palette-graphite-900\)/);
  assert.match(components, /\.admin-panel \.primary-button,[\s\S]*background:\s*var\(--admin-primary\);[\s\S]*color:\s*var\(--admin-primary-text\)/);
});

// POSTW02-01 reuses the accepted W02 values as shared semantic tokens.
// Exact declarations only: a second local palette is still rejected.
const sharedParticipantColors = {
  '--participant-canvas': '#f7f7f7', '--participant-caption': '#464554',
  '--participant-border': '#cbd5e1', '--participant-primary-hover': '#109eab',
  '--participant-primary-active': '#0c8591', '--participant-focus': '#007d89',
};
// Explicit POSTW02-01 owner follow-up resolves the v10/palette1.2 conflict only for these semantic roles.
const participantFollowUpTokens = {
  '--participant-avatar-surface': '#f0f0f0', '--participant-status-surface': '#fafafa',
  // REPORT-FIX-02 UI_BASELINE v1.1: saved previous series / secondary text.
  '--participant-secondary-text': '#64748b',
};
// 4K_Header_Footer v1.1 §2–3 grants these values to the common header only.
const headerColors = {
  '--app-header-avatar-hover': '#9de1e6',
  '--app-header-current-surface': '#d9f5f7',
  '--app-header-meta': '#59696e',
};
// HF-02 v3 §4 gives the common footer two local color roles.
const footerColors = {
  '--app-footer-meta': '#637279',
  '--app-footer-link-hover': '#005c65',
};
test('UI03 prevents local six-digit hex colors outside the owner palette', () => {
  for (const file of [...cssFiles, ...collectFiles('web/js', '.js')]) {
    let source = readFileSync(file, 'utf8').toLowerCase();
    if (file === 'web/styles/tokens.css') {
      // REPORT_01 S10-A: approved outcome colors are isolated as semantic tokens.
      assert.match(source, /--palette-outcome-canvas:\s*#f7f7f7;/);
      assert.match(source, /--palette-outcome-icon:\s*#e0f4f5;/);
      assert.match(source, /--palette-outcome-text:\s*#464554;/);
      assert.match(source, /--palette-outcome-border:\s*#e3e9ea;/);
      assert.match(source, /--palette-outcome-link:\s*#007d89;/);
      source = source.replace(/--palette-outcome-(?:canvas|icon|text|border|link):\s*#[0-9a-f]{6};/g, '');
    }
    if (file === 'web/styles/screens/auth.css') {
      // AUTH R01 + owner task 05.11: this exact field border is an auth-only exception.
      // Keep rejecting the color in any other selector, shared token, or JS file.
      const authBorder = /(?:^|\})\s*\.auth-panel\.auth-panel input\s*\{[^}]*border-color:\s*#cbd5e1;[^}]*\}/g;
      assert.equal([...source.matchAll(authBorder)].length, 1);
      source = source.replace(authBorder, (block) => block.replace('#cbd5e1', ''));
    }
    if (file === 'web/styles/tokens.css') {
      for (const [name, color] of Object.entries({ ...sharedParticipantColors, ...participantFollowUpTokens, ...headerColors, ...footerColors })) {
        assert.equal(rootTokens.get(name), color);
        source = source.replace(`${name}: ${color};`, '');
      }
    }
    if (file === 'web/styles/screens/onboarding.css') {
      // W02 retains its element aliases. Its page surfaces use the UI-02 token.
      const scoped = source.match(/\.shell:has\(> #auth-complete-panel\.w02-waiting:not\(\.hidden\)\)\s*\{([^}]+)\}/)?.[1] || '';
      const w02 = new Set(['#e5f4f5']);
      const elementColors = Object.keys(sharedParticipantColors).filter(name => name !== '--participant-canvas');
      for (const name of elementColors) assert.ok(scoped.includes(`var(${name})`));
      assert.doesNotMatch(scoped, /--w02-canvas/);
      for (const color of w02) assert.ok(scoped.includes(color), `Missing W02 token ${color}`);
      source = source.replace(/\.shell:has\(> #onboarding-panel:not\(\.hidden\)\),\s*\.shell:has\(> #auth-complete-panel\.w02-waiting:not\(\.hidden\)\)\s*\{[^}]+\}/, (block) =>
        block.replace(/#[0-9a-f]{6}\b/g, (color) => w02.has(color) ? '' : color));
    }
    if (file === 'web/styles/screens/assessment-run.css') {
      // UI-04, REFERENCE rev.2: only the written submit control owns these interaction colors.
      const writtenSubmit = /\.assessment-run-written \.assessment-written-composer \.primary-button\[data-command="submit"\]\s*\{[^}]+\}/g;
      const rules = [...source.matchAll(writtenSubmit)].map(([block]) => block)
        .filter((block) => block.includes('--assessment-written-submit-'));
      assert.equal(rules.length, 1);
      const [rule] = rules;
      assert.match(rule, /--assessment-written-submit-hover:\s*#12afbd;/);
      assert.match(rule, /--assessment-written-submit-active:\s*#0da5b3;/);
      source = source.replace(rule, rule.replace(/--assessment-written-submit-(?:hover:\s*#12afbd|active:\s*#0da5b3);/g, ''));

      // UI-04 review: ordinary finish text only in the structured written screen.
      const finish = /\.assessment-run-written button\[data-command="finish"\]\s*\{[^}]*color:\s*#53656a;[^}]*\}/g;
      assert.equal([...source.matchAll(finish)].length, 1);
      source = source.replace(finish, (block) => block.replace('#53656a', ''));
    }
    const colors = source.match(/#[0-9a-f]{6}\b/g) ?? [];
    for (const color of colors) assert.ok(allowedHex.has(color), `${file}: ${color}`);
  }
});

test('UI03 keeps embedded SVG fills inside the owner palette', () => {
  for (const file of cssFiles) {
    const encodedColors = readFileSync(file, 'utf8').toLowerCase().match(/%23[0-9a-f]{6}\b/g) ?? [];
    for (const color of encodedColors) assert.ok(allowedHex.has(`#${color.slice(3)}`), `${file}: ${color}`);
  }
});

test('UI03 invalidates cached CSS and JavaScript entrypoints', () => {
  assert.ok(appRelease, 'web/js/config.js must define APP_RELEASE');
  const escapedRelease = appRelease.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  assert.match(markup, new RegExp(`styles/screens/auth\\.css\\?v=${escapedRelease}`));
  assert.match(markup, new RegExp(`web/dist/main\\.js\\?v=${escapedRelease}`));
});
