import { createOperationId, fetchWithDeadline, getSessionGeneration, readApiResponse } from '../../api.js';
import { escapeHtml } from '../../utils/format.js';

const organizationUrl = (id) => '/users/admin/organizations/' + Number(id);
const request = async (url, options, message) => readApiResponse(await fetchWithDeadline(url, {
  credentials: 'same-origin', cache: 'no-store', ...options,
}), message);

const button = (label, action, classes = 'ghost-button compact-ghost', extra = '') =>
  '<button type="button" class="' + classes + '" data-history-action="' + action + '"' + extra + '>' + label + '</button>';
const events = {
  created: 'Создана организация',
  program_connected: 'Подключена программа',
  administrator_added: 'Добавлен администратор',
};
const eventDate = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'medium' });
const timeline = (entries) => {
  const rows = entries.filter((event) => Object.hasOwn(events, event.kind) &&
    event.occurred_at && Number.isFinite(Date.parse(event.occurred_at)));
  if (!rows.length) return '<p>Подтверждённых событий пока нет.</p>';
  return '<ol class="org-history-timeline">' + rows.map((event) =>
    '<li><time datetime="' + escapeHtml(event.occurred_at) + '">' + eventDate.format(new Date(event.occurred_at)) +
    '</time><div><strong>' + events[event.kind] + '</strong>' +
    (event.subject ? '<p>' + escapeHtml(event.subject) + '</p>' : '') +
    (event.actor ? '<p>Автор · ' + escapeHtml(event.actor) + '</p>' : '') + '</div></li>',
  ).join('') + '</ol>';
};

const readHistory = async (id) => {
  const result = await request(organizationUrl(id) + '/history', {}, 'Не удалось прочитать журнал организации.');
  if (result.organization_id !== id || typeof result.is_active !== 'boolean' || !Array.isArray(result.events)) {
    throw new Error('Сервер не подтвердил состояние организации.');
  }
  return result;
};

let lifecycleSession;
const changeAvailability = async (id, active, isCurrent) => {
  let commandError = null;
  try {
    await request(organizationUrl(id) + (active ? '/restore' : ''),
      { method: active ? 'POST' : 'DELETE' }, 'Не удалось изменить доступность организации.');
  } catch (error) {
    commandError = error;
  }
  if (!isCurrent()) return null;
  if (commandError && commandError.status >= 400 && commandError.status < 500 && !commandError.outcomeUnknown) {
    throw commandError;
  }
  // The write endpoint returns a registry. The read below addresses the original organization.
  return readHistory(id);
};

const storagePrefix = (actorId) => 'agent4k.organizationPurge.' + actorId + '.';
const storageKey = (actorId, organizationId) => storagePrefix(actorId) + organizationId;
const purgeRequests = new Set();
const settledPurges = new Set();

const pendingPurge = (actorId, organizationId) => {
  const raw = localStorage.getItem(storageKey(actorId, organizationId));
  if (!raw) return null;
  const command = JSON.parse(raw);
  if (command.actorId !== actorId || command.organizationId !== organizationId ||
      !command.confirmation_code || !command.preview_fingerprint || !command.operation_id) {
    throw new Error('Не удалось прочитать ключ подтверждённой операции удаления.');
  }
  return settledPurges.has(command.operation_id) ? null : command;
};

export const pendingOrganizationPurges = (actorId) => {
  const prefix = storagePrefix(actorId);
  try {
    return Object.keys(localStorage).filter((key) => key.startsWith(prefix))
      .map((key) => pendingPurge(actorId, Number(key.slice(prefix.length)))).filter(Boolean);
  } catch {
    return [];
  }
};

const savePurge = (actorId, organizationId, code, fingerprint) => {
  if (pendingPurge(actorId, organizationId)) throw new Error('Сначала проверьте исход прежней операции удаления.');
  const command = {
    actorId, organizationId, confirmation_code: code, preview_fingerprint: fingerprint,
    operation_id: createOperationId(), acknowledge_irreversible: true,
  };
  const key = storageKey(actorId, organizationId);
  const serialized = JSON.stringify(command);
  localStorage.setItem(key, serialized);
  if (localStorage.getItem(key) !== serialized) throw new Error('Не удалось сохранить ключ операции. Удаление не отправлено.');
  return command;
};

const clearPurge = (command) => {
  settledPurges.add(command.operation_id);
  try {
    const key = storageKey(command.actorId, command.organizationId);
    if (JSON.parse(localStorage.getItem(key))?.operation_id === command.operation_id) localStorage.removeItem(key);
  } catch { /* Server evidence remains valid if browser storage cannot be cleared. */ }
};

const purgeResult = async (command, mode, isCurrent) => {
  const { organizationId: id, operation_id, preview_fingerprint, confirmation_code, acknowledge_irreversible } = command;
  if (!isCurrent() || purgeRequests.has(operation_id)) return null;
  purgeRequests.add(operation_id);
  try {
    if (mode !== 'read') {
      try {
        await request(organizationUrl(id) + '/purge', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ operation_id, preview_fingerprint, confirmation_code, acknowledge_irreversible }),
        }, 'Не удалось подтвердить удаление организации.');
      } catch (error) {
        if ((mode === 'send' && error.status >= 400 && error.status < 500 &&
          !error.outcomeUnknown && error.code !== 'PURGE_EXECUTION_FAILED') || error.code === 'PURGE_PREVIEW_STALE') {
          clearPurge(command);
          return { error: error.message };
        }
      }
    }
    if (!isCurrent()) return null;
    try {
      const receipt = await request(organizationUrl(id) + '/purge/operations/' + encodeURIComponent(operation_id) +
        '?' + new URLSearchParams({ preview_fingerprint }), {}, 'Не удалось прочитать квитанцию удаления.');
      if (receipt.ok !== true || receipt.organization_id !== id || receipt.operation_id !== operation_id) {
        throw new Error('Сервер вернул другую операцию.');
      }
      clearPurge(command);
      return { confirmed: true };
    } catch (error) {
      const missing = error.code === 'DELETION_RECEIPT_NOT_FOUND';
      return { missing, error: missing ? 'Квитанция пока отсутствует. Можно проверить снова или повторить ту же команду.'
        : 'Исход удаления пока неизвестен. Проверьте квитанцию той же операции.' };
    }
  } finally {
    purgeRequests.delete(operation_id);
  }
};

export function mountOrganizationPurgeRecovery(root, command, { isCurrent, onPurged, initialResult, onRefused, allowRetry }) {
  root.innerHTML = '<div class="org-history-actions">' +
    button('Проверить результат удаления', 'read') +
    button('Повторить ту же команду', 'retry', 'ghost-button compact-ghost', ' hidden') +
    '</div><p class="platform-org-note" role="status">Исход подтверждённого удаления пока неизвестен.</p>';
  const read = root.querySelector('[data-history-action="read"]');
  const retry = root.querySelector('[data-history-action="retry"]');
  const status = root.querySelector('[role="status"]');
  const showResult = (result) => {
    status.textContent = result.missing && !allowRetry
      ? 'Квитанция пока отсутствует. Повтор команды недоступен в этом контуре.' : result.error;
    retry.hidden = !allowRetry || !result.missing;
  };
  if (initialResult) showResult(initialResult);
  const run = async (mode) => {
    read.disabled = retry.disabled = true;
    status.textContent = 'Проверяем квитанцию…';
    const result = await purgeResult(command, mode, isCurrent);
    if (!result || !isCurrent()) return;
    if (result.confirmed) return onPurged(command.organizationId);
    showResult(result);
    try {
      if (!pendingPurge(command.actorId, command.organizationId)) {
        if (onRefused) return onRefused(result.error);
        read.hidden = retry.hidden = true;
        return;
      }
    } catch {
      status.textContent = 'Не удалось прочитать сохранённую операцию.';
    }
    read.disabled = retry.disabled = false;
    read.focus({ preventScroll: true });
  };
  read.addEventListener('click', () => void run('read'));
  retry.addEventListener('click', () => { if (allowRetry) void run('retry'); });
}

const accountEffect = (account) => {
  if (account.preserved_reason === 'current_account') return 'Текущий аккаунт защищён';
  if (account.preserved_reason === 'configured_account') return 'Аккаунт защищён настройками доступа';
  if (account.configured_access_will_be_revoked) return 'Аккаунт удаляется. Настроенные полномочия будут отозваны';
  return account.will_delete_account ? 'Аккаунт удаляется' : 'Аккаунт сохраняется для другой организации';
};

const previewContent = (organization, preview) => {
  const blocked = preview.execution_blockers?.length > 0;
  const tableRows = Object.entries(preview.tables).filter(([, count]) => count > 0);
  const accounts = preview.accounts;
  return '<h4 tabindex="-1" data-purge-preview-title>Состав полного удаления</h4><p>' +
    escapeHtml(organization.name) + ' · код ' + escapeHtml(organization.code) + '</p>' +
    '<p>Всего связанных записей · <strong>' + Number(preview.total_rows) + '</strong></p>' +
    '<dl class="org-purge-counts">' + tableRows.map(([name, count]) =>
      '<div><dt>' + escapeHtml(name) + '</dt><dd>' + Number(count) + '</dd></div>',
    ).join('') + '</dl><h5>Учётные записи</h5>' +
    (accounts.length ? '<ul class="org-purge-accounts">' + accounts.map((account) =>
      '<li><strong>' + escapeHtml(account.email) + '</strong><span>' + accountEffect(account) + '</span></li>',
    ).join('') + '</ul>' : '<p>Связанных аккаунтов нет.</p>') +
    (blocked ? '<p role="status">Удаление пока заблокировано защищёнными аккаунтами.</p>' : '') +
    (!blocked && preview.execution_available === true ?
      '<form data-org-purge-form><label>Код организации<input name="confirmation_code" required autocomplete="off"></label>' +
      '<label class="org-purge-ack"><input type="checkbox" name="acknowledge_irreversible" required>Подтверждаю полное удаление. Действие необратимо.</label>' +
      '<button type="submit" class="ghost-button compact-ghost danger">Удалить полностью</button></form>' : '') +
    '<p role="status" data-purge-feedback></p>' + button('Закрыть просмотр', 'close-preview');
};

export function mountOrganizationHistory(root, organization, context) {
  const { actorId, isCurrent, isAvailabilityVisible, onAvailability,
    onPurged, purgePreviewAvailable, physicalPurgeAvailable } = context;
  const id = Number(organization.id);
  const sessionGeneration = getSessionGeneration();
  if (lifecycleSession?.sessionGeneration !== sessionGeneration || lifecycleSession?.actorId !== actorId) {
    lifecycleSession = { sessionGeneration, actorId, operations: new Map() };
  }
  const availabilityOperations = lifecycleSession.operations;
  let executionAvailable = physicalPurgeAvailable;
  const visible = () => root.isConnected && isCurrent();
  const lifecycleCurrent = () => isCurrent() && sessionGeneration === getSessionGeneration();
  const lifecycleVisible = () => root.isConnected && lifecycleCurrent() && isAvailabilityVisible();
  root.innerHTML = '<section class="platform-org-summary-panel" aria-labelledby="org-history-heading">' +
    '<h3 id="org-history-heading" tabindex="-1">Журнал организации</h3><div data-history-events></div></section>' +
    '<section class="platform-org-summary-panel" aria-labelledby="org-availability-heading">' +
    '<h3 id="org-availability-heading">Управление доступностью</h3>' +
    '<p id="org-availability-note"></p><div class="org-history-actions" data-lifecycle-actions hidden></div>' +
    '<div class="org-lifecycle-confirmation" id="org-lifecycle-confirmation" role="group" ' +
    'aria-labelledby="org-lifecycle-title" aria-describedby="org-availability-note org-lifecycle-organization" hidden></div>' +
    '<p data-lifecycle-status class="platform-org-note" tabindex="-1" role="status"></p></section>' +
    '<section class="platform-org-summary-panel org-history-details" aria-labelledby="org-purge-heading">' +
    '<h3 id="org-purge-heading" tabindex="-1">Полное удаление организации</h3><p>' +
    escapeHtml(organization.name) + ' · код ' + escapeHtml(organization.code) + '</p>' +
    '<p>Связанные данные будут удалены без возможности восстановления.</p>' +
    '<p class="platform-org-note" role="status" data-execution-availability>' +
    (purgePreviewAvailable && physicalPurgeAvailable ? 'Доступность исполнения уточняется при просмотре состава.'
      : 'Команда полного удаления недоступна в этом контуре.') + '</p><div data-org-purge>' +
    (purgePreviewAvailable ? button('Посмотреть состав удаления', 'preview') : '<p>Состав удаления недоступен.</p>') +
    '</div></section>';
  const list = root.querySelector('[data-history-events]');
  const actions = root.querySelector('[data-lifecycle-actions]');
  const status = root.querySelector('[data-lifecycle-status]');
  const note = root.querySelector('#org-availability-note');
  const confirmation = root.querySelector('#org-lifecycle-confirmation');
  let active = null;
  let reading = false;
  const applyHistory = (history) => {
    active = history.is_active;
    onAvailability(id, active);
    list.innerHTML = timeline(history.events);
    note.textContent = active
      ? 'Деактивация переводит организацию в неактивные. Состав, назначения, отчёты и история сохраняются для восстановления.'
      : 'Доступ вернётся по текущим ролям. Состав, назначения, отчёты и история сохранены.';
  };
  const collapseConfirmation = () => {
    confirmation.hidden = true;
    confirmation.replaceChildren();
  };
  const check = async (focus = false) => {
    if (reading || !lifecycleVisible()) return;
    reading = true;
    const operation = availabilityOperations.get(id);
    status.textContent = operation ? 'Проверяем состояние после команды…' : 'Читаем состояние организации…';
    if (focus) status.focus({ preventScroll: true });
    confirmation.querySelectorAll('button').forEach((item) => { item.disabled = true; });
    actions.hidden = true;
    let message;
    let canChange = false;
    let canRead = true;
    try {
      const history = operation?.pending ? await operation.pending : await readHistory(id);
      if (!lifecycleVisible() || !history) return;
      applyHistory(history);
      canChange = true;
      canRead = Boolean(operation && operation.expected !== active);
      message = '';
      if (operation && canRead) {
        message = 'Сервер пока показывает прежнее состояние. Можно проверить состояние ещё раз.';
      } else if (operation) {
        availabilityOperations.delete(id);
        message = active ? 'Организация восстановлена.' : 'Организация деактивирована.';
      }
    } catch (error) {
      if (!lifecycleVisible()) return;
      message = operation ? 'Не удалось подтвердить состояние после команды. Проверьте текущее состояние.'
        : error.message;
      if (active === null) list.textContent = 'Журнал сейчас недоступен.';
    } finally {
      reading = false;
    }
    const restoreFocus = document.activeElement === status && (canRead || !message);
    collapseConfirmation();
    status.textContent = message;
    actions.innerHTML = (canChange
      ? button(active ? 'Деактивировать организацию' : 'Восстановить организацию', 'open-lifecycle',
        'ghost-button compact-ghost', ' aria-controls="org-lifecycle-confirmation" aria-expanded="false"')
      : '') + (canRead ? button('Проверить состояние', 'read-history') : '');
    actions.hidden = false;
    if (restoreFocus) {
      actions.querySelector(canRead ? '[data-history-action="read-history"]' : 'button')?.focus({ preventScroll: true });
    }
  };
  const openConfirmation = (trigger) => {
    if (active === null || reading || !confirmation.hidden) return;
    const verb = active ? 'Деактивировать' : 'Восстановить';
    const admins = organization.admins?.length ?? 'нет данных';
    const reports = Number.isSafeInteger(organization.reports_count) ? organization.reports_count : 'нет данных';
    confirmation.innerHTML = '<div class="org-lifecycle-summary"><h4 id="org-lifecycle-title">' +
      verb + ' организацию?</h4><p id="org-lifecycle-organization">' +
      escapeHtml(organization.name) + ' · ' + escapeHtml(organization.code) +
      ' · администраторов: ' + admins + ' · отчётов: ' + reports + '.</p></div>' +
      '<div class="org-history-actions">' + button(verb, 'confirm-lifecycle', 'primary-button compact-primary') +
      button('Отмена', 'cancel-lifecycle') + '</div>';
    trigger.setAttribute('aria-expanded', 'true');
    actions.hidden = true;
    confirmation.hidden = false;
    confirmation.querySelector('[data-history-action="cancel-lifecycle"]').focus();
  };
  const cancelConfirmation = () => {
    collapseConfirmation();
    actions.hidden = false;
    const trigger = actions.querySelector('[data-history-action="open-lifecycle"]');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.focus();
  };
  const confirmAvailability = () => {
    if (confirmation.hidden || reading || availabilityOperations.get(id)?.pending) return;
    const operation = { expected: !active, pending: null };
    availabilityOperations.set(id, operation);
    operation.pending = changeAvailability(id, operation.expected, lifecycleCurrent)
      .finally(() => { operation.pending = null; });
    void check(true);
  };
  actions.closest('section').addEventListener('click', (event) => {
    const trigger = event.target.closest('[data-history-action]');
    if (!trigger || !lifecycleVisible()) return;
    if (trigger.dataset.historyAction === 'open-lifecycle') openConfirmation(trigger);
    if (trigger.dataset.historyAction === 'cancel-lifecycle') cancelConfirmation();
    if (trigger.dataset.historyAction === 'confirm-lifecycle') confirmAvailability();
    if (trigger.dataset.historyAction === 'read-history') void check(true);
  });
  root.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || event.defaultPrevented || reading || confirmation.hidden || !lifecycleVisible()) return;
    event.preventDefault();
    cancelConfirmation();
  });

  const purge = root.querySelector('[data-org-purge]');
  const showPreviewButton = (message = '', focus = false) => {
    purge.innerHTML = '<p role="status">' + escapeHtml(message) + '</p>' +
      button(message ? 'Обновить состав удаления' : 'Посмотреть состав удаления', 'preview');
    if (focus) purge.querySelector('button').focus();
  };
  const recover = (command, initialResult) => {
    mountOrganizationPurgeRecovery(purge, command, {
      isCurrent, onPurged, initialResult, allowRetry: executionAvailable && purgePreviewAvailable,
      onRefused: (message) => {
        if (purgePreviewAvailable) showPreviewButton(message, true);
        else purge.textContent = message;
      },
    });
  };
  if (purge) {
    try {
      const pending = pendingPurge(actorId, id);
      if (pending) recover(pending);
    } catch (error) {
      purge.textContent = error.message;
    }
  }
  const showPreview = async (trigger) => {
    trigger.disabled = true;
    try {
      const pending = pendingPurge(actorId, id);
      if (pending) return recover(pending);
      const preview = await request(organizationUrl(id) + '/purge-preview', {}, 'Не удалось получить состав удаления.');
      if (!visible()) return;
      if (preview.target_id !== id || preview.target_type !== 'organization' ||
          !preview.fingerprint || !preview.tables || !Array.isArray(preview.accounts) ||
          !Array.isArray(preview.execution_blockers)) throw new Error('Сервер не подтвердил состав для этой организации.');
      executionAvailable = preview.execution_available === true;
      root.querySelector('[data-execution-availability]').textContent = !executionAvailable
        ? 'Команда полного удаления недоступна в этом контуре.'
        : preview.execution_blockers.length ? 'Исполнение заблокировано.' : 'Команда полного удаления доступна.';
      purge.innerHTML = previewContent(organization, preview);
      purge.querySelector('[data-purge-preview-title]').focus();
      const form = purge.querySelector('form');
      form?.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (!visible()) return;
        const code = form.elements.confirmation_code.value;
        const feedback = purge.querySelector('[data-purge-feedback]');
        if (code !== organization.code || !form.elements.acknowledge_irreversible.checked) {
          feedback.textContent = 'Введите точный код организации и подтвердите необратимость.';
          form.elements.confirmation_code.focus();
          return;
        }
        const submit = form.querySelector('button');
        submit.disabled = true;
        let command;
        try {
          command = savePurge(actorId, id, code, preview.fingerprint);
        } catch {
          feedback.textContent = 'Не удалось сохранить подтверждённую команду. Проверьте доступ к хранилищу и состояние удаления.';
          submit.disabled = false;
          return;
        }
        form.hidden = true;
        feedback.textContent = 'Отправляем подтверждённую команду и проверяем квитанцию…';
        const result = await purgeResult(command, 'send', isCurrent);
        if (!result || !isCurrent()) return;
        if (result.confirmed) return onPurged(id);
        if (!visible()) return;
        if (result.missing !== undefined) {
          recover(command, result);
          purge.querySelector('button').focus();
        } else {
          showPreviewButton(result.error, true);
        }
      });
    } catch (error) {
      if (visible()) showPreviewButton(error.message, true);
    }
  };
  root.addEventListener('click', (event) => {
    const trigger = event.target.closest('[data-history-action]');
    if (!trigger || !visible()) return;
    if (trigger.dataset.historyAction === 'preview') void showPreview(trigger);
    if (trigger.dataset.historyAction === 'close-preview') showPreviewButton('', true);
  });
  void check();
}
