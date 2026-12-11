/** Общая политика переноса ответов и копирования выданного материала. */
const installed = new WeakSet();
const protectedSelector = '[data-assessment-material], [data-assessment-role="other"]';
export function installAssessmentClipboardPolicy(panel, { enabled, isActive }) {
  if (enabled || installed.has(panel)) return;
  installed.add(panel); panel.classList.add('external-transfer-disabled');
  const block = (event) => { event.preventDefault(); event.stopImmediatePropagation(); };
  const input = (event) => Boolean(event.target.closest('textarea'));
  for (const kind of ['paste', 'drop']) panel.addEventListener(kind, (event) => { if (input(event)) block(event); }, true);
  panel.addEventListener('beforeinput', (event) => {
    if (input(event) && ['insertFromPaste', 'insertFromDrop'].includes(event.inputType)) block(event);
  }, true);
  panel.addEventListener('keydown', (event) => {
    const key = String(event.key || '').toLowerCase();
    if (input(event) && ((event.ctrlKey || event.metaKey) && key === 'v' || event.shiftKey && key === 'insert')) block(event);
  }, true);
  const selected = () => {
    const selection = window.getSelection();
    return selection && !selection.isCollapsed && [...panel.querySelectorAll(protectedSelector)].some((node) => selection.containsNode(node, true));
  };
  for (const kind of ['copy', 'cut']) document.addEventListener(kind, (event) => { if (isActive() && selected()) block(event); }, true);
  document.addEventListener('keydown', (event) => {
    if (isActive() && (event.ctrlKey || event.metaKey) && ['c', 'x'].includes(String(event.key || '').toLowerCase()) && selected()) block(event);
  }, true);
  for (const kind of ['contextmenu', 'dragstart']) panel.addEventListener(kind, (event) => {
    if (event.target.closest(protectedSelector)) block(event);
  });
}
