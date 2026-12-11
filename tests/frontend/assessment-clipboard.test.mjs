import { test } from 'node:test';
import assert from 'node:assert/strict';
import { installAssessmentClipboardPolicy } from '../../web/js/assessment-clipboard.js';

test('Assessment clipboard policy protects supplied material while preserving own typing and copies', () => {
  const local = new Map(), global = new Map(); let active = true, protectedSelection = false;
  globalThis.document = { addEventListener: (kind, fn) => global.set(kind, fn) };
  globalThis.window = { getSelection: () => ({ isCollapsed: false, containsNode: () => protectedSelection }) };
  const panel = { classList: { add() {} }, addEventListener: (kind, fn) => local.set(kind, fn), querySelectorAll: () => [{}] };
  installAssessmentClipboardPolicy(panel, { enabled: false, isActive: () => active });
  const event = (extra = {}) => ({ blocked: false, target: { closest: () => true }, preventDefault() { this.blocked = true; }, stopImmediatePropagation() {}, ...extra });
  for (const kind of ['paste', 'drop']) { const e = event(); local.get(kind)(e); assert.equal(e.blocked, true); }
  const typing = event({ inputType: 'insertText' }); local.get('beforeinput')(typing); assert.equal(typing.blocked, false);
  const ownCopy = event(); global.get('copy')(ownCopy); assert.equal(ownCopy.blocked, false);
  protectedSelection = true;
  const materialCopy = event(); global.get('copy')(materialCopy); assert.equal(materialCopy.blocked, true);
  active = false;
  const elsewhere = event(); global.get('copy')(elsewhere); assert.equal(elsewhere.blocked, false);
  delete globalThis.document; delete globalThis.window;
});
