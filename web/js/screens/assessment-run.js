import { installAssessmentClipboardPolicy } from '../assessment-clipboard.js';
import { ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED } from '../config.js';
import { state } from '../state.js';
import { hideAllPanels } from '../router.js';
import { readApiResponse, StaleApiResponseError, fetchWithDeadline as fetch } from '../api.js';
import { showParticipantDialog } from '../components/participant-dialog.js';
import { isRetiredSpecialist, isRetiredSpecialistError, retiredSpecialistMessage } from '../assessment-program.js';
import {
  attachWrittenAssignmentLink, formatWrittenTime, readWrittenEntries, resizeWrittenEditor,
  writtenAssignmentNavigation, writtenProgress, writtenTimeline,
} from './assessment-written-view.js';

const escape = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const answerKinds = ['turn', 'submit'];
const emptyAudience = { allowed: [], default: [] };
const writtenMode = (runtime) => runtime?.execution_contract === 'one_reply_v1';
const submissionMode = (runtime) => runtime?.submission_contract === 'written-submission/1';
const hasAnswerText = (text) => /[^\p{White_Space}\p{Cc}\p{Default_Ignorable_Code_Point}\u2800]/u.test(text);
const writtenMaterials = (as) => as.materials.map(({ title, text, question }) =>
  '<article data-assessment-material class="assessment-document' + (question ? ' assessment-question' : '') + '">' +
  '<h3>' + escape(title) + '</h3><p>' + escape(text) + '</p></article>').join('') +
  '<p class="assessment-reply-to">Адресат — <strong>' + escape(as.reply_to) + '</strong></p>';

const situationContent = (as, written, plannedTotal) => {
  const heading = '<h2>Ситуация ' + (as.position + 1) + (written ? ' из ' + plannedTotal : '') + '</h2>';
  if (written) return heading + writtenMaterials(as);
  const materials = Object.entries(as.materials).map(([id, value]) =>
    '<details data-assessment-material open><summary>' + escape(id) + '</summary><p style="white-space:pre-wrap">' +
    escape(value) + '</p></details>').join('');
  const turns = as.history.filter((entry) => entry.kind === 'turn').map((entry) => {
    const own = entry.author === 'participant';
    const author = own ? 'Вы' : as.actors.find((actor) => actor.id === entry.author)?.name || 'Ведущий';
    return '<li data-assessment-role="' + (own ? 'own' : 'other') + '"><strong>' + escape(author) + '</strong> → ' +
      escape(entry.recipients.join(', ')) + '<p style="white-space:pre-wrap">' + escape(entry.text) + '</p></li>';
  }).join('');
  return heading + '<p data-assessment-material style="white-space:pre-wrap">' + escape(as.scene) +
    '</p><p data-assessment-material style="white-space:pre-wrap">' + escape(as.assignment) +
    '</p><div>' + materials + '</div><ol>' + turns + '</ol>';
};
let generation = 0;
let writtenAssignmentLink;
const detachWrittenAssignmentLink = () => {
  writtenAssignmentLink?.disconnect();
  writtenAssignmentLink = null;
};

const sameEdition = (a, b) => a.revision === b.revision && a.version === b.version;
const sameChoices = (a, b) => answerKinds.every((kind) =>
  a[kind].length === b[kind].length && a[kind].every((id, index) => id === b[kind][index]));
const sameDraft = (a, b) => a.editId === b.editId && a.text === b.text && sameChoices(a.choices, b.choices);

const draftKeyPrefix = 'agent4k.assessmentRunDraft:';
const receiptKeyPrefix = 'agent4k.assessmentRunReceipt:';
let leaveAssessment = () => true;
let hasUnconfirmedInput = () => false;
let confirmWrittenLogout = () => null;
let discardRunConfirmation = () => {};
export const confirmAssessmentNavigation = (trigger) => leaveAssessment(trigger);
window.addEventListener('agent4k:before-logout', (event) => {
  if (hasUnconfirmedInput()) event.detail.unsynced = true;
  event.detail.confirmInAssessment = confirmWrittenLogout;
});

window.addEventListener('agent4k:assessment-context-cleared', () => {
  discardRunConfirmation();
  detachWrittenAssignmentLink();
  document.getElementById('assessment-run-panel')?.replaceChildren();
  try {
    for (const key of Object.keys(window.sessionStorage)) {
      if (key.startsWith(draftKeyPrefix)) window.sessionStorage.removeItem(key);
    }
  } catch { /* Storage may be unavailable. */ }
});

const mountRunPanel = () => {
  discardRunConfirmation();
  detachWrittenAssignmentLink();
  hideAllPanels(); state.currentScreen = 'assessment-run';
  let panel = document.getElementById('assessment-run-panel');
  if (!panel) {
    panel = document.createElement('section'); panel.id = 'assessment-run-panel'; panel.className = 'panel assessment-run-panel';
    document.querySelector('.shell > .app-footer').before(panel);
  }
  panel.classList.remove('assessment-run-written');
  installAssessmentClipboardPolicy(panel,{enabled:ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED,isActive:()=>state.currentScreen==='assessment-run' && !panel.classList.contains('hidden')});
  panel.classList.remove('hidden');
  return panel;
};

export function openRetiredAssessment() {
  // Invalidate all in-flight reads, draft saves and receipt checks before replacing the editor.
  const epoch = ++generation, identityEpoch = state.identityEpoch;
  const panel = mountRunPanel();
  panel.innerHTML = '<h1>Оценка 4К</h1><p role="status"></p><button class="primary-button" data-home>Мои оценки</button>';
  panel.querySelector('[role=status]').textContent = retiredSpecialistMessage;
  panel.querySelector('[data-home]').onclick = async () => {
    const { loadDashboard } = await import('../screen-loaders.js');
    const { openDashboard } = await loadDashboard();
    if (generation === epoch && identityEpoch === state.identityEpoch && state.currentScreen === 'assessment-run') {
      openDashboard({ refresh: true });
    }
  };
}

export async function openAssessmentRun(identity, { assignmentId, prepare = false } = {}) {
  const epoch = ++generation,owner=state.pendingUser?.id,identityEpoch=state.identityEpoch;
  const panel = mountRunPanel();
  window.history.replaceState({ screen: 'assessment-run' }, '', '/?screen=assessment-run&assessment_id=' + encodeURIComponent(identity));
  let model;
  let editor = null;
  let displacedDraft = '';
  let saving = Promise.resolve();
  let pending = null;
  let confirmation = null;
  const stopOpeningClickGuard = () => {
    window.removeEventListener('pointerup', guardOpeningClick, true);
    window.removeEventListener('mousedown', guardOpeningClick, true);
    window.removeEventListener('click', guardOpeningClick, true);
  };
  const guardOpeningClick = (event) => {
    if (event.type === 'pointerup') {
      // Disabled buttons can take focus away without emitting mouse or click events.
      if (event.target.closest?.('[data-command]:disabled')) {
        panel.querySelector('[data-cancel-action]')?.focus({ preventScroll: true });
      }
      return;
    }
    if (event.detail <= 1) {
      stopOpeningClickGuard();
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    if (event.type === 'click') panel.querySelector('[data-cancel-action]')?.focus({ preventScroll: true });
  };
  const discardConfirmation = () => {
    stopOpeningClickGuard();
    const choice = confirmation;
    confirmation = null;
    choice?.navigation?.resolve(false);
  };
  discardRunConfirmation = discardConfirmation;
  let busy = false;
  let notice = '';
  let draftNotice = '';
  let readSequence = 0;
  let appliedRead = 0;
  let unavailable = false;
  let acceptedAnswer = null;
  let acceptedClosure = null;
  let recovery;
  let timelineMarkup = null;
  const recoveryScope = JSON.stringify([String(owner), String(identity)]);
  const recoveryKey = draftKeyPrefix + recoveryScope;
  const receiptKey = receiptKeyPrefix + recoveryScope;
  const persistPendingReceipt = (request) => {
    const { request_id, kind, confirmation, situation_id, expected_position, expected_revision, expected_state } = request;
    try {
      // On reauthentication only receipt lookup survives, without input or a replayable body.
      window.sessionStorage.setItem(receiptKey, JSON.stringify({ assignmentId: model.assignment_id,
        request: { request_id, kind, confirmation, situation_id, expected_position, expected_revision, expected_state } }));
    } catch { /* Storage may be unavailable. */ }
  };
  const clearPendingReceipt = (request) => {
    try {
      const saved = JSON.parse(window.sessionStorage.getItem(receiptKey));
      if (saved?.request?.request_id === request.request_id) window.sessionStorage.removeItem(receiptKey);
    } catch { /* Storage may be unavailable. */ }
  };
  const persist = () => {
    if (!current()) return;
    try {
      if (!editor?.dirty && !pending && !displacedDraft) {
        window.sessionStorage.removeItem(recoveryKey);
        return true;
      }
      const local = editor?.dirty ? {
        situationId: editor.situationId, text: editor.text, choices: editor.choices, editId: editor.editId,
        base: editor.base, issue: editor.issue, conflictShown: editor.conflictShown, attempt: editor.attempt,
      } : null;
      window.sessionStorage.setItem(recoveryKey, JSON.stringify({
        assignmentId: model.assignment_id, editor: local, pending, displacedDraft,
      }));
      return true;
    } catch { return false; }
  };
  const current = () => epoch === generation && state.pendingUser?.id===owner && state.identityEpoch===identityEpoch && state.currentScreen === 'assessment-run' && !panel.classList.contains('hidden');
  hasUnconfirmedInput = () => current() && Boolean(editor?.dirty || displacedDraft || pending?.body);
  const confirmNavigation = (trigger, body, title, label) => {
    if (confirmation) closeConfirmation();
    return new Promise(resolve => openConfirmation('leave', null, { trigger, body, title, label, resolve }));
  };
  confirmWrittenLogout = (trigger, body) => current() && submissionMode(model)
    ? confirmNavigation(trigger, body + (model.state === 'active' ? ' Время на ответ продолжит идти.' : ''),
      'Выйти из кабинета?', 'Выйти') : null;
  leaveAssessment = async (trigger) => {
    if (!hasUnconfirmedInput()) return true;
    const recoverable = persist();
    const body = recoverable
      ? 'Сервер ещё не подтвердил последние изменения. Они сохранены в этой вкладке. Время оценки продолжит идти.'
      : 'Последние изменения не сохранены. Скопируйте текст перед уходом. Время оценки продолжит идти.';
    if (submissionMode(model)) {
      return confirmNavigation(trigger, body, 'Покинуть ситуацию?', 'Покинуть ситуацию');
    }
    const confirmed = await showParticipantDialog(trigger, {
      title: 'Покинуть ситуацию?',
      body,
      cancel: 'Остаться',
      confirm: 'Покинуть ситуацию',
    });
    return confirmed && current();
  };
  const url = '/users/assessment/' + encodeURIComponent(identity) + '/runtime';
  const active = () => current() && !unavailable;
  const requireActive = () => {
    if (!active()) throw new StaleApiResponseError();
  };
  const api = async (suffix = '', options = {}) => {
    requireActive();
    try {
      const response = await fetch(url + suffix, {
        credentials: 'same-origin', ...options, headers: { 'Content-Type': 'application/json' },
      });
      requireActive();
      return await readApiResponse(response, 'Не удалось прочитать состояние оценки.', { isCurrent: active });
    } finally {
      requireActive();
    }
  };
  const verifyIdentity = (next) => {
    const expectedAssignment = assignmentId ?? model?.assignment_id;
    if (next.assessment_id !== identity || (expectedAssignment != null && next.assignment_id !== expectedAssignment)) {
      throw new Error('Получено состояние другого назначения.');
    }
    return next;
  };
  const feedback = (text) => { if (!current()) return; const element = panel.querySelector('[role=status]'); if (element) element.textContent = text; };
  const allowed = (kind) => !acceptedClosure && Array.isArray(model?.allowed_actions) && model.allowed_actions.includes(kind) &&
    (kind !== 'retry' || Boolean(model.retry_target &&
      model.retry_target.situation_id === model.current_situation?.situation_id));
  const audienceOptions = (as, kind) => as?.recipient_options?.[kind] ?? emptyAudience;
  const invalidAudience = (kind) => editor?.choices[kind].some((id) => !audienceOptions(model.current_situation, kind).allowed.includes(id));
  const conflictBlocks = (kind) => editor?.issue && [...answerKinds, 'skip', 'finish'].includes(kind);
  const canSend = (kind) => allowed(kind) && !busy && !pending && !conflictBlocks(kind) &&
    (!answerKinds.includes(kind) || Boolean(editor && !invalidAudience(kind)));
  const canResolve = () => editor?.issue === 'conflict' && !busy && !editor.inFlight && !pending?.request.expected_state;
  const audienceName = (as, kind, id) => id === 'participant'
    ? (kind === 'turn' ? 'Себе' : 'Письменный итог')
    : as?.actors.find((item) => item.id === id)?.name || id;
  const syncConflict = () => {
    const box = panel.querySelector('[data-draft-conflict]');
    if (!box) return;
    const visible = editor.issue === 'conflict' || (editor.issue === 'checking' && editor.conflictShown);
    box.classList.toggle('hidden', !visible);
    if (!visible) return;
    const as = model.current_situation;
    const saved = draftSnapshot(as);
    for (const [kind, value] of [['local', editor], ['saved', saved]]) {
      const area = box.querySelector('[data-draft-variant="' + kind + '"]');
      area.querySelector('[data-draft-text]').textContent = value.text || 'Текст отсутствует.';
      for (const action of writtenMode(model) ? [] : answerKinds) {
        area.querySelector('[data-draft-recipients="' + action + '"]').textContent =
          value.choices[action].map((id) => audienceName(as, action, id)).join(', ') || 'Нет';
      }
    }
    for (const button of box.querySelectorAll('[data-draft-choice]')) {
      button.disabled = !canResolve();
    }
  };
  const syncControls = () => {
    if (!current()) return;
    for (const button of panel.querySelectorAll('[data-command]')) {
      button.disabled = Boolean(confirmation) || !canSend(button.dataset.command);
      if (button.hasAttribute('data-written-optional')) button.hidden = !allowed(button.dataset.command);
    }
    for (const kind of answerKinds) {
      panel.querySelector(`[data-audience="${kind}"] [data-audience-warning]`)?.classList.toggle('hidden', !invalidAudience(kind));
    }
    const previous = panel.querySelector('[data-pending-command]');
    previous.classList.toggle('hidden', !pending);
    previous.querySelector('[data-receipt]').disabled = busy;
    const withdrawDelivery = previous.querySelector('[data-withdraw-delivery]');
    withdrawDelivery.classList.toggle('hidden', !pending?.request.expected_state);
    withdrawDelivery.disabled = busy;
    const input = panel.querySelector('[data-answer-editor] textarea');
    if (input) input.readOnly = Boolean(pending?.request.expected_state);
    const retryDelivery = previous.querySelector('[data-retry-delivery]');
    retryDelivery.classList.toggle('hidden', !pending?.body);
    retryDelivery.disabled = busy || Boolean(pending && conflictBlocks(pending.request.kind));
    if (pending) {
      const { request } = pending;
      const answer = pending.body && answerKinds.includes(request.kind);
      const as = model.current_situation;
      previous.querySelector('[data-pending-preview]').classList.toggle('hidden', !answer);
      if (answer) {
        previous.querySelector('h3').textContent = request.kind === 'turn' ? 'Предыдущая отправка хода' : 'Предыдущая сдача итога';
        previous.querySelector('[data-pending-text]').textContent = request.text || 'Текст отсутствует.';
        const recipients = previous.querySelector('[data-pending-recipients]');
        recipients.closest('dl').hidden = writtenMode(model);
        recipients.textContent = (request.recipients ?? [])
          .map((id) => audienceName(as?.situation_id === request.situation_id ? as : null, request.kind, id)).join(', ') || 'Нет';
      }
    }
    syncConflict();
    const draftStatus = editor?.issue === 'checking' ? 'Уточняем сохранённый черновик. Отправка приостановлена.'
      : editor?.issue === 'conflict' ? 'Черновик изменился. Выберите вариант, чтобы продолжить отправку.' : draftNotice;
    feedback([notice, model?.status_message, editor?.issue && draftNotice, draftStatus].filter(Boolean).join(' '));
  };
  const timer = () => {
    const label = panel.querySelector('[data-timer]');
    label.textContent = panel.classList.contains('assessment-run-written') ? formatWrittenTime(model.remaining_seconds) :
      'Осталось ' + Math.ceil(model.remaining_seconds / 60) + ' мин.' +
        (model.calendar_deadline ? ' Срок: ' + new Date(model.calendar_deadline).toLocaleString('ru-RU') : ' Время начнётся при открытии первой ситуации.');
  };
  const renderAudience = (as, kind, legend) => {
    const options = audienceOptions(as, kind).allowed;
    if (!options.length && !invalidAudience(kind)) return '';
    const fields = options.map((id) => {
      const name = audienceName(as, kind, id);
      return '<label><input type="checkbox" value="' + escape(id) + '" ' +
        (editor.choices[kind].includes(id) ? 'checked' : '') + '>' + escape(name) + '</label>';
    }).join('');
    return '<fieldset data-audience="' + kind + '"><legend>' + legend + '</legend>' + fields +
      '<div class="hidden" data-audience-warning><p>Прежний список недоступен. Выберите получателей заново.</p>' +
      '<button class="ghost-button" data-clear-audience>Очистить прежний выбор</button></div></fieldset>';
  };
  const conflictMarkup = () => '<section class="hidden assessment-draft-conflict" data-draft-conflict aria-label="Конфликт черновика">' +
    '<div class="assessment-draft-variants">' + [['local', 'Ваш вариант'], ['saved', 'Сохранённый вариант']].map(([kind, title]) =>
      '<div data-draft-variant="' + kind + '"><h3>' + title + '</h3><p data-draft-text></p>' +
      (writtenMode(model) ? '' : '<dl><dt>Адресаты хода</dt><dd data-draft-recipients="turn"></dd>' +
      '<dt>Получатели итога</dt><dd data-draft-recipients="submit"></dd></dl>') + '</div>').join('') + '</div>' +
    '<button class="ghost-button" data-draft-choice="local">Оставить мой вариант</button>' +
    '<button class="ghost-button" data-draft-choice="saved">Использовать сохранённый вариант</button></section>';
  const actionScope = (kind) => JSON.stringify([model.state, model.position,
    model.current_situation?.situation_id, model.current_situation?.revision,
    ...(kind === 'finish' && submissionMode(model) ? [model.accepted_answers, model.planned_total] : [])]);
  const confirmationCurrent = (choice) => choice.scope === actionScope(choice.kind) &&
    (choice.navigation ? active() : canSend(choice.kind)) && choice.editId === editor?.editId;
  const closeConfirmation = ({ restoreFocus = false, acceptNavigation = false } = {}) => {
    stopOpeningClickGuard();
    const choice = confirmation;
    confirmation = null;
    panel.querySelector('[data-action-confirmation]').hidden = true;
    const controls = panel.querySelector('[data-answer-editor]');
    if (controls) controls.hidden = false;
    syncControls();
    choice?.navigation?.resolve(acceptNavigation && current());
    if (!restoreFocus || !choice) return;
    if (choice.input) {
      choice.input.setSelectionRange(...choice.selection);
      choice.input.scrollTop = choice.inputScroll;
    }
    const restoreTrigger = choice.navigation || (choice.kind === 'finish' && !submissionMode(model));
    const focus = restoreTrigger ? choice.trigger : choice.input ?? choice.trigger;
    focus?.focus({ preventScroll: true });
    const materials = panel.querySelector('.assessment-run-history');
    if (materials) materials.scrollTop = choice.materialScroll;
    window.scrollTo(...choice.pageScroll);
  };
  const openConfirmation = (kind, text = null, navigation = null, openedByPointer = false) => {
    let title, description, label;
    let cancelLabel = navigation ? 'Остаться' : 'Отмена';
    if (navigation) {
      ({ title, body: description, label } = navigation);
    } else if (kind === 'finish') {
      title = 'Завершить оценку досрочно?';
      label = 'Завершить оценку';
      if (submissionMode(model)) {
        const accepted = model.accepted_answers;
        if (!Number.isSafeInteger(accepted) || accepted < 0 ||
            !Number.isSafeInteger(model.planned_total) || accepted > model.planned_total) {
          panel.querySelector('[data-refresh]').hidden = false;
          feedback('Число принятых ответов пока недоступно. Проверьте состояние оценки.');
          return;
        }
        description = 'Ответов с текстом принято: ' + accepted + ' из ' + model.planned_total + '. ' +
          (accepted === 0 ? 'Нет принятых ответов. Баллов не будет.' : 'Принятые ответы будут учтены в результате.') +
          ' Вернуться к оценке после завершения нельзя.';
        cancelLabel = 'Продолжить оценку';
        label = 'Завершить досрочно';
      } else {
        description = 'Будут сохранены уже предъявленные ситуации и ответы.';
      }
      if (writtenMode(model) && editor) {
        description += ' Черновик текущей ситуации не будет засчитан как ответ.';
      } else if (editor?.dirty) {
        description += ' Несохранённые изменения черновика будут потеряны.';
      }
    } else if (kind === 'skip') {
      title = 'Пропустить ситуацию?';
      description = 'Черновик не будет считаться ответом. Вернуться к ситуации после пропуска нельзя.';
      label = 'Пропустить ситуацию';
    } else {
      title = 'Сдать ситуацию без текста?';
      description = 'По этой ситуации не будет оценки. Вернуться к ответу после сдачи нельзя.';
      label = 'Сдать без текста';
      if (submissionMode(model)) {
        cancelLabel = 'Вернуться к ответу';
        if (model.position === model.planned_total - 1) {
          description += ' Это последняя ситуация. Сбор ответов закончится.';
        }
      }
    }
    const input = panel.querySelector('[data-answer-editor] textarea');
    confirmation = { kind, text, input, navigation, editId: editor?.editId, scope: actionScope(kind),
      trigger: navigation?.trigger ?? panel.querySelector('[data-command="' + kind + '"]'),
      selection: input ? [input.selectionStart, input.selectionEnd, input.selectionDirection] : null,
      inputScroll: input?.scrollTop, materialScroll: panel.querySelector('.assessment-run-history')?.scrollTop,
      pageScroll: [window.scrollX, window.scrollY] };
    const controls = panel.querySelector('[data-answer-editor]');
    if (controls) controls.hidden = true;
    const area = panel.querySelector('[data-action-confirmation]');
    area.querySelector('h2').textContent = title;
    area.querySelector('p').textContent = description;
    area.querySelector('[data-confirm-action]').textContent = label;
    area.querySelector('[data-cancel-action]').textContent = cancelLabel;
    area.hidden = false;
    syncControls();
    area.querySelector('[data-cancel-action]').focus({ preventScroll: true });
    if (openedByPointer) {
      // Another click in the same gesture may land outside the replaced editor.
      window.addEventListener('pointerup', guardOpeningClick, true);
      window.addEventListener('mousedown', guardOpeningClick, true);
      window.addEventListener('click', guardOpeningClick, true);
    }
  };
  const confirmAction = (event) => {
    // The second click on the original action can land on the newly shown button.
    if (event.detail > 1) return;
    const choice = confirmation;
    if (!choice) return;
    if (!confirmationCurrent(choice)) {
      closeConfirmation({ restoreFocus: true });
      feedback('Состояние оценки изменилось. Проверьте текущий шаг.');
      return;
    }
    closeConfirmation({ acceptNavigation: true });
    if (!choice.navigation) void deliverCommand(choice.kind, choice.text);
  };
  const updateWrittenView = (history, markup, as, structured) => {
    if (markup !== timelineMarkup) {
      const thread = structured ? history.querySelector('.assessment-written-thread') : history;
      const disclosed = new Set([...thread.querySelectorAll('details[open]')].map((node) => node.dataset.writtenId));
      const focused = document.activeElement?.closest('details')?.dataset.writtenId;
      const focusedAssignment = thread.contains(document.activeElement) &&
        document.activeElement.matches('[data-written-kind="assignment"]');
      const scrollTop = history.scrollTop;
      thread.innerHTML = markup;
      for (const details of thread.querySelectorAll('details')) {
        details.open = disclosed.has(details.dataset.writtenId);
        if (details.dataset.writtenId === focused) details.querySelector('summary').focus({ preventScroll: true });
      }
      if (focusedAssignment) thread.querySelector('[data-written-kind="assignment"]')?.focus({ preventScroll: true });
      history.scrollTop = scrollTop;
      timelineMarkup = markup;
    }
    const progress = panel.querySelector('.assessment-written-progress');
    if (progress && progress.dataset.plannedTotal !== String(model.planned_total)) {
      progress.outerHTML = writtenProgress(as.position, model.planned_total);
    }
    const planLabel = panel.querySelector('[data-written-plan]');
    if (planLabel) planLabel.textContent = 'Ситуаций в плане: ' + model.planned_total;
    const field = panel.querySelector('textarea');
    if (field.value !== editor.text) {
      const { selectionStart, selectionEnd, selectionDirection, scrollTop } = field;
      field.value = editor.text;
      if (structured) resizeWrittenEditor(field);
      field.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
      field.scrollTop = scrollTop;
    }
    timer();
    syncControls();
    if (structured) writtenAssignmentLink?.update();
  };
  const render = () => {
    if (!current()) return;
    const as = model.current_situation;
    const active = !acceptedClosure && model.state === 'active' && as?.state === 'active';
    const previousHistory = panel.querySelector('.assessment-run-history');
    const sameSituation = active && previousHistory?.dataset.situationId === String(as.situation_id);
    if (confirmation) {
      if (confirmationCurrent(confirmation)) {
        timer();
        syncControls();
        return;
      }
      if (sameSituation) closeConfirmation({ restoreFocus: true });
      else discardConfirmation();
      notice = 'Состояние оценки изменилось. Проверьте текущий шаг.';
    }
    const scrollTop = sameSituation ? previousHistory.scrollTop : 0;
    const disclosures = sameSituation ? [...previousHistory.querySelectorAll('details')].map(item => item.open) : [];
    const wasAtEnd = sameSituation && scrollTop > 0 &&
      previousHistory.scrollHeight - previousHistory.clientHeight - scrollTop <= 1;
    const written = writtenMode(model);
    const writtenActive = active && written;
    const entries = writtenActive ? readWrittenEntries(as) : null;
    const structured = Boolean(entries);
    const markup = structured ? writtenTimeline(entries) :
      writtenActive ? situationContent(as, true, model.planned_total) : null;
    const sameWritten = sameSituation && markup !== null && timelineMarkup !== null;
    if (sameWritten && panel.classList.contains('assessment-run-written') === structured) {
      updateWrittenView(previousHistory, markup, as, structured);
      return;
    }
    const previousEditor = sameWritten ? panel.querySelector('textarea') : null;
    const editorFocused = previousEditor && document.activeElement === previousEditor;
    detachWrittenAssignmentLink();
    panel.classList.toggle('assessment-run-written', structured);
    timelineMarkup = markup;
    const opening = model.position === 0 ? 'start' : 'next';
    const instructions = written && !acceptedClosure && !model.position && !active && !model.waiting_for_result
      ? '<p>На все ситуации отведено ' + Math.ceil(model.timing.time_budget_seconds / 60) +
        ' мин. Прочитайте материалы и напишите одно сообщение. До сдачи его можно менять. Ответов от собеседника не будет.</p>'
      : '';
    let completion = '<h2>Ответы сохранены</h2>';
    if (submissionMode(model)) {
      completion = '<h2>Оценка завершена</h2>';
      if (Number.isSafeInteger(model.accepted_answers)) {
        completion += '<p>Ответов с текстом принято: ' + model.accepted_answers + ' из ' + model.planned_total + '.</p>';
      }
    } else if (written && model.close_reason === 'route_completed') {
      completion = '<h2>Сдано ситуаций — ' + model.position + ' из ' + model.planned_total + '</h2>';
    }
    const heading = structured ? writtenProgress(as.position, model.planned_total) :
      '<h1>Оценка 4К</h1><p' + (writtenActive ? ' data-written-plan' : '') + '>Ситуаций в плане: ' +
      model.planned_total + '</p><p data-timer></p>';
    const submit = '<button class="primary-button" data-command="submit" ' + (allowed('submit') ? '' : 'disabled') + '>Сдать итог ситуации</button>';
    const composer = structured ? '<div class="assessment-written-composer">' +
      '<label class="assessment-written-input"><span class="assessment-written-input-label">Ваш ответ</span>' +
      '<textarea rows="1" maxlength="100000" placeholder="Напишите ответ…"></textarea></label>' + submit + '</div>' + conflictMarkup() :
      active ? '<label>Ваш ответ<textarea rows="6" maxlength="100000"></textarea></label>' +
        (written ? '' : renderAudience(as, 'turn', 'Адресаты хода') + renderAudience(as, 'submit', 'Получатели итога')) +
        conflictMarkup() + (written ? '' : '<button class="ghost-button" data-command="turn" ' + (allowed('turn') ? '' : 'disabled') + '>Отправить</button>') +
        submit : '';
    const optionalAction = writtenActive ? ' data-written-optional' : '';
    const skip = writtenActive || allowed('skip')
      ? '<button class="ghost-button" data-command="skip"' + optionalAction + '>Пропустить ситуацию</button>'
      : '';
    const controls = '<div data-answer-editor>' + composer + skip + '</div>';
    const finish = structured
      ? '<button type="button" class="assessment-written-finish" data-command="finish" data-written-optional>Завершить оценку досрочно</button>'
      : writtenActive || allowed('finish')
        ? '<button data-command="finish"' + optionalAction + '>Завершить оценку с сохранёнными ответами</button>'
        : '';
    const retry = writtenActive || allowed('retry')
      ? '<button data-command="retry"' + optionalAction + '>Повторить обработку сохранённого шага</button>'
      : '';
    panel.innerHTML = heading + '<p role="status" aria-live="polite"></p>' +
      instructions +
      (model.waiting_for_result ? completion + '<p>Ожидаем результаты оценки.</p><button class="primary-button" data-result>Перейти к результату</button>' :
        active ? '<div class="assessment-run-history app-chat-history" role="region" aria-label="Материалы и история ситуации" tabindex="0" data-situation-id="' +
          escape(as.situation_id) + '">' + (structured ? '<div class="assessment-written-thread">' + markup + '</div>' :
            markup ?? situationContent(as, false, model.planned_total)) +
          '</div>' + (structured ? writtenAssignmentNavigation : '') + '<div class="assessment-run-controls">' + controls :
          (model.state === 'between' && !model.status_message ? '<p>Перерыв. Таймер ответов остановлен.</p>' : '') +
          (model.state === 'planned' ? '<button data-prepare>Перейти к подготовке</button>' : '') +
          (allowed(opening) ? '<button data-command="' + opening + '">Открыть ситуацию</button>' : '')) +
      '<section data-action-confirmation hidden aria-labelledby="assessment-action-title">' +
      '<h2 id="assessment-action-title"></h2><p></p><button class="primary-button" data-confirm-action></button>' +
      '<button class="ghost-button" data-cancel-action>Отмена</button></section>' +
      finish + retry +
      '<section class="hidden assessment-pending-command" data-pending-command aria-label="Предыдущая отправка">' +
      '<div data-pending-preview><h3>Предыдущая отправка</h3><p data-pending-text></p>' +
      '<dl><dt>Адресаты</dt><dd data-pending-recipients></dd></dl></div>' +
      '<button class="ghost-button" data-receipt>Проверить отправку</button>' +
      '<button class="hidden ghost-button" data-withdraw-delivery>Отменить неподтверждённое действие</button>' +
      '<button class="ghost-button" data-retry-delivery>Повторить предыдущую отправку</button></section>' +
      '<button class="ghost-button" data-refresh' + (structured ? ' hidden' : '') + '>Проверить состояние</button>' +
      (displacedDraft ? '<details class="assessment-document"><summary>Несохранённый текст закрытой ситуации</summary><p>' +
        escape(displacedDraft) + '</p></details>' : '') + (active ? '</div>' : '');
    if (sameSituation) {
      const history = panel.querySelector('.assessment-run-history');
      history.querySelectorAll('details').forEach((item, index) => {
        if (index in disclosures) item.open = disclosures[index];
      });
      history.scrollTop = wasAtEnd ? history.scrollHeight : scrollTop;
    }
    timer();
    syncControls();
    panel.querySelector('[data-prepare]')?.addEventListener('click', () => void runExclusive(preparePlanned));
    panel.querySelector('[data-result]')?.addEventListener('click', async () => {
      const { loadProcessing } = await import('../screen-loaders.js');
      const { openProcessing } = await loadProcessing();
      if (current()) openProcessing({ assessmentId: identity, confirmedCollection: { collection_status: 'collection_closed', close_reason: model.close_reason } });
    });
    panel.querySelector('[data-refresh]').onclick = () => { void refresh(); };
    panel.querySelector('[data-receipt]').onclick = () => { if (pending) void runExclusive(() => verifyReceipt()); };
    panel.querySelector('[data-withdraw-delivery]').onclick = () => {
      if (pending?.request.expected_state) void runExclusive(withdrawDelivery);
    };
    panel.querySelector('[data-retry-delivery]').onclick = () => {
      if (pending?.body && !conflictBlocks(pending.request.kind)) void runExclusive(() => verifyReceipt(true));
    };
    panel.querySelector('[data-confirm-action]').onclick = confirmAction;
    panel.querySelector('[data-cancel-action]').onclick = event => {
      if (event.detail <= 1) closeConfirmation({ restoreFocus: true });
    };
    panel.onkeydown = event => {
      if (confirmation && event.key === 'Escape') closeConfirmation({ restoreFocus: true });
    };
    panel.querySelectorAll('[data-command]').forEach((button) => {
      button.onclick = (event) => { void command(button.dataset.command, event.detail > 0); };
    });
    panel.querySelectorAll('[data-draft-choice]').forEach((button) => {
      button.onclick = () => { void resolveDraft(button.dataset.draftChoice); };
    });
    const textarea = panel.querySelector('textarea');
    if (textarea) {
      textarea.value = editor.text;
      if (structured) resizeWrittenEditor(textarea);
      if (previousEditor) {
        textarea.setSelectionRange(previousEditor.selectionStart, previousEditor.selectionEnd, previousEditor.selectionDirection);
        textarea.scrollTop = previousEditor.scrollTop;
        if (editorFocused) textarea.focus({ preventScroll: true });
      }
      textarea.addEventListener('input', () => {
        if (structured) resizeWrittenEditor(textarea);
        save();
      });
    }
    if (structured) {
      writtenAssignmentLink = attachWrittenAssignmentLink(
        panel.querySelector('.assessment-run-history'), panel.querySelector('[data-written-assignment-link]'),
      );
    }
    for (const group of panel.querySelectorAll('[data-audience]')) {
      const kind = group.dataset.audience;
      group.addEventListener('change', () => save(kind));
      group.querySelector('[data-clear-audience]').onclick = () => {
        for (const field of group.querySelectorAll('input[type=checkbox]:checked')) field.checked = false;
        save(kind);
      };
    }
  };
  const contentKey = (value) => JSON.stringify([
    value.state, value.position, value.planned_total, value.pending_action,
    value.allowed_actions, value.status_message, value.retry_target,
    value.current_situation?.situation_id, value.current_situation?.state, value.current_situation?.revision,
    value.current_situation?.draft?.version, value.current_situation?.recipient_options,
    value.execution_contract, value.submission_contract, value.accepted_answers, value.current_situation?.reply_to,
    value.current_situation?.history?.map((x) => x.id), value.current_situation?.materials, value.current_situation?.presentation,
  ]);
  const showUnavailable = (error) => {
    const retired = isRetiredSpecialistError(error);
    if (!current() || (!retired && ![401, 403, 404].includes(error.status))) return false;
    unavailable = true;
    pending = null;
    editor = null;
    displacedDraft = '';
    notice = '';
    draftNotice = '';
    persist();
    if (retired) {
      openRetiredAssessment();
      return true;
    }
    if (!model) {
      feedback('Оценка недоступна.');
      return true;
    }
    model = { ...model, state: 'unavailable', current_situation: null, pending_action: null,
      waiting_for_result: false, allowed_actions: [], retry_target: null, status_message: 'Оценка недоступна.' };
    render();
    return true;
  };
  const reflectsClosure = (view, request) => (view.state === 'collection_closed' && view.waiting_for_result) ||
    (request.kind !== 'finish' && view.position > request.expected_position &&
      view.current_situation?.situation_id !== request.situation_id);
  const applyModel = (next, reading, afterAcceptedAction) => {
    if (!active() || reading <= appliedRead || (acceptedClosure &&
        (next.assignment_id !== model.assignment_id || !submissionMode(next) || !reflectsClosure(next, acceptedClosure)))) return;
    const before = model?.current_situation;
    const after = next.current_situation;
    if (model && (next.position < model.position ||
        (model.waiting_for_result && !next.waiting_for_result) ||
        (!next.waiting_for_result && next.position === model.position && before &&
          (after?.situation_id !== before.situation_id || after.revision < before.revision)))) return;
    if (before && after?.situation_id === before.situation_id && after.revision === before.revision &&
        (after.draft?.version ?? 0) < (before.draft?.version ?? 0)) {
      after.draft = before.draft;
    }
    appliedRead = reading;
    if (!model) restoreRecovery(next);
    const localDraft = editor?.dirty ? editor : recovery?.editor;
    const request = pending?.request;
    const shownWithReceipt = request?.situation_id === localDraft?.situationId && request?.text === localDraft?.text;
    if (!afterAcceptedAction && submissionMode(next) && localDraft?.text &&
        (next.state !== 'active' || after?.state !== 'active' || after.situation_id !== localDraft.situationId)) {
      // The pending request already holds this text. Show it as unsaved only after rejection.
      if (shownWithReceipt) pending.holdLocalText = true;
      else displacedDraft = localDraft.text;
      if (recovery?.editor === localDraft) recovery.editor = null;
    }
    const changed = !model || acceptedClosure || contentKey(next) !== contentKey(model);
    if (model) next.remaining_seconds = Math.min(model.remaining_seconds, next.remaining_seconds);
    acceptedClosure = null;
    model = next;
    const editorChanged = syncEditor(reading);
    if (changed || editorChanged) render();
    else { timer(); syncControls(); }
    return true;
  };
  const readModel = async ({ afterAcceptedAction = false } = {}) => {
    if (unavailable) return;
    const reading = ++readSequence;
    try {
      return applyModel(verifyIdentity(await api('', { cache: 'no-store' })), reading, afterAcceptedAction);
    } catch (error) {
      if (!current() || showUnavailable(error) || reading <= appliedRead || unavailable) return;
      throw error;
    }
  };
  const refresh = async () => {
    if (busy || !current() || unavailable) return;
    try {
      if (await readModel() && panel.classList.contains('assessment-run-written')) {
        panel.querySelector('[data-refresh]').hidden = true;
      }
    }
    catch {
      if (panel.classList.contains('assessment-run-written')) panel.querySelector('[data-refresh]').hidden = false;
      if (editor?.issue) {
        draftNotice = 'Не удалось прочитать состояние оценки.';
        syncControls();
      } else {
        feedback('Не удалось прочитать состояние оценки. Проверьте соединение и повторите попытку.');
      }
    }
  };
  const readText = () => panel.querySelector('textarea')?.value ?? '';
  const readRecipients = (kind) => [...panel.querySelectorAll(`[data-audience="${kind}"] input[type=checkbox]:checked`)].map((field) => field.value);
  const draftSnapshot = (as, stored = as.draft ?? {}) => ({
    situationId: as.situation_id, revision: as.revision, version: stored.version ?? 0,
    text: stored.text ?? '', editId: stored.edit_id ?? null,
    hasChoices: writtenMode(model) || answerKinds.every((kind) => Array.isArray(stored.recipient_choices?.[kind])),
    choices: Object.fromEntries(answerKinds.map((kind) => [kind,
      stored.recipient_choices?.[kind] ?? stored.recipients ?? audienceOptions(as, kind).default])),
  });
  const adoptDraft = (draft, saved) => {
    Object.assign(draft, { text: saved.text, choices: saved.choices, editId: saved.editId, base: saved,
      dirty: false, issue: null, conflictShown: false, attempt: null, clearedRevision: null });
    draftNotice = '';
    persist();
  };
  const syncEditor = (reading = Infinity) => {
    const as = model.current_situation;
    if (model.state !== 'active' || as?.state !== 'active') {
      editor = null;
      acceptedAnswer = null;
      draftNotice = '';
      persist();
      return false;
    }
    const saved = draftSnapshot(as);
    if (editor?.situationId !== saved.situationId) {
      const local = recovery?.editor;
      recovery = null;
      editor = { ...saved, base: saved, dirty: false, issue: null, attempt: null };
      if (local?.situationId === saved.situationId) Object.assign(editor, local, { dirty: true });
      draftNotice = editor.dirty && !editor.issue ? 'Черновик пока не сохранён.' : '';
      if (!editor.dirty) { persist(); return true; }
    }
    const draft = editor;
    if (draft.issue === 'checking' && reading <= draft.checkAfter) return false;
    if (!draft.dirty) {
      const awaitingAnswer = pending?.request.situation_id === as.situation_id && pending.request.text;
      if (awaitingAnswer || draft.clearedRevision === as.revision || sameEdition(draft.base, saved)) return false;
      adoptDraft(draft, saved);
      return true;
    }

    if (saved.hasChoices && saved.editId && sameDraft(saved, draft)) {
      adoptDraft(draft, saved);
      return true;
    }
    // A verified command can carry forward an unchanged draft or consume its own
    // edit. Neither server update grants permission to replace a different draft.
    const request = acceptedAnswer?.request;
    const carried = saved.revision > draft.base.revision &&
      saved.version - draft.base.version === saved.revision - draft.base.revision && sameDraft(saved, draft.base);
    const consumed = request?.situation_id === as.situation_id && saved.revision > draft.base.revision &&
      saved.revision === request.expected_revision + 1 && !saved.editId && !saved.text && (saved.version === request.draft_version + 1 ||
        acceptedAnswer.draftWasInFlight && saved.version === request.draft_version + 2);
    if ((draft.attempt && saved.hasChoices && saved.editId && sameDraft(saved, draft.attempt)) ||
        consumed || (carried && draft.issue !== 'conflict')) {
      draft.base = saved;
      draft.attempt = null;
      draft.issue = null;
      draft.conflictShown = false;
      draftNotice = '';
      persist();
      queueDraft(draft);
    } else if (!sameEdition(draft.base, saved)) {
      draft.issue = 'conflict';
      draft.conflictShown = true;
      draftNotice = '';
      persist();
    }
    return false;
  };
  const writeDraft = async (draft, base) => {
    const value = { text: draft.text, choices: draft.choices, editId: draft.editId };
    draft.attempt = value;
    draft.inFlight = true;
    persist();
    syncControls();
    try {
      const saved = await api('/' + draft.situationId + '/draft', {
        method: 'PUT', body: JSON.stringify({ text: value.text,
          ...(writtenMode(model) ? {} : { recipients: value.choices.turn, recipient_choices: value.choices }),
          edit_id: value.editId, expected_revision: base.revision,
          expected_version: base.version }),
      });
      if (!active() || editor !== draft) return;
      const as = model.current_situation;
      if (as.revision !== base.revision || draft.clearedRevision === base.revision ||
          (as.draft?.version ?? 0) > saved.version) return;
      const confirmed = draftSnapshot(as, saved);
      if (saved.version !== base.version + 1 || !confirmed.hasChoices || !sameDraft(confirmed, value)) {
        throw new Error('Черновик пока не подтверждён.');
      }
      as.draft = saved;
      syncEditor();
    } catch (error) {
      if (!current() || editor !== draft || showUnavailable(error) || !draft.dirty ||
          draft.base.revision > base.revision) return;
      if (error.status === 409) {
        draft.issue = 'checking';
        draft.checkAfter = readSequence;
        draftNotice = '';
        persist();
        syncControls();
        // Runtime reads do not depend on the save queue or the command lock.
        void readModel().catch(() => {
          if (!active() || editor !== draft || !draft.issue) return;
          draftNotice = 'Не удалось прочитать состояние оценки.';
          syncControls();
        });
      } else {
        draftNotice = 'Черновик пока не сохранён.';
      }
    } finally {
      draft.inFlight = false;
      if (editor === draft) syncControls();
    }
  };
  const queueDraft = (draft) => {
    const editId = draft.editId;
    if (draft.queuedEdit === editId) return;
    draft.queuedEdit = editId;
    const writable = () => current() && !unavailable && editor === draft && draft.dirty &&
      !draft.issue && draft.editId === editId && (!submissionMode(model) || !pending) &&
      model.current_situation.revision === draft.base.revision;
    saving = saving.then(async () => {
      try {
        if (!writable()) return;
        if (draft.attempt) await readModel();
        if (writable()) await writeDraft(draft, draft.base);
      } catch {
        if (active() && editor === draft) {
          draftNotice = 'Черновик пока не сохранён.';
          syncControls();
        }
      } finally {
        if (draft.queuedEdit === editId) draft.queuedEdit = null;
      }
    });
  };
  const save = (kind) => {
    if (!active() || !editor || pending?.request.expected_state) return;
    const text = readText();
    const choices = kind ? { ...editor.choices, [kind]: readRecipients(kind) } : editor.choices;
    if (text === editor.text && sameChoices(choices, editor.choices)) return;
    Object.assign(editor, { text, choices, editId: crypto.randomUUID(), dirty: true });
    persist();
    syncControls();
    if (!editor.issue) queueDraft(editor);
  };
  const resolveDraft = async (choice) => {
    if (!canResolve()) return;
    const draft = editor;
    const shown = draftSnapshot(model.current_situation);
    if (choice === 'local') {
      await runExclusive(() => writeDraft(draft, shown));
      return;
    }
    const editId = draft.editId;
    await runExclusive(async () => {
      if (!await readModel() || !active() || editor !== draft || draft.issue !== 'conflict' || editId !== draft.editId) return;
      const fresh = draftSnapshot(model.current_situation);
      if (!sameEdition(shown, fresh)) return;
      adoptDraft(draft, fresh);
      render();
    });
  };
  const matchesSentAnswer = ({ request }) => editor && editor.situationId === request.situation_id &&
    editor.editId === (request.draft_edit_id ?? null) && editor.text === request.text &&
    editor.choices[request.kind].length === (request.recipients?.length ?? 0) &&
    editor.choices[request.kind].every((id) => request.recipients.includes(id));
  const accepted = async (sent, projection) => {
    if (!active() || pending !== sent) return;
    pending = null;
    const { request } = sent;
    clearPendingReceipt(request);
    notice = request.kind === 'skip' ? 'Ситуация пропущена.' :
      writtenMode(model) && request.kind === 'submit'
        ? ((request.confirmation ? request.confirmation === 'answer' : request.text?.trim())
          ? 'Ответ принят.' : 'Ситуация сдана без текста.') : '';
    if (submissionMode(model) && ['submit', 'skip', 'finish'].includes(request.kind) && !reflectsClosure(model, request)) {
      // The command is accepted even when a fresh projection cannot be read yet.
      // Drop the old editor before a late save or another action can reuse it.
      acceptedClosure = request;
      editor = null;
      acceptedAnswer = null;
      draftNotice = '';
      const reading = ++readSequence;
      if (!(projection?.assessment_id === identity && projection.assignment_id === model.assignment_id &&
          Array.isArray(projection.allowed_actions) && Number.isFinite(projection.remaining_seconds) &&
          applyModel(projection, reading, true))) {
        appliedRead = reading;
        render();
      }
    } else if (request.text && editor?.situationId === request.situation_id) {
      acceptedAnswer = sent;
      if (matchesSentAnswer(sent)) {
        Object.assign(editor, { text: '', editId: null, dirty: false, issue: null, conflictShown: false,
          attempt: null, clearedRevision: request.expected_revision });
        draftNotice = '';
        render();
      }
    }
    persist();
    try { await readModel({ afterAcceptedAction: true }); }
    catch {
      if (active()) notice = [notice, 'Не удалось обновить состояние оценки.'].filter(Boolean).join(' ');
    }
  };
  const conflictMessage = (kind, code) => {
    if (code === 'ASSESSMENT_COLLECTION_CLOSED') return 'Сбор ответов завершён.';
    if (kind === 'retry') return 'Условия повтора изменились.';
    if (code === 'ASSESSMENT_AUDIENCE_INVALID') return 'Некоторые получатели недоступны. Выберите получателей заново.';
    if (code === 'ASSESSMENT_ACTION_PENDING') return 'Предыдущая команда уже принята.';
    if (code === 'ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT') return 'Этот ключ уже связан с другой командой.';
    return 'Команда отклонена. Проверьте текущее состояние.';
  };
  const preserveUnacceptedAnswer = (sent) => {
    if (sent.holdLocalText && sent.request.text) {
      displacedDraft = sent.request.text;
      return true;
    }
    if (sent.request.text && matchesSentAnswer(sent)) {
      editor.dirty = true;
      editor.editId ??= crypto.randomUUID();
    }
    return false;
  };
  const rejected = async (sent, error) => {
    if (!active() || pending !== sent) return;
    pending = null;
    if (showUnavailable(error)) return;
    clearPendingReceipt(sent.request);
    const restoredFragment = preserveUnacceptedAnswer(sent);
    persist();
    notice = error.status === 409 ? conflictMessage(sent.request.kind, error.code ?? error.message) : 'Не удалось выполнить команду.';
    if (restoredFragment) render();
    if (error.status === 409) await readModel();
  };
  const deliver = async (sent, checkAfterUncertain) => {
    let projection;
    try {
      projection = await api('/commands', { method: 'POST', body: sent.body });
    } catch (error) {
      if (!active() || pending !== sent || error instanceof StaleApiResponseError) return;
      if (error.status >= 400 && error.status < 500 && error.status !== 408 && !error.outcomeUnknown) {
        await rejected(sent, error);
      } else {
        notice = 'Отправка пока не подтверждена.';
        if (checkAfterUncertain) await verifyReceipt();
      }
      return;
    }
    await accepted(sent, projection);
  };
  const previousCommandExpired = (request) => {
    if (model.state === 'collection_closed' || model.position > request.expected_position) return true;
    const as = model.current_situation;
    if (request.expected_state) {
      return request.expected_state !== model.state || request.situation_id !== as?.situation_id ||
        request.expected_revision !== as?.revision;
    }
    return ['start', 'next', 'turn', 'submit', 'retry'].includes(request.kind) &&
      Number.isInteger(request.expected_revision) && as?.situation_id === request.situation_id &&
      as.revision > request.expected_revision;
  };
  const validateReceipt = (request, receipt) => {
    if (receipt?.request_id !== request.request_id || typeof receipt.accepted !== 'boolean' ||
        (receipt.accepted && (receipt.withdrawn || (receipt.kind && receipt.kind !== request.kind)))) {
      throw new Error('Не удалось проверить отправку.');
    }
    return receipt;
  };
  const readReceipt = async (request) => validateReceipt(request,
    await api('/receipt?request_id=' + encodeURIComponent(request.request_id), { cache: 'no-store' }));
  const releaseUnaccepted = (sent) => {
    if (!active() || pending !== sent) return;
    pending = null;
    clearPendingReceipt(sent.request);
    notice = 'Предыдущая команда не принята. Доступны текущие действия.';
    const restoreFragment = preserveUnacceptedAnswer(sent);
    persist();
    if (syncEditor() || restoreFragment) render();
    if (editor?.dirty && !editor.issue && submissionMode(model)) queueDraft(editor);
  };
  const reconcileReceipt = async (sent, receipt, { stateRead = false } = {}) => {
    if (!active() || pending !== sent) return true;
    if (receipt.accepted) {
      await accepted(sent);
      return true;
    }
    if (receipt.withdrawn === true) {
      if (stateRead || await readModel()) releaseUnaccepted(sent);
      return true;
    }
    return false;
  };
  const withdrawDelivery = async () => {
    const sent = pending;
    if (!sent?.request.expected_state) return;
    const { request } = sent;
    const receipt = validateReceipt(request, await api('/receipt/withdraw', {
      method: 'POST', body: JSON.stringify({ request_id: request.request_id }),
    }));
    if (!await reconcileReceipt(sent, receipt)) throw new Error('Не удалось отменить отправку.');
  };
  const verifyReceipt = async (repeat = false) => {
    const sent = pending;
    if (!sent) return;
    const { request } = sent;
    if (await reconcileReceipt(sent, await readReceipt(request))) return;
    if (!await readModel() || !active() || pending !== sent) return;
    if (previousCommandExpired(request)) {
      // The runtime read and command serialize on Assessment. Recheck after
      // the irreversible transition in case the original committed in between.
      if (!await reconcileReceipt(sent, await readReceipt(request), { stateRead: true })) releaseUnaccepted(sent);
    } else if (repeat && sent.body && !conflictBlocks(request.kind)) {
      await deliver(sent, false);
    } else {
      notice = 'Отправка пока не подтверждена.';
    }
  };
  const runExclusive = async (operation) => {
    if (busy || !current() || unavailable) return;
    busy = true;
    appliedRead = ++readSequence;
    syncControls();
    try {
      await operation();
    } catch (error) {
      if (active() && !(error instanceof StaleApiResponseError) && !showUnavailable(error)) {
        notice = pending ? 'Не удалось проверить отправку.' : 'Не удалось обновить состояние оценки.';
      }
    } finally {
      busy = false;
      syncControls();
    }
  };
  const command = async (kind, openedByPointer) => {
    if (!current() || !canSend(kind) || confirmation) return;
    let text = null;
    if (answerKinds.includes(kind)) {
      const field = panel.querySelector('[data-answer-editor] textarea');
      if (typeof field?.value !== 'string') {
        feedback('Не удалось прочитать ответ. Проверьте состояние оценки.');
        return;
      }
      text = field.value;
    }
    const emptySubmission = kind === 'submit' && writtenMode(model) &&
      !(submissionMode(model) ? hasAnswerText(text) : text.trim());
    if (kind === 'finish' || kind === 'skip' || emptySubmission) {
      openConfirmation(kind, text, null, openedByPointer);
      return;
    }
    await deliverCommand(kind, text);
  };
  const deliverCommand = async (kind, text) => {
    const as = model.current_situation;
    const request = { request_id: crypto.randomUUID(), kind, expected_position: model.position,
      situation_id: as?.situation_id, expected_revision: as?.revision };
    if (kind === 'retry') {
      const { work_id, action_id, failure_version } = model.retry_target;
      Object.assign(request, { work_id, action_id, failure_version });
    } else if (answerKinds.includes(kind)) {
      const input = { text, recipients: readRecipients(kind) };
      const selected = editor.choices[kind];
      if (input.text !== editor.text || input.recipients.length !== selected.length ||
          input.recipients.some((id) => !selected.includes(id))) {
        Object.assign(editor, { text: input.text, choices: { ...editor.choices, [kind]: input.recipients },
          editId: crypto.randomUUID(), dirty: true });
      }
      Object.assign(request, input, { turn_id: crypto.randomUUID(), draft_version: editor.base.version });
      if (writtenMode(model)) delete request.recipients;
      if (editor.editId) request.draft_edit_id = editor.editId;
    }
    if (submissionMode(model) && ['submit', 'skip', 'finish'].includes(kind)) {
      request.confirmation = kind === 'submit' ? (hasAnswerText(text) ? 'answer' : 'empty') : kind;
      request.expected_state = model.state;
      if (editor) {
        request.draft_version = editor.base.version;
        if (editor.attempt?.editId) request.draft_predecessor_id = editor.attempt.editId;
      }
    }
    const draftWasInFlight = Boolean(request.draft_edit_id && editor?.dirty);
    pending = { request, body: JSON.stringify(request), draftWasInFlight };
    if (request.expected_state) persistPendingReceipt(request);
    persist();
    notice = 'Отправляем команду.';
    await runExclusive(() => deliver(pending, true));
  };
  const restoreRecovery = (next) => {
    try {
      const stored = JSON.parse(window.sessionStorage.getItem(recoveryKey));
      if (stored && stored.assignmentId === next.assignment_id) {
        recovery = stored;
        if (typeof stored.displacedDraft === 'string') displacedDraft = stored.displacedDraft;
      }
      if (!recovery?.pending && submissionMode(next)) {
        const saved = JSON.parse(window.sessionStorage.getItem(receiptKey));
        if (saved?.assignmentId === next.assignment_id && saved.request?.request_id) pending = { request: saved.request };
      }
    } catch { /* Storage may be unavailable. */ }
    if (recovery?.pending) pending = recovery.pending;
    if (pending) notice = 'Отправка пока не подтверждена.';
  };
  const preparePlanned = async () => {
    await readModel();
    if (!active() || model?.state !== 'planned') return;
    const prepared = verifyIdentity(await api('/prepare', { method: 'POST' }));
    if (!active()) return;
    model = prepared;
    syncEditor();
    render();
  };
  panel.innerHTML = '<h1>Оценка 4К</h1><p role="status">Проверяем сохранённое состояние…</p>';
  try {
    if (prepare) await preparePlanned();
    else await readModel();
  } catch (error) {
    if (!showUnavailable(error)) feedback('Не удалось открыть оценку. Проверьте соединение и повторите попытку.');
  }
  const poll = window.setInterval(() => {
    if (!current() || unavailable) {
      discardConfirmation();
      window.clearInterval(poll);
    } else void refresh();
  }, 3000);
}

export async function openAssignedAssessment() {
  const owner = state.pendingUser?.id; const epoch = state.identityEpoch;
  if (!owner) return;
  let model;
  try {
    model = await readApiResponse(await fetch('/users/' + owner + '/acquaintance', { credentials: 'same-origin' }), 'Не удалось прочитать назначение оценки.');
  } catch (error) {
    if (state.pendingUser?.id !== owner || state.identityEpoch !== epoch) return;
    if (isRetiredSpecialistError(error)) return openRetiredAssessment();
    throw error;
  }
  if (state.pendingUser?.id !== owner || state.identityEpoch !== epoch) return;
  if (isRetiredSpecialist(model.assigned_assessment?.program)) return openRetiredAssessment();
  if (model.assigned_assessment && model.assigned_assessment.status !== 'awaiting_profile') {
    const assigned = model.assigned_assessment;
    await openAssessmentRun(assigned.assessment_id, {
      assignmentId: assigned.assignment_id, prepare: assigned.status === 'planned',
    });
  } else {
    const { openOnboardingScreen } = await import('../screen-loaders.js');
    await openOnboardingScreen();
  }
}
