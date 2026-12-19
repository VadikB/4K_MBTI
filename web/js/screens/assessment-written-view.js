import { buildInitials, escapeHtml } from '../utils/format.js';

const versions = new Set(['1.1.0', '1.2.0']);
const kinds = new Set(['intro', 'message', 'document', 'assignment']);
const displayLabels = ['author', 'time', 'heading', 'title', 'group_title'];

const validRange = (range, minimum, maximum) => Array.isArray(range) && range.length === 2 &&
  range.every(Number.isSafeInteger) && minimum <= range[0] && range[0] < range[1] && range[1] <= maximum;

export function readWrittenEntries(situation) {
  const { materials, presentation } = situation;
  if (!versions.has(presentation?.version) || !Array.isArray(presentation.fragments) || !Array.isArray(materials)) return null;

  const covered = materials.map(() => 0);
  const ids = new Set();
  const entries = [];
  let lastIndex = 0;
  let assignment;
  for (const fragment of presentation.fragments) {
    if (!fragment || !kinds.has(fragment.kind) || typeof fragment.id !== 'string' || ids.has(fragment.id) ||
        displayLabels.some((key) => fragment[key] !== undefined && typeof fragment[key] !== 'string')) return null;
    const { kind, range, body_range: body, material_index: index } = fragment;
    if (!Number.isSafeInteger(index) || index < lastIndex) return null;
    const material = materials[index];
    if (typeof material?.text !== 'string' || !validRange(range, 0, material.text.length) || range[0] !== covered[index]) return null;
    if (kind === 'message' && (!validRange(body, range[0] + 1, range[1]) ||
        body[1] !== range[1] || !(fragment.author || fragment.heading))) return null;
    if (kind === 'intro' && entries.length) return null;
    ids.add(fragment.id);
    covered[index] = range[1];
    lastIndex = index;
    const entry = {
      ...fragment,
      title: kind === 'document' ? fragment.title || material.title : fragment.title,
      text: material.text.slice(...(kind === 'message' ? body : range)),
    };
    if (kind === 'assignment') {
      if (assignment) return null;
      assignment = entry;
    } else {
      entries.push(entry);
    }
  }
  if (!assignment || entries[0]?.kind !== 'intro' ||
      !materials.every((material, index) => material?.text?.length === covered[index])) return null;
  return [...entries, assignment];
}

export function writtenProgress(position, plannedTotal) {
  const segments = Array.from({ length: plannedTotal }, (_, index) =>
    `<span data-progress-segment="${index < position ? 'done' : index === position ? 'current' : 'future'}"></span>`).join('');
  return `<header class="assessment-written-progress" data-planned-total="${plannedTotal}">
    <div class="assessment-written-progress-head">
      <h1>Ситуация ${position + 1} из ${plannedTotal}</h1>
      <p class="assessment-written-timer" data-timer aria-label="Оставшееся время"></p>
    </div>
    <div class="assessment-written-segments" aria-hidden="true">${segments}</div>
  </header>`;
}

export function formatWrittenTime(remaining) {
  const seconds = Math.max(0, Math.ceil(remaining));
  const minutes = Math.floor(seconds / 60);
  return [minutes, seconds % 60].map((value) => String(value).padStart(2, '0')).join(':');
}

const label = (name, value) => value ? `<span data-written-${name}>${escapeHtml(value)}</span>` : '';

export function writtenTimeline(entries) {
  return entries.map((entry) => {
    const { kind, id } = entry;
    if (kind === 'document') {
      return `<details class="assessment-written-document" data-assessment-material data-written-kind="document" data-written-id="${escapeHtml(id)}">
        <summary><span class="assessment-written-document-icon" aria-hidden="true"></span>
          <span>${escapeHtml(entry.title)}</span><span class="assessment-written-document-chevron" aria-hidden="true"></span>
        </summary><p class="assessment-written-text">${escapeHtml(entry.text)}</p>
      </details>`;
    }
    const assistant = kind !== 'message';
    const author = assistant ? '4К Ассистент' : entry.author;
    const text = entry.text.trimEnd();
    const separator = entry.text.slice(text.length);
    const body = escapeHtml(text) + (separator ? `<span hidden>${escapeHtml(separator)}</span>` : '');
    return `${entry.group_title ? `<p class="assessment-written-caption" data-written-group>${escapeHtml(entry.group_title)}</p>` : ''}
      ${entry.title ? `<p class="assessment-written-caption" data-written-title>${escapeHtml(entry.title)}</p>` : ''}
      <article class="assessment-written-entry" data-assessment-material data-written-kind="${kind}" data-written-id="${escapeHtml(id)}"${entry.first_reply ? ' data-written-first-reply' : ''}>
        <span class="assessment-written-avatar" aria-hidden="true">${escapeHtml(assistant ? '4К' : author ? buildInitials(author) : '•')}</span>
        <div class="assessment-written-bubble">
          <div class="assessment-written-byline">${label('author', author)}${label('heading', entry.heading)}${label('time', entry.time)}</div>
          <p class="assessment-written-text">${body}</p>
        </div>
      </article>`;
  }).join('');
}

export function resizeWrittenEditor(field) {
  if (CSS.supports('field-sizing', 'content')) return;
  const top = field.scrollTop;
  const border = field.offsetHeight - field.clientHeight;
  field.style.height = 'auto';
  field.style.height = `${field.scrollHeight + border}px`;
  field.scrollTop = top;
}
