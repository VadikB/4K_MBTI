import assert from 'node:assert/strict';
import { test } from 'node:test';
globalThis.window = {};
const { formatWrittenTime, readWrittenEntries, writtenAssignmentNavigation, writtenProgress, writtenTimeline } =
  await import('../../web/js/screens/assessment-written-view.js');
delete globalThis.window;

function situation(version = '1.2.0') {
  const intro = 'Условия\n\n';
  const task = 'Напишите письмо.';
  const document = 'Документ 📄\n\n';
  const heading = 'четверг · автор\n';
  const message = 'Проверьте <условия>.';
  const fragment = (id, kind, material_index, range, extra = {}) => ({ id, kind, material_index, range, ...extra });
  return {
    materials: [
      { title: 'Вводная', text: intro + task },
      { title: 'График', text: document + heading + message },
    ],
    presentation: {
      version,
      fragments: [
        fragment('P00.1', 'intro', 0, [0, intro.length]),
        fragment('P00.2', 'assignment', 0, [intro.length, intro.length + task.length]),
        fragment('M01.1', 'document', 1, [0, document.length]),
        fragment('M01.2', 'message', 1, [document.length, document.length + heading.length + message.length], {
          time: 'четверг', author: 'автор', first_reply: true, title: 'Входящее письмо',
          body_range: [document.length + heading.length, document.length + heading.length + message.length],
        }),
      ],
    },
  };
}

test('assembled written view uses UTF-16 ranges, preserves documents, and places one task last', () => {
  for (const version of ['1.1.0', '1.2.0']) {
    const entries = readWrittenEntries(situation(version));
    assert.deepEqual(entries.map(({ kind }) => kind), ['intro', 'document', 'message', 'assignment']);
    assert.equal(entries[1].text, 'Документ 📄\n\n');
    assert.equal(entries[2].text, 'Проверьте <условия>.');
    assert.equal(entries[3].text, 'Напишите письмо.');
    const markup = writtenTimeline(entries);
    assert.match(markup, /<summary>.*\n.*График/);
    assert.match(markup, /data-written-title>Входящее письмо/);
    assert.match(markup, /data-written-first-reply/);
    assert.match(markup, /Проверьте &lt;условия&gt;\./);
    assert.ok(markup.indexOf('Напишите письмо.') > markup.indexOf('Проверьте'));
    assert.equal([...markup.matchAll(/четверг/g)].length, 1);
  }
});

test('unsupported or incomplete presentation returns the caller to full legacy materials', () => {
  for (const version of ['1.0.0', '2.0.0', undefined]) {
    const input = situation(version);
    input.presentation.version = version;
    assert.equal(readWrittenEntries(input), null);
  }
  const missing = situation();
  missing.presentation.fragments.splice(2, 1);
  assert.equal(readWrittenEntries(missing), null);
  const malformed = situation();
  malformed.presentation.fragments.at(-1).body_range = [0, 3];
  assert.equal(readWrittenEntries(malformed), null);
  const missingAuthor = situation();
  delete missingAuthor.presentation.fragments.at(-1).author;
  assert.equal(readWrittenEntries(missingAuthor), null);
});

test('progress segments follow situation position and timer formats the existing budget', () => {
  const markup = writtenProgress(1, 3);
  assert.deepEqual([...markup.matchAll(/data-progress-segment="([^"]+)"/g)].map((match) => match[1]),
    ['done', 'current', 'future']);
  assert.match(markup, /Ситуация 2 из 3/);
  assert.equal(formatWrittenTime(3599), '59:59');
  assert.equal(formatWrittenTime(7200), '120:00');
  assert.equal(formatWrittenTime(-2), '00:00');
});

test('assignment link points to the one real focusable task', () => {
  const markup = writtenTimeline(readWrittenEntries(situation()));
  const target = writtenAssignmentNavigation.match(/href="#([^"]+)"/)[1];
  assert.equal(markup.split(`id="${target}"`).length, 2);
  assert.match(markup, /data-written-kind="assignment"[^>]+tabindex="-1"/);
  assert.match(writtenAssignmentNavigation, /data-written-assignment-link hidden>К заданию/);
});

test('only the redundant of two line breaks at a shared document boundary is hidden', () => {
  const original = 'Первый абзац.\n\nВторой абзац. \n\n';
  const part = { id: 'm.1', kind: 'document', material_index: 0, range: [0, original.length], text: original };
  const next = { id: 'm.2', kind: 'message', material_index: 0, range: [original.length, original.length + 10],
    text: 'Обращение.', author: 'Коллега' };
  assert.match(writtenTimeline([part, next]), /Первый абзац\.\n\nВторой абзац\. \n<span hidden>\n<\/span>/);
  assert.ok(writtenTimeline([part, { ...next, material_index: 1 }]).includes(original + '</p>'));
  assert.ok(writtenTimeline([{ ...part, text: original + '\n' }, next]).includes(original + '\n</p>'));
});
