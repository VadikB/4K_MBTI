import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';

const html = fs.readFileSync('web/index.html', 'utf8');

const wiring = fs.readFileSync('web/js/wiring.js', 'utf8');

const styles = fs.readFileSync('web/styles/screens/interview.css', 'utf8');







test('E01 applies accepted conversation tokens and mobile layout', () => {
  assert.match(styles, /background: var\(--palette-graphite-050\)/);
  assert.match(styles, /background: #b3ebef/);
  assert.match(styles, /background: #18b8c6/);
  assert.match(styles, /font-family: "Onest", sans-serif/);
  assert.match(styles, /min-height: 100dvh/);
  assert.match(styles, /@media \(max-width: 900px\)[\s\S]*grid-template-columns: 1fr/);
});
