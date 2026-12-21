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
const explicitOpening = (runtime) => writtenMode(runtime) && runtime.participant_opening === 'explicit-ready/1';
export const usesWrittenOutcome = (runtime) => explicitOpening(runtime) && submissionMode(runtime);
const confirmedInlineClosure = (runtime) => usesWrittenOutcome(runtime) &&
  runtime.state === 'collection_closed' && runtime.waiting_for_result;
const hasFinalSituation = (runtime) => confirmedInlineClosure(runtime) && Object.hasOwn(runtime, 'final_situation');
const writtenCollectionClosed = (runtime) => explicitOpening(runtime) &&
  (runtime.waiting_for_result || runtime.state === 'collection_closed');
const expiryTitles = { time_budget: 'Время вышло', calendar_deadline: 'Срок оценки истёк' };
const finalSituationLabels = {
  explicit_submission: 'Ответ принят',
  empty_submission: 'Ситуация сдана без текста',
  participant_skipped: 'Ситуация пропущена',
};
const pluralRules = new Intl.PluralRules('ru');
const quantity = (amount, forms) => amount + ' ' + (forms[pluralRules.select(amount)] ?? forms.many);
const writtenDraftPauseMs = 450;
const writtenWaitHintMs = 3500;
const hasAnswerText = (text) => /[^\p{White_Space}\p{Cc}\p{Default_Ignorable_Code_Point}\u2800]/u.test(text);
const writtenMaterials = (as) => as.materials.map(({ title, text, question }) =>
  '<article data-assessment-material class="assessment-document' + (question ? ' assessment-question' : '') + '">' +
  '<h3>' + escape(title) + '</h3><p>' + escape(text) + '</p></article>').join('') +
  (as.reply_to ? '<p class="assessment-reply-to">Адресат — <strong>' + escape(as.reply_to) + '</strong></p>' : '');

const closedWrittenSituation = (runtime) => {
  const previous = runtime.previous_situation;
  return previous?.state === 'closed' && previous.position === runtime.position - 1 &&
    previous.situation_id && previous.situation_id !== runtime.current_situation?.situation_id ? previous : null;
};
const acceptedWrittenText = (previous) => previous?.close_reason === 'explicit_submission' &&
  typeof previous.accepted_reply === 'string' ? previous.accepted_reply : '';

const confirmedFinalSituation = (runtime) => {
  const situation = runtime.final_situation;
  return situation?.state === 'closed' && typeof situation.situation_id === 'string' && situation.situation_id &&
    Number.isSafeInteger(situation.position) && situation.position >= 0 && situation.position < runtime.planned_total &&
    Array.isArray(situation.materials) ? situation : null;
};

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
const expiryAckKeyPrefix = 'agent4k.assessmentExpiryAcknowledged:';
let leaveAssessment = () => true;
let hasUnconfirmedInput = () => false;
let confirmWrittenLogout = () => null;
let discardRunConfirmation = () => {};
let stopRunMonitoring = () => {};
let stopRunOutcome = () => {};
export const confirmAssessmentNavigation = (trigger) => leaveAssessment(trigger);
window.addEventListener('agent4k:before-logout', (event) => {
  if (hasUnconfirmedInput()) event.detail.unsynced = true;
  event.detail.confirmInAssessment = confirmWrittenLogout;
});

window.addEventListener('agent4k:assessment-context-cleared', () => {
  stopRunMonitoring();
  stopRunOutcome();
  discardRunConfirmation();
  detachWrittenAssignmentLink();
  document.getElementById('assessment-run-panel')?.replaceChildren();
  try {
    for (const key of Object.keys(window.sessionStorage)) {
      if (key.startsWith(draftKeyPrefix) || key.startsWith(expiryAckKeyPrefix)) window.sessionStorage.removeItem(key);
    }
  } catch { /* Storage may be unavailable. */ }
});

const mountRunPanel = () => {
  stopRunMonitoring();
  stopRunOutcome();
  discardRunConfirmation();
  detachWrittenAssignmentLink();
  hideAllPanels(); state.currentScreen = 'assessment-run';
  let panel = document.getElementById('assessment-run-panel');
  if (!panel) {
    panel = document.createElement('section'); panel.id = 'assessment-run-panel'; panel.className = 'panel assessment-run-panel';
    document.querySelector('.shell > .app-footer').before(panel);
  }
  panel.classList.remove('assessment-run-written', 'assessment-written-actions', 'assessment-written-opening');
  panel.removeAttribute('data-written-paused');
  panel.removeAttribute('data-written-awaiting');
  panel.removeAttribute('data-written-closing');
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

export async function openAssessmentRun(identity, { assignmentId, prepare = false, initialModel = null } = {}) {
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
  let structuredAssessment = false;
  let draftTimer;
  let sending;
  let writtenWait = '';
  let submittedReply;
  let failedWrittenSituation;
  let recovery;
  let timelineMarkup = null;
  let visibleTimeline;
  let finalSubmission;
  let finalIntermission;
  let expiryContinued = false;
  let outcomeAccessDenied = false;
  let timeAnchor;
  let heldSeconds;
  let refreshing;
  let preparationUnconfirmed = false;
  const recoveryScope = JSON.stringify([String(owner), String(identity)]);
  const recoveryKey = draftKeyPrefix + recoveryScope;
  const receiptKey = receiptKeyPrefix + recoveryScope;
  const expiryAckKey = expiryAckKeyPrefix + recoveryScope;
  const expiryAckValue = () => JSON.stringify([model.assignment_id, model.close_reason]);
  const expiryAcknowledged = () => {
    if (expiryContinued) return true;
    try { return window.sessionStorage.getItem(expiryAckKey) === expiryAckValue(); }
    catch { return false; }
  };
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
  hasUnconfirmedInput = () => current() && Boolean(pending?.body ||
    (!writtenCollectionClosed(model) && (editor?.dirty || displacedDraft)));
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
    const body = writtenCollectionClosed(model) ? 'Сверка отправки ещё не завершена.' : recoverable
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
      // A 409 may carry the authoritative closed projection. Keep the regular
      // API error classification, including the session generation check.
      const conflict = response.status === 409 && usesWrittenOutcome(model) &&
        (suffix === '/commands' || suffix.endsWith('/draft')) ? response.clone() : null;
      try {
        return await readApiResponse(response, 'Не удалось прочитать состояние оценки.', { isCurrent: active });
      } catch (error) {
        if (conflict && error.status === 409 && !(error instanceof StaleApiResponseError)) {
          const body = await conflict.json().catch(() => null);
          if (body?.detail === 'ASSESSMENT_COLLECTION_CLOSED') error.closedRuntime = body.runtime;
        }
        throw error;
      }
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
  const setText = (element, text) => {
    if (element && element.textContent !== text) element.textContent = text;
  };
  const feedback = (text) => {
    if (current()) setText(panel.querySelector('[role=status]'), text);
  };
  const writtenActions = () => writtenMode(model) && submissionMode(model) && (structuredAssessment || explicitOpening(model));
  const closesWrittenCollection = (request) => usesWrittenOutcome(model) &&
    (request?.kind === 'finish' || (['submit', 'skip'].includes(request?.kind) &&
      request.expected_position === model.planned_total - 1));
  const isOpeningCommand = (request) => request?.kind === 'start' || request?.kind === 'next';
  const recoversOpening = (request) => explicitOpening(model) && (isOpeningCommand(request) || request?.kind === 'retry');
  const canWithdraw = (request) => Boolean(request?.expected_state || recoversOpening(request));
  const draftConflictVisible = () => editor?.issue === 'conflict' || (editor?.issue === 'checking' && editor.conflictShown);
  const activeReplyFailure = () => failedWrittenSituation && editor?.situationId === failedWrittenSituation;
  const allowed = (kind) => !acceptedClosure && Array.isArray(model?.allowed_actions) && model.allowed_actions.includes(kind) &&
    (!explicitOpening(model) || !['start', 'next'].includes(kind) || model.current_situation?.state === 'ready') &&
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
    const visible = draftConflictVisible();
    const appeared = visible && box.classList.contains('hidden');
    box.classList.toggle('hidden', !visible);
    if (!visible) return;
    if (box.hasAttribute('data-written-conflict')) {
      setText(box.querySelector('[data-draft-text]'), editor.text || 'Текст отсутствует.');
      setText(box.querySelector('[data-draft-read-status]'), draftNotice);
      box.querySelector('[data-draft-choice]').disabled = !canResolve();
      if (appeared && !confirmation && !pending) box.querySelector('[data-copy-draft]').focus({ preventScroll: true });
      return;
    }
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
  const syncWrittenActions = (previous) => {
    const awaiting = Boolean(pending && (pending.request.expected_state || explicitOpening(model)));
    const waitingForReceipt = awaiting && sending !== pending;
    const closing = closesWrittenCollection(pending?.request);
    const openingClosureView = closing && !previous.hasAttribute('data-written-closure-pending');
    panel.toggleAttribute('data-written-closing', closing);
    panel.toggleAttribute('data-written-awaiting', awaiting);
    const draftReply = confirmation && hasAnswerText(editor?.text ?? '') ? editor.text : '';
    const pendingAnswer = pending?.request.confirmation === 'answer' &&
      (!explicitOpening(model) || (model.state === 'active' && pending.request.situation_id === model.current_situation?.situation_id));
    const reply = explicitOpening(model) && model.state === 'between' ? acceptedWrittenText(closedWrittenSituation(model)) :
      pendingAnswer ? pending.request.text : draftReply || submittedReply?.text;
    const outgoing = panel.querySelector('[data-written-outgoing]:not([data-written-final-reply])');
    const history = closing && reply && outgoing?.closest('.assessment-run-history');
    const followEnd = history && (openingClosureView || history.scrollHeight - history.clientHeight - history.scrollTop <= 1);
    if (outgoing) {
      const becameVisible = outgoing.hidden && Boolean(reply);
      outgoing.hidden = !reply;
      outgoing.toggleAttribute('data-written-outgoing-draft', Boolean(draftReply));
      setText(outgoing.querySelector('p'), reply || '');
      setText(outgoing.querySelector('strong'), draftReply ? 'Ваш черновик' : 'Вы');
      if (becameVisible && awaiting) {
        const history = outgoing.closest('.assessment-run-history');
        if (history) history.scrollTop = history.scrollHeight;
      }
    }
    const actions = panel.querySelector('[data-answer-editor]');
    if (actions) actions.hidden = awaiting || Boolean(confirmation) || draftConflictVisible();
    const between = panel.querySelector('[data-written-between]');
    if (between) between.hidden = closing || Boolean(confirmation) || (awaiting && !explicitOpening(model));
    const closureTitle = panel.querySelector('[data-written-closing-title]');
    if (closureTitle) {
      closureTitle.hidden = !closing;
      panel.querySelector('.assessment-written-progress').hidden = closing;
    }
    const receiptButton = previous.querySelector('[data-receipt]');
    setText(receiptButton, 'Проверить статус');
    receiptButton.hidden = !waitingForReceipt;
    previous.querySelector('[data-withdraw-delivery]').classList.toggle('hidden',
      !waitingForReceipt || pending?.confirmed || !canWithdraw(pending?.request));
    previous.querySelector('[data-retry-delivery]').classList.add('hidden');
    previous.querySelector('[data-pending-preview]').classList.add('hidden');
    const status = previous.querySelector('[data-written-pending-status]');
    if (status) {
      const assistant = previous.querySelector('[data-written-pending-assistant]');
      if (assistant) {
        previous.toggleAttribute('data-written-closure-pending', closing);
        previous.classList.toggle('assessment-written-stage', closing);
        previous.setAttribute('aria-label', closing ? 'Завершение оценки' : 'Предыдущая отправка');
        assistant.hidden = !closing;
        const guidance = previous.querySelector('[data-written-pending-guidance]');
        guidance.hidden = !closing;
        setText(guidance, !closing ? '' : waitingForReceipt ? 'Проверьте статус оценки.' : 'Пожалуйста, подождите.');
      }
      setText(status, waitingForReceipt ? (pending.confirmed ? 'Действие принято. Нужно обновить состояние.' :
        'Нужно немного больше времени') : closing ? 'Завершаем оценку' : awaiting ? writtenWait : '');
      previous.querySelector('[data-written-pending-hint]').hidden =
        !waitingForReceipt || pending.request.confirmation !== 'answer';
    }
    const saveWarning = panel.querySelector('[data-written-save-warning]');
    if (saveWarning) {
      saveWarning.hidden = !editor?.saveFailed || draftConflictVisible() || awaiting || Boolean(confirmation);
      setText(saveWarning.querySelector('p'), editor?.localRecoverable
        ? 'Черновик сохранён только в этой вкладке.'
        : 'Черновик не сохранён. Не закрывайте вкладку, иначе текст может потеряться.');
      const retry = saveWarning.querySelector('[data-save-retry]');
      retry.hidden = !editor?.localRecoverable;
      retry.disabled = Boolean(editor?.inFlight);
    }
    const failure = panel.querySelector('[data-written-submit-warning]');
    if (failure) failure.hidden = !activeReplyFailure() || awaiting || Boolean(confirmation);
    const submit = panel.querySelector('[data-command="submit"]');
    if (submit) setText(submit, activeReplyFailure() ? 'Повторить отправку' : 'Сдать итог ситуации');
    if (followEnd) history.scrollTop = history.scrollHeight;
  };
  const syncControls = () => {
    if (!current()) return;
    for (const button of panel.querySelectorAll('[data-command]')) {
      button.disabled = Boolean(confirmation) || !canSend(button.dataset.command);
      if (button.hasAttribute('data-written-optional')) {
        button.hidden = !allowed(button.dataset.command) ||
          (writtenActions() && Boolean(confirmation || pending?.request.expected_state || draftConflictVisible()));
      }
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
    if (writtenActions()) {
      syncWrittenActions(previous);
    } else if (pending) {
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
    feedback((writtenActions()
      ? [pending ? '' : notice, (!explicitOpening(model) || model?.state === 'active') && model?.status_message,
        editor?.issue === 'checking' && draftStatus]
      : [notice, model?.status_message, editor?.issue && draftNotice, draftStatus]).filter(Boolean).join(' '));
    if (explicitOpening(model)) timer();
  };
  const remainingAtAnchor = () => heldSeconds ?? (timeAnchor && model.state === 'active'
    ? Math.max(0, timeAnchor.seconds - (performance.now() - timeAnchor.receivedAt) / 1000)
    : model.remaining_seconds);
  const timer = () => {
    const label = panel.querySelector('[data-timer]');
    if (!label) return;
    const paused = panel.hasAttribute('data-written-paused');
    if (paused) label.setAttribute('aria-label', 'Оставшееся время, пауза');
    if (explicitOpening(model)) {
      const seconds = Math.ceil(remainingAtAnchor());
      label.toggleAttribute('data-written-low-time', !paused && seconds < 300);
      setText(label, formatWrittenTime(seconds));
      return;
    }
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
  const writtenConflictMarkup = '<section class="hidden assessment-written-action-card" data-draft-conflict data-written-conflict>' +
    '<div data-written-action-byline>4К Ассистент</div>' +
    '<h2>Ответ изменён в другой вкладке</h2><p>Обновление покажет сохранённый ответ. Перед этим можно скопировать ваш текст.</p>' +
    '<p data-draft-text data-written-conflict-text tabindex="0"></p><p data-draft-read-status aria-live="polite"></p>' +
    '<div class="assessment-written-action-buttons"><button class="primary-button" data-copy-draft>Скопировать текст</button>' +
    '<button class="ghost-button" data-draft-choice="saved">Обновить ответ</button></div></section>';
  const writtenFeedbackMarkup = '<section class="assessment-written-feedback" data-written-save-warning hidden>' +
    '<p role="status"></p><button class="ghost-button" data-save-retry>Сохранить снова</button></section>' +
    '<p class="assessment-written-feedback" data-written-submit-warning role="status" hidden>' +
    'Ответ не отправлен. Ваш текст остался здесь.</p>';
  const writtenOutgoingMarkup = '<article class="assessment-written-outgoing" data-written-outgoing data-assessment-role="own" hidden>' +
    '<strong>Вы</strong><p></p></article>';
  const displacedMarkup = () => {
    if (!displacedDraft || writtenCollectionClosed(model)) return '';
    if (typeof displacedDraft === 'string') {
      return '<details class="assessment-document"><summary>Несохранённый текст закрытой ситуации</summary><p>' +
        escape(displacedDraft) + '</p></details>';
    }
    const { situationId, text, notSubmitted, position } = displacedDraft;
    const source = Number.isSafeInteger(position) && position >= 0 && position < model.planned_total
      ? 'Ситуация ' + (position + 1) : 'Текст из закрытой ситуации';
    return '<aside class="assessment-document assessment-written-displaced" data-written-displaced data-situation-id="' +
      escape(situationId) + '"><strong>' + (notSubmitted ? 'Не отправлено' : 'Исход локального фрагмента не подтверждён') +
      '</strong> · ' + source + '<p data-displaced-text tabindex="0">' + escape(text) + '</p>' +
      '<button class="ghost-button" data-copy-displaced>Скопировать текст</button>' +
      '<span role="status" data-displaced-copy-status></span></aside>';
  };
  const actionScope = (kind) => JSON.stringify([model.state, model.position,
    model.current_situation?.situation_id, model.current_situation?.revision,
    ...(kind === 'finish' && submissionMode(model) ? [model.accepted_answers, model.planned_total] : [])]);
  const confirmationCurrent = (choice) => choice.scope === actionScope(choice.kind) &&
    (choice.navigation ? active() : canSend(choice.kind)) && choice.editId === editor?.editId;
  const restorePausedFinish = (choice) => {
    const history = panel.querySelector('[data-written-closed-context]');
    if (history?.dataset.situationId === choice.materialSituationId) {
      if (history) history.scrollTop = choice.materialScroll;
      window.scrollTo(...choice.pageScroll);
    }
    const finish = panel.querySelector('[data-written-between] ~ [data-command="finish"]:enabled:not([hidden])');
    const continuation = panel.querySelector('[data-command="next"]:enabled, [data-command="retry"]:enabled, ' +
      '[data-written-home]:enabled, [data-result]:enabled');
    const action = finish || continuation;
    if (action) {
      action.focus({ preventScroll: true });
      return;
    }
    const heading = panel.querySelector('h1');
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }
  };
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
    if (choice.pausedFinish) {
      if (choice.renderAfterCancel) render();
      restorePausedFinish(choice);
      return;
    }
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
    let needsCount = false;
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
          if (!writtenActions()) {
            panel.querySelector('[data-refresh]').hidden = false;
            feedback('Число принятых ответов пока недоступно. Проверьте состояние оценки.');
            return;
          }
          needsCount = true;
          description = 'Число принятых ответов пока недоступно. Обновите сведения или продолжите оценку.';
        } else {
          description = 'Ответов с текстом принято: ' + accepted + ' из ' + model.planned_total + '. ' +
            (accepted === 0 ? 'Нет принятых ответов. Баллов не будет.' : 'Принятые ответы будут учтены в результате.') +
            ' Вернуться к оценке после завершения нельзя.';
        }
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
      if (writtenActions() && model.position === model.planned_total - 1) {
        description += ' Это последняя ситуация. Сбор ответов закончится.';
      }
    } else {
      title = writtenActions() ? 'Завершить ситуацию без ответа?' : 'Сдать ситуацию без текста?';
      description = writtenActions() ? 'По этой ситуации оценки не будет. Вернуться к ней после завершения нельзя.' :
        'По этой ситуации не будет оценки. Вернуться к ответу после сдачи нельзя.';
      label = writtenActions() ? 'Завершить без ответа' : 'Сдать без текста';
      if (submissionMode(model)) {
        cancelLabel = 'Вернуться к ответу';
        if (model.position === model.planned_total - 1) {
          description += ' Это последняя ситуация. Сбор ответов закончится.';
        }
      }
    }
    const input = panel.querySelector('[data-answer-editor] textarea');
    const materials = panel.querySelector('.assessment-run-history');
    confirmation = { kind, text, input, navigation, needsCount, editId: editor?.editId, scope: actionScope(kind),
      trigger: navigation?.trigger ?? panel.querySelector('[data-command="' + kind + '"]'),
      selection: input ? [input.selectionStart, input.selectionEnd, input.selectionDirection] : null,
      inputScroll: input?.scrollTop, materialScroll: materials?.scrollTop, materialSituationId: materials?.dataset.situationId,
      pausedFinish: explicitOpening(model) && model.state === 'between' && kind === 'finish',
      pageScroll: [window.scrollX, window.scrollY] };
    const controls = panel.querySelector('[data-answer-editor]');
    if (controls) controls.hidden = true;
    const area = panel.querySelector('[data-action-confirmation]');
    area.querySelector('h2').textContent = title;
    area.querySelector('p').textContent = description;
    const accept = area.querySelector('[data-confirm-action]');
    accept.textContent = label;
    accept.disabled = needsCount;
    const updateCount = area.querySelector('[data-confirm-refresh]');
    if (updateCount) updateCount.hidden = !needsCount;
    area.querySelector('[data-cancel-action]').textContent = cancelLabel;
    area.hidden = false;
    syncControls();
    const outgoing = writtenActions() && panel.querySelector('[data-written-outgoing]:not([hidden])');
    const history = outgoing && outgoing.closest('.assessment-run-history');
    if (history) history.scrollTop = history.scrollHeight;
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
    if (!choice || choice.needsCount) return;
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
      const thread = history.querySelector('.assessment-written-thread') ?? history;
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
    const closed = explicitOpening(model) ? model.closed_situations : undefined;
    if (progress && (progress.dataset.plannedTotal !== String(model.planned_total) ||
        (closed !== undefined && progress.querySelector('[role=progressbar]')?.getAttribute('aria-valuenow') !== String(closed)))) {
      progress.outerHTML = writtenProgress(as.position, model.planned_total, closed);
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
  const preparationNotice = (beforeStart, canOpen, failed, actions, closedHeading) => {
    let title, description;
    const home = '<button type="button" class="ghost-button" data-written-home>К моим оценкам</button>';
    if (beforeStart) {
      const needsPreparation = model.state === 'planned' && preparationUnconfirmed;
      title = canOpen ? 'Можно начинать оценку' : failed ? 'Первая ситуация пока недоступна' :
        needsPreparation ? 'Подготовку пока не удалось подтвердить' : 'Скоро можно будет начать';
      const details = canOpen
        ? quantity(model.planned_total, { one: 'ситуация', few: 'ситуации', many: 'ситуаций' }) + ' · ' +
          quantity(Math.ceil(model.timing.time_budget_seconds / 60), { one: 'минута', few: 'минуты', many: 'минут' })
        : failed || needsPreparation ? 'Время ещё не идёт.' :
          model.state === 'planned' ? 'Проверяем готовность первой ситуации.' : 'Готовим первую ситуацию.';
      description = '<p>' + details + '</p>' + (canOpen ? '<p>Можно делать перерывы между ситуациями.</p>' :
        failed || needsPreparation ? '' : '<p>Можно вернуться позже через «Мои оценки».</p>');
      if (!canOpen) actions += home;
    } else {
      title = closedHeading || 'Перерыв между ситуациями';
      description = '<p>' + (canOpen ? 'Ситуация ' + (model.position + 1) + ' готова. Можно сделать перерыв.' :
        failed ? 'Следующая ситуация пока недоступна.' : 'Скоро можно будет продолжить.') + '</p><p>Время остановлено.</p>';
      actions += home;
    }
    if (failed) description += '<p>Если проблема повторится, обратитесь к организатору оценки.</p>';
    const byline = beforeStart ? '<span aria-hidden="true" ' +
      (canOpen || failed ? 'data-written-stage-emblem>4К' : 'data-written-stage-wait>') + '</span>' :
      '<span data-written-stage-emblem aria-hidden="true">4К</span><p data-written-stage-byline>4К Ассистент</p>';
    const headingTag = beforeStart ? 'h1' : 'h2';
    return '<section class="assessment-written-stage" ' + (beforeStart ? 'data-written-start' : 'data-written-between') +
      ' aria-labelledby="assessment-stage-title">' + byline + '<' + headingTag + ' id="assessment-stage-title">' + title +
      '</' + headingTag + '>' +
      description + '<div class="assessment-written-stage-actions">' + actions + '</div></section>';
  };
  const openOwnDashboard = async () => {
    const { loadDashboard } = await import('../screen-loaders.js');
    const { openDashboard } = await loadDashboard();
    if (active()) openDashboard({ refresh: true });
  };
  // Только при первом показе карточки. Опрос не сдвигает документ и ленту.
  const revealFinalCard = (card) => {
    const rect = card.getBoundingClientRect();
    if (rect.top < 0 || rect.bottom > window.innerHeight) {
      card.scrollIntoView({ block: 'start', inline: 'nearest' });
    }
  };
  const startWrittenOutcome = (container) => {
    stopRunOutcome();
    const isCurrent = () => active() && panel.contains(container);
    const confirmedCollection = {
      collection_status: 'collection_closed', close_reason: model.close_reason, accepted_answers: model.accepted_answers,
      planned_total: model.planned_total,
    };
    const findHistory = () => panel.querySelector('[data-written-final-timeline]');
    let history;
    let historyHeight;
    let followEnd;
    const rememberHistoryScroll = () => {
      const currentHistory = findHistory();
      if (currentHistory === history && currentHistory?.clientHeight !== historyHeight) return;
      history = currentHistory;
      historyHeight = history?.clientHeight;
      followEnd = history && history.scrollHeight - historyHeight - history.scrollTop <= 1;
    };
    rememberHistoryScroll();
    const layout = new ResizeObserver(() => {
      if (!isCurrent()) return;
      if (findHistory() !== history) rememberHistoryScroll();
      if (followEnd && history) history.scrollTop = history.scrollHeight;
      historyHeight = history?.clientHeight;
    });
    const onAccessDenied = () => {
      if (!isCurrent()) return;
      outcomeAccessDenied = true;
      if (hasFinalSituation(model)) model.final_situation = null;
      visibleTimeline = null;
      finalSubmission = null;
      finalIntermission = null;
      const deniedHistory = findHistory();
      if (deniedHistory?.contains(document.activeElement)) container.focus({ preventScroll: true });
      deniedHistory?.remove();
      panel.querySelector('[data-written-final-as-outcome]')?.remove();
    };
    let stopMounted;
    const observer = new MutationObserver(() => {
      if (!isCurrent()) stop();
    });
    const stop = () => {
      observer.disconnect();
      layout.disconnect();
      panel.removeEventListener('scroll', rememberHistoryScroll, true);
      stopMounted?.();
    };
    stopRunOutcome = stop;
    observer.observe(panel, { attributes: true, attributeFilter: ['class'], childList: true });
    layout.observe(panel);
    layout.observe(container);
    panel.addEventListener('scroll', rememberHistoryScroll, true);
    void import('../screen-loaders.js').then(({ loadProcessing }) => loadProcessing()).then(({ mountAssessmentOutcome }) => {
      if (isCurrent()) {
        stopMounted = mountAssessmentOutcome({
          assessmentId: identity, confirmedCollection, container, isCurrent, onHome: openOwnDashboard, onAccessDenied,
        });
        revealFinalCard(container);
      }
    }).catch(() => {
      if (isCurrent()) feedback('Не удалось открыть сведения о результате.');
    });
  };
  const render = () => {
    if (!current()) return;
    const as = model.current_situation;
    const active = !acceptedClosure && model.state === 'active' && as?.state === 'active';
    const explicit = explicitOpening(model);
    const inlineFinal = confirmedInlineClosure(model);
    const awaitsClosedProjection = closesWrittenCollection(acceptedClosure) && !inlineFinal;
    const previousHistory = panel.querySelector('.assessment-run-history');
    const previousOutcome = panel.querySelector('[data-written-outcome]');
    const previousExpiry = panel.querySelector('[data-written-expiry]');
    const sameSituation = active && previousHistory?.dataset.situationId === String(as.situation_id);
    let suspendedFinish;
    if (confirmation) {
      if (confirmationCurrent(confirmation)) {
        if (confirmation.pausedFinish) confirmation.renderAfterCancel = true;
        timer();
        syncControls();
        return;
      }
      if (sameSituation) closeConfirmation({ restoreFocus: true });
      else {
        if (confirmation.pausedFinish) suspendedFinish = confirmation;
        discardConfirmation();
      }
      notice = 'Состояние оценки изменилось. Проверьте текущий шаг.';
    }
    const written = writtenMode(model);
    const writtenActive = active && written;
    const entries = writtenActive ? readWrittenEntries(as) : null;
    const structured = Boolean(entries);
    structuredAssessment ||= structured;
    const enhanced = writtenActions();
    const between = (enhanced || explicit) && model.state === 'between' && !acceptedClosure;
    const previousSituation = between && explicit ? closedWrittenSituation(model) : null;
    const previousEntries = previousSituation ? readWrittenEntries(previousSituation) : null;
    const earlierTimeline = between ? (explicit
      ? previousEntries ? writtenTimeline(previousEntries)
        : Array.isArray(previousSituation?.materials) ? writtenMaterials(previousSituation) : ''
      : timelineMarkup) : null;
    const closedHeading = previousSituation?.close_reason === 'explicit_submission' ? 'Ответ принят' :
      ['empty_submission', 'participant_skipped'].includes(previousSituation?.close_reason) ? 'Ситуация завершена без ответа' : '';
    const wasClosed = previousHistory?.hasAttribute('data-written-closed-context');
    const markup = structured ? writtenTimeline(entries) :
      writtenActive ? situationContent(as, true, model.planned_total) : null;
    if (explicit && markup !== null) visibleTimeline = { situationId: as.situation_id, position: as.position, markup };
    else if (explicit && earlierTimeline && previousSituation) {
      visibleTimeline = { situationId: previousSituation.situation_id, position: previousSituation.position, markup: earlierTimeline };
    }
    const hasServerFinal = hasFinalSituation(model);
    const serverSituation = hasServerFinal && !outcomeAccessDenied ? confirmedFinalSituation(model) : null;
    const serverEntries = serverSituation ? readWrittenEntries(serverSituation) : null;
    const serverText = acceptedWrittenText(serverSituation);
    const completedSubmission = inlineFinal && !hasServerFinal && model.close_reason === 'route_completed' ? finalSubmission : null;
    const precedingSituation = inlineFinal && !hasServerFinal ? finalIntermission : null;
    const precedingReply = acceptedWrittenText(precedingSituation);
    const finishedReply = serverText ? { situationId: serverSituation.situation_id, text: serverText }
      : completedSubmission?.text ? completedSubmission
        : precedingReply ? { situationId: precedingSituation.situation_id, text: precedingReply } : null;
    const closedSituationId = completedSubmission?.situationId ?? precedingSituation?.situation_id ??
      (as?.state === 'closed' ? as.situation_id : null);
    const matchesClosedSituation = closedSituationId ? visibleTimeline?.situationId === closedSituationId :
      model.close_reason === 'route_completed' && visibleTimeline?.position === model.planned_total - 1;
    const matchesPendingSituation = awaitsClosedProjection && (acceptedClosure.expected_state === 'between'
      ? visibleTimeline?.position === acceptedClosure.expected_position - 1
      : visibleTimeline?.situationId === acceptedClosure.situation_id);
    const finalTimeline = (inlineFinal && matchesClosedSituation) || matchesPendingSituation ? visibleTimeline : null;
    const finalSituationId = hasServerFinal ? serverSituation?.situation_id : finishedReply?.situationId ?? finalTimeline?.situationId;
    const serverMarkup = serverEntries ? writtenTimeline(serverEntries) : serverSituation ? writtenMaterials(serverSituation) : '';
    const finalMarkup = hasServerFinal ? serverMarkup : finalTimeline?.markup ?? '';
    const keepHistory = sameSituation || (previousHistory && (
      (earlierTimeline && (!explicit || previousHistory.dataset.situationId === String(previousSituation?.situation_id))) ||
      (finalSituationId && previousHistory.dataset.situationId === String(finalSituationId))));
    const scrollTop = keepHistory ? previousHistory.scrollTop : 0;
    const disclosures = keepHistory ? [...previousHistory.querySelectorAll('details')].map(item => item.open) : [];
    const wasAtEnd = keepHistory && (scrollTop > 0 || (explicit && wasClosed)) &&
      previousHistory.scrollHeight - previousHistory.clientHeight - scrollTop <= 1;
    const sameWritten = sameSituation && markup !== null && timelineMarkup !== null;
    const writtenLayout = explicit || structured || Boolean(earlierTimeline);
    // A receipt check may restore a prior fragment after the next editor has already rendered.
    const needsFragment = explicit && displacedDraft &&
      panel.querySelector('[data-written-displaced]')?.dataset.situationId !== displacedDraft.situationId;
    if (sameWritten && !needsFragment && panel.classList.contains('assessment-run-written') === writtenLayout) {
      updateWrittenView(previousHistory, markup, as, structured);
      return;
    }
    const previousEditor = sameWritten ? panel.querySelector('textarea') : null;
    const editorFocused = previousEditor && document.activeElement === previousEditor;
    detachWrittenAssignmentLink();
    panel.classList.toggle('assessment-run-written', writtenLayout);
    panel.classList.toggle('assessment-written-actions', enhanced);
    panel.classList.toggle('assessment-written-opening', explicit);
    panel.toggleAttribute('data-written-paused', explicit ? between : Boolean(earlierTimeline));
    if (!between) timelineMarkup = markup;
    const opening = model.position === 0 ? 'start' : 'next';
    const instructions = written && !explicit && !acceptedClosure && !model.position && !active && !model.waiting_for_result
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
    const beforeStart = explicit && !acceptedClosure && model.position === 0 && ['planned', 'preparing', 'ready'].includes(model.state);
    const expiry = explicit && model.waiting_for_result && Object.hasOwn(expiryTitles, model.close_reason) ? model.close_reason : '';
    const headingIsFinal = inlineFinal || awaitsClosedProjection || Boolean(expiry);
    const closingHeading = usesWrittenOutcome(model) ? '<h1 data-written-expiry-title data-written-closing-title hidden>Моя оценка</h1>' : '';
    const heading = explicit ? (active || between
      ? writtenProgress(active ? as.position : Math.max(0, model.position - 1), model.planned_total, model.closed_situations, between) + closingHeading
      : beforeStart ? '' : '<h1' + (headingIsFinal ? ' data-written-expiry-title>Моя оценка' : '>Оценка 4К') + '</h1>') : structured || earlierTimeline
      ? writtenProgress(structured ? as.position : Math.max(0, model.position - 1), model.planned_total) :
      '<h1>Оценка 4К</h1><p' + (writtenActive ? ' data-written-plan' : '') + '>Ситуаций в плане: ' +
      model.planned_total + '</p><p data-timer></p>';
    const submit = '<button class="primary-button" data-command="submit" ' + (allowed('submit') ? '' : 'disabled') + '>Сдать итог ситуации</button>';
    const composer = structured ? '<div class="assessment-written-composer">' +
      '<label class="assessment-written-input"><span class="assessment-written-input-label">Ваш ответ</span>' +
      '<textarea rows="1" maxlength="100000" placeholder="Напишите ответ…"></textarea></label>' + submit + '</div>' +
      (enhanced ? '' : conflictMarkup()) :
      active ? '<label>Ваш ответ<textarea rows="6" maxlength="100000"></textarea></label>' +
        (written ? '' : renderAudience(as, 'turn', 'Адресаты хода') + renderAudience(as, 'submit', 'Получатели итога')) +
        (enhanced ? '' : conflictMarkup()) +
        (written ? '' : '<button class="ghost-button" data-command="turn" ' + (allowed('turn') ? '' : 'disabled') + '>Отправить</button>') +
        submit : '';
    const optionalAction = writtenActive ? ' data-written-optional' : '';
    const skip = writtenActive || allowed('skip')
      ? '<button class="ghost-button" data-command="skip"' + optionalAction + '>Пропустить ситуацию</button>'
      : '';
    const controls = (enhanced ? writtenFeedbackMarkup : '') +
      '<div data-answer-editor>' + composer + skip + '</div>' + (enhanced ? writtenConflictMarkup : '');
    const finish = (structured || (explicit && between))
      ? '<button type="button" class="assessment-written-finish" data-command="finish" data-written-optional>Завершить оценку досрочно</button>'
      : (writtenActive || (!explicit && allowed('finish')))
        ? '<button data-command="finish"' + optionalAction + '>Завершить оценку с сохранёнными ответами</button>'
        : '';
    const retry = writtenActive || allowed('retry')
      ? '<button' + (explicit ? ' class="ghost-button"' : '') + ' data-command="retry"' + optionalAction + '>' +
        (explicit && !active ? 'Повторить подготовку' : 'Повторить обработку сохранённого шага') + '</button>'
      : '';
    const open = allowed(opening) ? '<button' + (explicit ? ' class="primary-button"' : '') + ' data-command="' +
      opening + '">Открыть ситуацию' + (explicit ? ' ' + (model.position + 1) : '') + '</button>' : '';
    const intermissionHistory = explicit && !previousSituation ? '' : (earlierTimeline || previousSituation)
      ? '<div class="assessment-run-history app-chat-history" role="region" aria-label="Материалы и история ситуации" tabindex="0"' +
        (previousSituation ? ' data-written-closed-context data-situation-id="' + escape(previousSituation.situation_id) + '"' : '') + '>' +
        '<div class="assessment-written-thread">' + (earlierTimeline ?? '') + '</div>' +
        (!explicit || acceptedWrittenText(previousSituation) ? writtenOutgoingMarkup : '') + '</div>' : writtenOutgoingMarkup;
    const showReadiness = beforeStart || (explicit && between);
    const preparationFailed = showReadiness && as?.state === 'failed';
    const readinessCheck = showReadiness && !open;
    const refreshControl = '<button class="' + (preparationFailed ? 'primary-button' : 'ghost-button') +
      '" data-refresh' + (readinessCheck ? ' data-readiness-check' :
      structured || earlierTimeline || explicit ? ' hidden' : '') + '>' +
      (showReadiness ? 'Проверить готовность' : 'Проверить состояние') + '</button>';
    const prepareAgain = beforeStart && model.state === 'planned' && preparationUnconfirmed
      ? '<button class="primary-button" data-prepare>Повторить подготовку</button>' : '';
    const stage = showReadiness ? (between ? intermissionHistory : '') + preparationNotice(beforeStart,
      Boolean(open), preparationFailed, open + prepareAgain + refreshControl + retry, closedHeading) + (between ? finish : '') : '';
    const acceptedCount = Number.isSafeInteger(model.accepted_answers) &&
      model.accepted_answers >= 0 && model.accepted_answers <= model.planned_total
      ? '<p>' + (pluralRules.select(model.accepted_answers) === 'one' ? 'Принят ' : 'Принято ') +
        quantity(model.accepted_answers, { one: 'ответ', few: 'ответа', many: 'ответов' }) +
        ' из ' + model.planned_total + '.</p>' : '';
    const expiryNotice = expiry && (!inlineFinal || !expiryAcknowledged()) ? '<section class="assessment-written-stage" data-written-expiry="' + expiry +
      '"><span data-written-stage-emblem aria-hidden="true">4К</span><p data-written-stage-byline>4К Ассистент</p><h2>' +
      expiryTitles[expiry] + '</h2>' + acceptedCount + '<p>' + (expiry === 'time_budget'
        ? 'В итог войдут принятые ответы.' : 'Сбор ответов завершён.') + '</p>' +
      '<button class="primary-button" data-result>Далее</button></section>' : '';
    const final = expiryNotice || (inlineFinal
      ? '<section class="assessment-written-stage" data-written-outcome tabindex="-1"><h2>Оценка завершена</h2>' +
        '<button class="ghost-button" data-written-home>К моим оценкам</button></section>' :
      completion + '<p>Ожидаем результаты оценки.</p><button class="primary-button" data-result>Перейти к результату</button>');
    const acceptedReplyMarkup = finishedReply ? '<article class="assessment-written-outgoing" data-written-outgoing ' +
      'data-written-final-reply data-assessment-role="own"><strong>Вы</strong><p>' + escape(finishedReply.text) + '</p></article>' : '';
    const finalHistory = finalSituationId
      ? '<div class="assessment-run-history app-chat-history" role="region" aria-label="Материалы и история ситуации" ' +
        'tabindex="0" data-written-final-timeline data-situation-id="' + escape(finalSituationId) + '">' +
        '<div class="assessment-written-thread">' + finalMarkup + '</div>' + acceptedReplyMarkup + '</div>' : '';
    const situationReason = serverSituation?.close_reason ?? completedSubmission?.close_reason ?? precedingSituation?.close_reason;
    const closedCase = hasServerFinal ? serverSituation : as;
    const interrupted = closedCase?.state === 'closed' && closedCase.close_reason === model.close_reason &&
      (expiry || model.close_reason === 'participant_finished');
    let finalSituationLabel = '';
    if (inlineFinal && !outcomeAccessDenied) {
      if (Object.hasOwn(finalSituationLabels, situationReason)) {
        const labeledSituation = serverSituation ?? precedingSituation;
        const prefix = labeledSituation ? 'Ситуация ' + (labeledSituation.position + 1) + ' · ' : '';
        finalSituationLabel = prefix + finalSituationLabels[situationReason];
      } else if (interrupted) finalSituationLabel = 'Текущая ситуация прервана';
      else if (model.close_reason === 'participant_finished') finalSituationLabel = 'Оценка завершена досрочно';
    }
    const finalSituationOutcome = finalSituationLabel
      ? '<p data-written-final-as-outcome>' + finalSituationLabel + '.</p>' : '';
    const closedProjectionNotice = '<section class="assessment-written-stage" data-written-closure-pending>' +
      '<h2>Завершаем оценку</h2><p>Действие принято. Нужно обновить состояние.</p></section>';
    const confirmButton = '<button class="' + (enhanced ? 'ghost-button' : 'primary-button') + '" data-confirm-action></button>';
    const cancelButton = '<button class="' + (enhanced ? 'primary-button' : 'ghost-button') + '" data-cancel-action>Отмена</button>';
    const confirmMarkup = '<section data-action-confirmation hidden aria-labelledby="assessment-action-title"' +
      (enhanced ? ' class="assessment-written-action-card"><div data-written-action-byline>4К Ассистент</div>' : '>') +
      '<h2 id="assessment-action-title"></h2><p></p>' +
      (enhanced ? '<div class="assessment-written-action-buttons">' + cancelButton + confirmButton +
        '<button class="ghost-button" data-confirm-refresh hidden>Обновить сведения</button></div>' :
        confirmButton + cancelButton) + '</section>';
    panel.innerHTML = heading + '<p role="status" aria-live="polite"></p>' +
      instructions +
      (model.waiting_for_result ? finalHistory + finalSituationOutcome + final : awaitsClosedProjection ? finalHistory + closedProjectionNotice : showReadiness ? stage :
        active ? '<div class="assessment-run-history app-chat-history" role="region" aria-label="Материалы и история ситуации" tabindex="0" data-situation-id="' +
          escape(as.situation_id) + '">' + (structured || (written && enhanced) ? '<div class="assessment-written-thread">' + markup + '</div>' :
            markup ?? situationContent(as, false, model.planned_total)) +
          (enhanced ? writtenOutgoingMarkup : '') + '</div>' +
            (structured ? writtenAssignmentNavigation : '') + '<div class="assessment-run-controls">' + controls :
          (model.state === 'between' && !model.status_message && !earlierTimeline ? '<p>Перерыв. Таймер ответов остановлен.</p>' : '') +
          (model.state === 'planned' ? '<button data-prepare>Перейти к подготовке</button>' : '') +
          (between ? intermissionHistory + '<div data-written-between>' + open + finish + '</div>' : open)) +
      (enhanced && !active && !between && !explicit ? writtenOutgoingMarkup : '') + confirmMarkup +
      (between ? '' : finish) + (showReadiness ? '' : retry) +
      '<section class="hidden assessment-pending-command' + (enhanced ? ' assessment-written-pending' : '') +
      '" data-pending-command aria-label="Предыдущая отправка">' +
      '<div data-pending-preview><h3>Предыдущая отправка</h3><p data-pending-text></p>' +
      '<dl><dt>Адресаты</dt><dd data-pending-recipients></dd></dl></div>' +
      (usesWrittenOutcome(model) ? '<div data-written-pending-assistant hidden><span data-written-stage-emblem aria-hidden="true">4К</span>' +
        '<p data-written-stage-byline>4К Ассистент</p></div>' : '') +
      (enhanced ? '<p data-written-pending-status aria-live="polite"></p>' +
        (usesWrittenOutcome(model) ? '<p data-written-pending-guidance hidden></p>' : '') +
        '<p data-written-pending-hint hidden>Повторно отправлять ответ не нужно.</p>' : '') +
      '<button class="ghost-button" data-receipt>Проверить отправку</button>' +
      '<button class="hidden ghost-button" data-withdraw-delivery>Отменить неподтверждённое действие</button>' +
      '<button class="ghost-button" data-retry-delivery>Повторить предыдущую отправку</button></section>' +
      (showReadiness ? '' : refreshControl) +
      displacedMarkup() + (active ? '</div>' : '');
    const outcome = panel.querySelector('[data-written-outcome]');
    if (outcome && previousOutcome) outcome.replaceWith(previousOutcome);
    if (keepHistory) {
      const history = panel.querySelector('.assessment-run-history');
      history.querySelectorAll('details').forEach((item, index) => {
        if (index in disclosures) item.open = disclosures[index];
      });
    }
    timer();
    syncControls();
    const showLatest = (earlierTimeline && submittedReply) || (!wasClosed && acceptedWrittenText(previousSituation)) ||
      (finishedReply && !previousHistory?.querySelector('[data-written-final-reply]'));
    if (keepHistory || showLatest) {
      const history = panel.querySelector('.assessment-run-history');
      history.scrollTop = wasAtEnd || showLatest ? history.scrollHeight : scrollTop;
    }
    if (suspendedFinish) restorePausedFinish(suspendedFinish);
    const prepareButton = panel.querySelector('[data-prepare]');
    prepareButton?.addEventListener('click', () => void runExclusive(async () => {
      if (explicit) prepareButton.disabled = true;
      try { await preparePlanned(); }
      finally { if (explicit) prepareButton.disabled = false; }
    }));
    panel.querySelector('[data-written-home]')?.addEventListener('click', () => void openOwnDashboard());
    panel.querySelector('[data-result]')?.addEventListener('click', async () => {
      if (inlineFinal) {
        expiryContinued = true;
        try { window.sessionStorage.setItem(expiryAckKey, expiryAckValue()); }
        catch { /* Continue in the current screen if storage is unavailable. */ }
        render();
        return;
      }
      const { loadProcessing } = await import('../screen-loaders.js');
      const { openProcessing } = await loadProcessing();
      if (current()) openProcessing({ assessmentId: identity, confirmedCollection: { collection_status: 'collection_closed', close_reason: model.close_reason } });
    });
    const refreshButton = panel.querySelector('[data-refresh]');
    if (awaitsClosedProjection) {
      refreshButton.hidden = false;
      refreshButton.textContent = 'Проверить статус';
    }
    refreshButton.onclick = () => { void refresh(); };
    panel.querySelector('[data-receipt]').onclick = () => { if (pending) void runExclusive(() => verifyReceipt()); };
    panel.querySelector('[data-withdraw-delivery]').onclick = () => {
      if (canWithdraw(pending?.request)) void runExclusive(withdrawDelivery);
    };
    panel.querySelector('[data-retry-delivery]').onclick = () => {
      if (pending?.body && !conflictBlocks(pending.request.kind)) void runExclusive(() => verifyReceipt(true));
    };
    panel.querySelector('[data-confirm-action]').onclick = confirmAction;
    panel.querySelector('[data-confirm-refresh]')?.addEventListener('click', () => void refresh());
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
    panel.querySelector('[data-copy-draft]')?.addEventListener('click', () => { void copyOwnDraft(); });
    panel.querySelector('[data-copy-displaced]')?.addEventListener('click', () => {
      void copyDraftText(displacedDraft.text, panel.querySelector('[data-displaced-text]'),
        panel.querySelector('[data-displaced-copy-status]'));
    });
    panel.querySelector('[data-save-retry]')?.addEventListener('click', () => {
      if (editor?.saveFailed && editor.localRecoverable) flushWrittenDraft();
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
      if (enhanced) textarea.addEventListener('blur', () => flushWrittenDraft());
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
    if (outcome && !previousOutcome) {
      startWrittenOutcome(outcome);
      outcome.focus({ preventScroll: true });
    } else if (inlineFinal && expiryNotice && !previousExpiry) {
      const card = panel.querySelector('[data-written-expiry]');
      const title = card.querySelector('h2');
      title.tabIndex = -1;
      title.focus({ preventScroll: true });
      revealFinalCard(card);
    }
  };
  const contentKey = (value) => JSON.stringify([
    value.state, value.position, value.planned_total, value.pending_action,
    value.allowed_actions, value.status_message, value.retry_target,
    value.current_situation?.situation_id, value.current_situation?.state, value.current_situation?.revision,
    value.current_situation?.draft?.version, value.current_situation?.recipient_options,
    value.execution_contract, value.submission_contract, value.accepted_answers, value.current_situation?.reply_to,
    value.current_situation?.history?.map((x) => x.id), value.current_situation?.materials, value.current_situation?.presentation,
    value.participant_opening, value.closed_situations, value.previous_situation, value.close_reason, value.waiting_for_result,
    Object.hasOwn(value, 'final_situation'), value.final_situation,
  ]);
  const showUnavailable = (error) => {
    const retired = isRetiredSpecialistError(error);
    if (!current() || (!retired && ![401, 403, 404].includes(error.status))) return false;
    unavailable = true;
    stopRunMonitoring();
    pending = null;
    sending = null;
    submittedReply = null;
    finalSubmission = null;
    finalIntermission = null;
    visibleTimeline = null;
    failedWrittenSituation = null;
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
    model = { ...model, state: 'unavailable', current_situation: null, final_situation: null, pending_action: null,
      waiting_for_result: false, allowed_actions: [], retry_target: null, status_message: 'Оценка недоступна.' };
    render();
    return true;
  };
  const reflectsClosure = (view, request) => closesWrittenCollection(request) ? confirmedInlineClosure(view) :
    (view.state === 'collection_closed' && view.waiting_for_result) ||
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
      else rememberDisplacedDraft(localDraft.situationId, localDraft.text, next, false,
        before?.situation_id === localDraft.situationId ? before.position : undefined);
      if (recovery?.editor === localDraft) recovery.editor = null;
    }
    if (confirmedInlineClosure(next)) notice = '';
    if (confirmedInlineClosure(next) && !hasFinalSituation(next) && hasFinalSituation(model)) {
      next = { ...next, final_situation: model.final_situation };
    }
    if (hasFinalSituation(next)) {
      if (outcomeAccessDenied) next = { ...next, final_situation: null };
      finalSubmission = null;
      finalIntermission = null;
      visibleTimeline = null;
    } else if (confirmedInlineClosure(next) && model?.state === 'between' && next.position === model.position &&
        (!after || after.state === 'cancelled') && ['participant_finished', 'calendar_deadline'].includes(next.close_reason)) {
      finalIntermission = closedWrittenSituation(model);
    }
    const changed = !model || acceptedClosure || contentKey(next) !== contentKey(model);
    if (explicitOpening(next)) {
      timeAnchor = { seconds: next.remaining_seconds, receivedAt: performance.now() };
      heldSeconds = pending ? (heldSeconds ?? next.remaining_seconds) : null;
    } else if (model) {
      next.remaining_seconds = Math.min(model.remaining_seconds, next.remaining_seconds);
    }
    acceptedClosure = null;
    model = next;
    if (explicitOpening(model) && model.waiting_for_result) stopRunMonitoring();
    if (!structuredAssessment && model.current_situation?.state === 'active') {
      structuredAssessment = Boolean(readWrittenEntries(model.current_situation));
    }
    if (submittedReply && model.state === 'active' && model.position > submittedReply.position) submittedReply = null;
    const editorChanged = syncEditor(reading);
    if (changed || editorChanged) render();
    else { timer(); syncControls(); }
    return true;
  };
  const applyClosedConflict = (error) => {
    const view = error.closedRuntime;
    if (!active() || !usesWrittenOutcome(model) || !confirmedInlineClosure(view) ||
        !isRuntimeProjection(view) || view.waiting_for_result !== true ||
        view.allowed_actions.length || !Number.isSafeInteger(view.position) ||
        view.position < model.position || view.position > model.planned_total ||
        view.planned_total !== model.planned_total) return false;
    return applyModel(view, ++readSequence, false);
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
  const refreshModel = async () => {
    try {
      if (await readModel() && panel.classList.contains('assessment-run-written')) {
        const button = panel.querySelector('[data-refresh]');
        if (!button.hasAttribute('data-readiness-check')) button.hidden = true;
      }
    } catch {
      if (panel.classList.contains('assessment-run-written') && !model.waiting_for_result) {
        panel.querySelector('[data-refresh]').hidden = false;
      }
      if (editor?.issue) {
        draftNotice = 'Не удалось прочитать состояние оценки.';
        syncControls();
      } else {
        feedback('Не удалось прочитать состояние оценки. Проверьте соединение и повторите попытку.');
      }
    }
  };
  const refresh = () => {
    if (!active() || busy) return;
    if (model && !explicitOpening(model)) return refreshModel();
    refreshing ??= refreshModel().finally(() => { refreshing = null; });
    return refreshing;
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
    if (draft.text !== saved.text) failedWrittenSituation = null;
    Object.assign(draft, { text: saved.text, choices: saved.choices, editId: saved.editId, base: saved,
      dirty: false, issue: null, conflictShown: false, attempt: null, clearedRevision: null, saveFailed: false });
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
      draftNotice = editor.dirty && !editor.issue && !writtenActions() ? 'Черновик пока не сохранён.' : '';
      if (editor.dirty && !editor.issue && writtenActions()) markDraftSaveProblem(editor);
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
      if (writtenActions()) scheduleWrittenDraft(draft);
      else queueDraft(draft);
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
      if (applyClosedConflict(error)) return;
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
        markDraftSaveProblem(draft);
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
          markDraftSaveProblem(draft);
          syncControls();
        }
      } finally {
        if (draft.queuedEdit === editId) draft.queuedEdit = null;
      }
    });
  };
  const markDraftSaveProblem = (draft) => {
    if (writtenActions()) {
      draft.saveFailed = true;
      draft.localRecoverable = persist();
    } else {
      draftNotice = 'Черновик пока не сохранён.';
    }
  };
  const flushWrittenDraft = (draft = editor) => {
    window.clearTimeout(draftTimer);
    if (active() && draft && editor === draft && draft.dirty && !draft.issue && !confirmation && !pending) queueDraft(draft);
  };
  const scheduleWrittenDraft = (draft) => {
    window.clearTimeout(draftTimer);
    draftTimer = window.setTimeout(() => flushWrittenDraft(draft), writtenDraftPauseMs);
  };
  const save = (kind) => {
    if (!active() || !editor || pending?.request.expected_state) return;
    const text = readText();
    const choices = kind ? { ...editor.choices, [kind]: readRecipients(kind) } : editor.choices;
    if (text === editor.text && sameChoices(choices, editor.choices)) return;
    if (text !== editor.text) failedWrittenSituation = null;
    if (writtenActions() && !editor.issue && !editor.inFlight && !editor.attempt &&
        text === editor.base.text && sameChoices(choices, editor.base.choices)) {
      window.clearTimeout(draftTimer);
      adoptDraft(editor, editor.base);
      syncControls();
      return;
    }
    Object.assign(editor, { text, choices, editId: crypto.randomUUID(), dirty: true });
    const stored = persist();
    if (writtenActions()) editor.localRecoverable = stored;
    syncControls();
    if (editor.issue) return;
    if (writtenActions()) scheduleWrittenDraft(editor);
    else queueDraft(editor);
  };
  const copyDraftText = async (text, fragment, status) => {
    if (!active() || !text || !fragment) return;
    try {
      await navigator.clipboard.writeText(text);
      if (active() && fragment?.isConnected) setText(status, 'Текст скопирован.');
    } catch {
      if (!active() || !fragment?.isConnected) return;
      const range = document.createRange();
      range.selectNodeContents(fragment);
      fragment.focus({ preventScroll: true });
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      setText(status, 'Текст выделен. Скопируйте его с клавиатуры или через меню.');
    }
  };
  const copyOwnDraft = () => {
    if (draftConflictVisible()) return copyDraftText(editor.text, panel.querySelector('[data-written-conflict-text]'),
      panel.querySelector('[data-draft-read-status]'));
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
      if (!writtenActions() && !sameEdition(shown, fresh)) return;
      adoptDraft(draft, fresh);
      render();
      if (writtenActions()) panel.querySelector('[data-answer-editor] textarea')?.focus({ preventScroll: true });
    });
  };
  const matchesSentAnswer = ({ request }) => editor && editor.situationId === request.situation_id &&
    editor.editId === (request.draft_edit_id ?? null) && editor.text === request.text &&
    editor.choices[request.kind].length === (request.recipients?.length ?? 0) &&
    editor.choices[request.kind].every((id) => request.recipients.includes(id));
  const isRuntimeProjection = (view) => view?.assessment_id === identity && view.assignment_id === model.assignment_id &&
    Array.isArray(view.allowed_actions) && Number.isFinite(view.remaining_seconds);
  const accepted = async (sent, projection) => {
    if (!active() || pending !== sent) return;
    const { request } = sent;
    let readAfterReceipt = false;
    if (recoversOpening(request) && !isRuntimeProjection(projection)) {
      // The receipt confirms the action, but it does not carry the new phase or clock.
      // Keep the command locked until the owner can read a fresh runtime projection.
      sent.confirmed = true;
      persist();
      try { readAfterReceipt = await readModel({ afterAcceptedAction: true }); }
      catch {
        if (active()) notice = 'Действие подтверждено. Не удалось обновить состояние оценки.';
      }
      if (!readAfterReceipt || !active() || pending !== sent) return;
    }
    pending = null;
    if (explicitOpening(model)) heldSeconds = null;
    if (!outcomeAccessDenied && !hasFinalSituation(model) && closesWrittenCollection(request) && request.situation_id) {
      const reason = request.kind === 'skip' ? 'participant_skipped' :
        request.confirmation === 'empty' ? 'empty_submission' :
          request.confirmation === 'answer' ? 'explicit_submission' : '';
      if (reason) {
        const text = reason === 'explicit_submission' && typeof request.text === 'string' && hasAnswerText(request.text)
          ? request.text : '';
        finalSubmission = { situationId: request.situation_id, close_reason: reason, text };
      }
    }
    if (!explicitOpening(model) && writtenActions() && request.confirmation === 'answer' && request.text) {
      submittedReply = { text: request.text, position: request.expected_position };
    }
    failedWrittenSituation = null;
    clearPendingReceipt(request);
    notice = explicitOpening(model) && (['skip', 'submit'].includes(request.kind)) ? '' :
      request.kind === 'skip' ? 'Ситуация пропущена.' :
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
      if (!(isRuntimeProjection(projection) && applyModel(projection, reading, true))) {
        appliedRead = reading;
        render();
      }
    } else if (explicitOpening(model) && isRuntimeProjection(projection)) {
      applyModel(projection, ++readSequence, true);
    } else if (request.text && editor?.situationId === request.situation_id) {
      acceptedAnswer = sent;
      if (matchesSentAnswer(sent)) {
        Object.assign(editor, { text: '', editId: null, dirty: false, issue: null, conflictShown: false,
          attempt: null, clearedRevision: request.expected_revision });
        draftNotice = '';
        render();
      }
    }
    if (finalSubmission && confirmedInlineClosure(model) && model.close_reason === 'route_completed' &&
        !panel.querySelector('[data-written-final-as-outcome]')) render();
    persist();
    try { if (!readAfterReceipt && !hasFinalSituation(model)) await readModel({ afterAcceptedAction: true }); }
    catch {
      if (active()) notice = [notice, 'Не удалось обновить состояние оценки.'].filter(Boolean).join(' ');
    }
  };
  const conflictMessage = (kind, code) => {
    if (code === 'ASSESSMENT_COLLECTION_CLOSED') return 'Сбор ответов завершён.';
    if (code === 'ASSESSMENT_CASE_NOT_READY') return 'Ситуация ещё не готова. Проверьте готовность.';
    if (kind === 'retry') return 'Условия повтора изменились.';
    if (code === 'ASSESSMENT_AUDIENCE_INVALID') return 'Некоторые получатели недоступны. Выберите получателей заново.';
    if (code === 'ASSESSMENT_ACTION_PENDING') return 'Предыдущая команда уже принята.';
    if (code === 'ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT') return 'Этот ключ уже связан с другой командой.';
    return 'Команда отклонена. Проверьте текущее состояние.';
  };
  const rememberDisplacedDraft = (situationId, text, view, rejected = false, position) => {
    if (!explicitOpening(view)) {
      displacedDraft = text;
      return true;
    }
    if (!situationId || !hasAnswerText(text)) return false;
    const previous = closedWrittenSituation(view);
    const confirmed = previous?.situation_id === situationId;
    if (confirmed && acceptedWrittenText(previous) === text) return false;
    displacedDraft = { situationId, text, position: confirmed ? previous.position : position, notSubmitted: rejected || confirmed };
    return true;
  };
  const preserveUnacceptedAnswer = (sent) => {
    const advanced = explicitOpening(model) && sent.request.confirmation === 'answer' &&
      model.position > sent.request.expected_position;
    if ((sent.holdLocalText || advanced) && sent.request.text) {
      return rememberDisplacedDraft(sent.request.situation_id, sent.request.text, model, true, sent.request.expected_position);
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
    if (explicitOpening(model)) heldSeconds = null;
    if (showUnavailable(error)) return;
    clearPendingReceipt(sent.request);
    if (applyClosedConflict(error)) {
      persist();
      return;
    }
    const restoredFragment = preserveUnacceptedAnswer(sent);
    persist();
    notice = error.status === 409 ? conflictMessage(sent.request.kind, error.code ?? error.message) : 'Не удалось выполнить команду.';
    showWrittenAnswerFailure(sent.request);
    if (restoredFragment) render();
    if (error.status === 409 || explicitOpening(model)) await readModel();
  };
  const deliver = async (sent, checkAfterUncertain) => {
    let projection;
    try {
      projection = await api('/commands', { method: 'POST', body: sent.body });
    } catch (error) {
      if (!active() || pending !== sent || error instanceof StaleApiResponseError) return;
      if (sending === sent) {
        sending = null;
        syncControls();
      }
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
    if (recoversOpening(request) && isOpeningCommand(request) && model.state === 'active' &&
        as?.situation_id === request.situation_id) return true;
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
  const showWrittenAnswerFailure = (request) => {
    if (!writtenActions() || request.confirmation !== 'answer' || editor?.situationId !== request.situation_id) return;
    if (typeof request.text === 'string' && request.text === editor.text) {
      failedWrittenSituation = editor.situationId;
      notice = '';
      return;
    }
    failedWrittenSituation = null;
    notice = hasAnswerText(editor.text) ? 'Ответ не отправлен. Проверьте сохранённый черновик.' :
      'Ответ не отправлен. Введите ответ заново.';
  };
  const releaseUnaccepted = (sent) => {
    if (!active() || pending !== sent) return;
    pending = null;
    heldSeconds = null;
    clearPendingReceipt(sent.request);
    notice = 'Предыдущая команда не принята. Доступны текущие действия.';
    const restoreFragment = preserveUnacceptedAnswer(sent);
    showWrittenAnswerFailure(sent.request);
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
    if (sent?.confirmed || !canWithdraw(sent?.request)) return;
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
    } else if (repeat && sent.body && !writtenActions() && !conflictBlocks(request.kind)) {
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
    if (explicitOpening(model)) heldSeconds = remainingAtAnchor();
    pending = { request, body: JSON.stringify(request), draftWasInFlight };
    if (canWithdraw(request)) persistPendingReceipt(request);
    persist();
    notice = 'Отправляем команду.';
    const sent = pending;
    if (!writtenActions()) {
      await runExclusive(() => deliver(sent, true));
      return;
    }
    window.clearTimeout(draftTimer);
    failedWrittenSituation = null;
    sending = sent;
    writtenWait = '';
    const hint = (text) => {
      if (!current() || sending !== sent || pending !== sent) return;
      writtenWait = text;
      syncControls();
    };
    const shortWait = window.setTimeout(() => hint('Пожалуйста, подождите…'), 180);
    const longWait = window.setTimeout(() => hint('Это занимает чуть больше времени, чем обычно'), writtenWaitHintMs);
    try {
      await runExclusive(() => deliver(sent, true));
    } finally {
      window.clearTimeout(shortWait);
      window.clearTimeout(longWait);
      if (sending === sent) {
        sending = null;
        if (current()) syncControls();
      }
    }
  };
  const restoreRecovery = (next) => {
    try {
      const stored = JSON.parse(window.sessionStorage.getItem(recoveryKey));
      if (stored && stored.assignmentId === next.assignment_id) {
        recovery = stored;
        if (explicitOpening(next)) {
          const draft = stored.displacedDraft;
          if (typeof draft?.situationId === 'string' && typeof draft.text === 'string') displacedDraft = draft;
        } else if (typeof stored.displacedDraft === 'string') displacedDraft = stored.displacedDraft;
      }
      if (!recovery?.pending && submissionMode(next)) {
        const saved = JSON.parse(window.sessionStorage.getItem(receiptKey));
        if (saved?.assignmentId === next.assignment_id && saved.request?.request_id) pending = { request: saved.request };
      }
    } catch { /* Storage may be unavailable. */ }
    if (recovery?.pending) pending = recovery.pending;
    if (pending) notice = 'Отправка пока не подтверждена.';
  };
  const preparePlanned = async (alreadyRead = false) => {
    if (!alreadyRead) await readModel();
    if (!active() || model?.state !== 'planned') return;
    const reading = ++readSequence;
    let prepared;
    try {
      prepared = verifyIdentity(await api('/prepare', { method: 'POST' }));
    } catch (error) {
      if (!active() || !explicitOpening(model) || error instanceof StaleApiResponseError) throw error;
      if (showUnavailable(error)) return;
      try { await readModel(); }
      catch {
        if (active()) feedback('Не удалось проверить готовность. Проверьте соединение и повторите попытку.');
      }
      if (active() && model.state === 'planned' && !preparationUnconfirmed) {
        preparationUnconfirmed = true;
        render();
      }
      return;
    }
    if (!active()) return;
    if (explicitOpening(prepared)) {
      applyModel(prepared, reading, false);
      return;
    }
    model = prepared;
    syncEditor();
    render();
  };
  panel.innerHTML = '<h1>Оценка 4К</h1><p role="status">Проверяем сохранённое состояние…</p>';
  try {
    if (initialModel) applyModel(verifyIdentity(initialModel), ++readSequence, false);
    else if (prepare) await preparePlanned();
    else {
      await readModel();
      if (explicitOpening(model) && model.state === 'planned') await preparePlanned(true);
    }
  } catch (error) {
    if (!showUnavailable(error)) {
      // A failed initial read can leave the plan unprepared. Later polling is read-only.
      if (!model) preparationUnconfirmed = true;
      feedback('Не удалось открыть оценку. Проверьте соединение и повторите попытку.');
    }
  }
  if (!active() || (explicitOpening(model) && model.waiting_for_result)) return;
  const reconcile = () => {
    if (!(writtenActions() && canWithdraw(pending?.request) && sending !== pending)) void refresh();
  };
  const resumeSync = () => {
    if (active() && explicitOpening(model) && !document.hidden) reconcile();
  };
  const restorePage = (event) => {
    if (event.persisted) resumeSync();
  };
  const poll = window.setInterval(() => {
    if (active() && (!explicitOpening(model) || !document.hidden)) reconcile();
  }, 3000);
  const ticker = window.setInterval(() => {
    if (active() && explicitOpening(model) && !document.hidden && model.state === 'active') timer();
  }, 1000);
  const observer = new MutationObserver(() => {
    if (!current()) {
      stop();
      discardConfirmation();
    }
  });
  const stop = () => {
    observer.disconnect();
    window.clearInterval(poll);
    window.clearInterval(ticker);
    document.removeEventListener('visibilitychange', resumeSync);
    window.removeEventListener('pageshow', restorePage);
  };
  stopRunMonitoring = stop;
  observer.observe(panel, { attributes: true, attributeFilter: ['class'] });
  document.addEventListener('visibilitychange', resumeSync);
  window.addEventListener('pageshow', restorePage);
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
