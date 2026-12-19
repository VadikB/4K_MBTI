import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const html = await readFile(new URL('../../web/index.html', import.meta.url), 'utf8');
const baseCss = await readFile(new URL('../../web/styles/base.css', import.meta.url), 'utf8');
const componentsCss = await readFile(new URL('../../web/styles/components.css', import.meta.url), 'utf8');
const main = await readFile(new URL('../../web/js/main.js', import.meta.url), 'utf8');

test('one shared footer follows all root panels and requests version metadata once at startup', () => {
  assert.equal((html.match(/<footer class="app-footer"/g) || []).length, 1);
  assert.match(html, /id="chat-panel"[\s\S]*<\/section>\s*<footer class="app-footer"[^>]*>[\s\S]*?<\/footer>\s*<\/main>/);
  assert.equal((main.match(/fetchWithDeadline\('\/users\/version'/g) || []).length, 1);
  assert.match(main, /void syncRuntimeReleaseNumber\(setFooterRelease\);/);
});

test('footer contains configured documents and one runtime copyright line', () => {
  assert.match(html, /data-footer-document="privacy" target="_blank" rel="noopener noreferrer">Политика конфиденциальности<\/a>/);
  assert.match(html, /data-footer-document="consent" target="_blank" rel="noopener noreferrer">Согласие на обработку персональных данных<\/a>/);
  assert.match(html, /© <span data-app-footer-year><\/span> LIDUM/);
  assert.match(html, /data-app-footer-release hidden> · Релиз <span data-app-release-number><\/span>/);
  assert.doesNotMatch(html, /href="#"[^>]*>\s*(?:Политика|Согласие)/);
});

test('footer uses shared Onest and palette tokens with responsive flow layout', () => {
  assert.match(baseCss, /\.shell \{[\s\S]*flex-direction: column/);
  assert.match(baseCss, /body\s*\{[^}]*background: var\(--app-page-bg\)/);
  assert.match(baseCss, /\.shell\s*\{[^}]*background: var\(--app-page-bg\)/);
  assert.match(componentsCss, /\.app-footer\s*\{[^}]*background: var\(--app-page-bg\)/);
  assert.match(componentsCss, /\.app-footer \{[^}]*padding-inline: var\(--app-page-gutter\);[^}]*font: 400 12px\/16px var\(--font-body\)/);
  assert.match(componentsCss, /\.app-footer-meta \{ color: var\(--app-footer-meta\);/);
  assert.match(componentsCss, /\.app-footer-documents \{[^}]*flex-wrap: wrap;[^}]*gap: 8px 24px;/);
  assert.doesNotMatch(componentsCss, /position:\s*fixed/);
});
