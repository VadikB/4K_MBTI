// Локальные копии прежних черновиков удаляются при выходе владельца.
const PREFIX = 'agent4k.answerDraft:v1:';

export const clearOwnerDrafts = (ownerId, storage = window.localStorage) => {
  for (const key of Object.keys(storage)) {
    if (key.startsWith(PREFIX + ownerId + ':') || (key.startsWith('agent4k.assessmentPending:')
        && (key.endsWith(':' + ownerId) || key.includes(':' + ownerId + ':resolved:')))) storage.removeItem(key);
  }
};

export const hasUnconfirmedDrafts = (ownerId, storage = window.localStorage) => Object.keys(storage)
  .some((key) => {
    if (!key.startsWith(PREFIX + ownerId + ':')) return false;
    try { const record = JSON.parse(storage.getItem(key)); return record?.confirmed === false || Boolean(record?.alternatives?.length); } catch { return true; }
  });
