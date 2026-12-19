import test from 'node:test';
import assert from 'node:assert/strict';
// format.js reads the existing browser config; keep that dependency synthetic.
globalThis.window = {};
const { appHeaderIdentity } = await import('../../web/js/components/app-header.js');

test('shared header uses account identity and keeps the supplied name order', () => {
  assert.deepEqual(appHeaderIdentity({ full_name: 'Марина Тестова', email: ' person@example.test ' }, ' Вектор '),
    { name: 'Марина Тестова', initials: 'МТ', email: 'person@example.test', organization: 'Вектор' });
  assert.deepEqual(appHeaderIdentity({ full_name: 'Тестова Марина Викторовна' }),
    { name: 'Тестова Марина Викторовна', initials: 'ТМ', email: '', organization: '' });
});
test('shared header normalizes name whitespace and supports a single name', () => {
  assert.deepEqual(appHeaderIdentity({ full_name: '  Марина \t Тестова  ' }), { name: 'Марина Тестова', initials: 'МТ', email: '', organization: '' });
  assert.deepEqual(appHeaderIdentity({ full_name: 'Марина' }), { name: 'Марина', initials: 'М', email: '', organization: '' });
});
test('shared header leaves initials empty for the account icon when no name is available', () => {
  for (const user of [null, {}, { full_name: null }, { full_name: '' }, { full_name: '   ' }]) {
    assert.deepEqual(appHeaderIdentity(user), { name: '', initials: '', email: '', organization: '' });
  }
});
